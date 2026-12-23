"""变更快照只使用获准发布的资料，换版不自动迁移用户的选择。"""

import sqlite3
from datetime import date
from pathlib import Path

from app.agents.registry import SPECIALISTS
from app.changes.schemas import ChangeError, Reference, Source
from app.knowledge.citations import evidence, intact


def resolve(
    db: sqlite3.Connection, database: Path, refs: list[Reference], as_of: date
) -> list[Source]:
    """按用户确认的位置读取页码、空间、版本和原文，逐份核验原件摘要。"""
    verified = set()
    documents = []
    for ref in refs:
        if ref.agent and ref.agent not in SPECIALISTS:
            raise ChangeError("资料关联的专业未注册")
        row = db.execute(
            "SELECT * FROM usable_chunks WHERE id=? AND date<=?",
            (ref.chunk_id, as_of.isoformat()),
        ).fetchone()
        if not row or (row["sha256"] not in verified and not intact(database, row["sha256"])):
            raise ChangeError(f"资料片段 {ref.chunk_id} 已失效或原件无法核验，请重新选择", 409)
        verified.add(row["sha256"])
        documents.append(
            Source(**evidence(row, start=ref.excerpt_start).model_dump(), agent=ref.agent)
        )
    return documents
