"""将检索结果与台账问题建立明确关联，并生成可脱离索引回读的引用。"""

import hashlib
import json
import sqlite3
from datetime import date
from pathlib import Path

from app.knowledge.schemas import Citation, Evidence, Fragment, LibraryError


def intact(database: Path, digest: str) -> bool:
    """逐块核对原件，文件缺失或摘要不符时不再把索引当成有效证据。"""
    path = database.parent / "documents" / database.name / digest
    checksum = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                checksum.update(block)
    except OSError:
        return False
    return checksum.hexdigest() == digest


def evidence(row: sqlite3.Row, terms: list[str] | None = None, *, start: int = 0) -> Evidence:
    """长页面截取关键词附近的正文，保留页码或 IFC 空间唯一标识。"""
    part = Fragment.model_validate_json(row["payload"])
    text = " ".join(part.text.split())
    if start and start >= len(text):
        raise LibraryError("摘录超出原文范围，请重新选择", 409)
    if terms and len(text) > 600:
        lowered = text.lower()
        for word in sorted(terms, key=len, reverse=True):
            index = lowered.find(word)
            if index >= 0:
                start = max(0, index - 140)
                break
    excerpt = (
        ("…" if start else "")
        + text[start : start + 600]
        + ("…" if len(text) > start + 600 else "")
    )
    return Evidence(
        chunk_id=row["id"],
        version_id=row["version_id"],
        document_id=row["document_id"],
        code=row["code"],
        filename=row["filename"],
        revision=row["revision"],
        status=row["status"],
        discipline=row["discipline"],
        source=row["source"],
        stage=row["stage"],
        owner=row["owner"],
        date=row["date"],
        topic=part.topic,
        page=part.page,
        ifc_id=part.ifc_id,
        storey=part.storey,
        excerpt=excerpt,
        excerpt_start=start,
        sha256=row["sha256"],
        extraction=part.extraction,
    )


def confirmed(
    db: sqlite3.Connection, as_of: date, database: Path
) -> tuple[list[Citation], set[str]]:
    """区分有效依据与失效链接，永远不擅自把用户的确认转移到新版本。"""
    rows = db.execute(
        """SELECT u.*,l.issue_id,l.excerpt_start FROM issue_document_links l
        LEFT JOIN usable_chunks u ON u.id=l.chunk_id AND u.date<=?
        ORDER BY l.issue_id,l.chunk_id""",
        (as_of.isoformat(),),
    )
    citations: list[Citation] = []
    invalid: set[str] = set()
    verified: dict[str, bool] = {}
    for row in rows:
        digest = row["sha256"]
        if digest and digest not in verified:
            verified[digest] = intact(database, digest)
        if row["id"] is None or not verified.get(digest):
            invalid.add(row["issue_id"])
        else:
            try:
                item = evidence(row, start=row["excerpt_start"])
            except LibraryError:
                invalid.add(row["issue_id"])
                continue
            citations.append(Citation(issue_id=row["issue_id"], **item.model_dump()))
    return citations, invalid


def attach(
    db: sqlite3.Connection, issue_id: str, chunk_id: int, start: int, database: Path
) -> Citation:
    """关联时重新校验版本，避免搜索后资料已更新而误用旧依据。"""
    row = db.execute("SELECT payload FROM issues WHERE id=?", (issue_id,)).fetchone()
    if not row:
        raise LibraryError("问题不存在", 404)
    if json.loads(row[0])["status"] == "Closed":
        raise LibraryError("已关闭的问题不能新增关联", 409)
    hit = db.execute("SELECT * FROM usable_chunks WHERE id=?", (chunk_id,)).fetchone()
    if not hit or not intact(database, hit["sha256"]):
        raise LibraryError("该片段不存在或已失效，请重新选择", 409)
    item = evidence(hit, start=start)
    db.execute(
        """INSERT INTO issue_document_links(issue_id,chunk_id,excerpt_start) VALUES (?,?,?)
        ON CONFLICT(issue_id,chunk_id) DO UPDATE SET excerpt_start=excluded.excerpt_start""",
        (issue_id, chunk_id, start),
    )
    return Citation(issue_id=issue_id, **item.model_dump())


def snapshots(db: sqlite3.Connection, report_id: int) -> list[Citation]:
    """仅读取报告生成时保存的副本，避免后续资料修订污染历史。"""
    if not db.execute("SELECT 1 FROM reports WHERE id=?", (report_id,)).fetchone():
        raise LibraryError("周报不存在", 404)
    rows = db.execute(
        "SELECT snapshot FROM report_citations WHERE report_id=? ORDER BY issue_id,chunk_id",
        (report_id,),
    )
    return [Citation.model_validate_json(row[0]) for row in rows]
