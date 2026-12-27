"""资料库的持久化结构与读取规则，复用工作台的项目事务。"""

import json
import sqlite3
from datetime import datetime, timezone

from app.knowledge.indexing import refresh_index, words
from app.knowledge.readiness import assess
from app.knowledge.schemas import Chunk, Fragment, LibraryError, Metadata, Version

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS documents(
        id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE,
        current_version_id INTEGER REFERENCES document_versions(id))""",
    """CREATE TABLE IF NOT EXISTS document_versions(
        id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
        filename TEXT NOT NULL, kind TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
        revision TEXT NOT NULL COLLATE NOCASE, status TEXT NOT NULL, discipline TEXT NOT NULL,
        stage TEXT NOT NULL, date TEXT NOT NULL, source TEXT NOT NULL, owner TEXT NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(document_id,revision))""",
    """CREATE TABLE IF NOT EXISTS knowledge_chunks(
        id INTEGER PRIMARY KEY AUTOINCREMENT, version_id INTEGER NOT NULL REFERENCES document_versions(id),
        locator TEXT NOT NULL, payload TEXT NOT NULL, tokens TEXT NOT NULL,
        embedding TEXT, embedding_model TEXT, UNIQUE(version_id,locator))""",
    """CREATE TABLE IF NOT EXISTS readiness_checks(
        version_id INTEGER PRIMARY KEY REFERENCES document_versions(id),
        ready INTEGER NOT NULL, problems TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS issue_document_links(
        issue_id TEXT NOT NULL REFERENCES issues(id), chunk_id INTEGER NOT NULL
        REFERENCES knowledge_chunks(id), excerpt_start INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(issue_id,chunk_id))""",
    """CREATE TABLE IF NOT EXISTS report_citations(
        report_id INTEGER NOT NULL REFERENCES reports(id), issue_id TEXT NOT NULL,
        chunk_id INTEGER NOT NULL, snapshot TEXT NOT NULL,
        PRIMARY KEY(report_id,issue_id,chunk_id))""",
    "CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(tokens)",
    """CREATE TABLE IF NOT EXISTS vector_sync_jobs(
        document_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS vector_sync_meta(
        name TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TRIGGER IF NOT EXISTS vector_document_update AFTER UPDATE ON documents BEGIN
        INSERT INTO vector_sync_jobs(document_id,revision) VALUES(NEW.id,1)
        ON CONFLICT(document_id) DO UPDATE SET revision=revision+1;
    END""",
    """CREATE TRIGGER IF NOT EXISTS vector_version_update AFTER UPDATE ON document_versions BEGIN
        INSERT INTO vector_sync_jobs(document_id,revision) VALUES(NEW.document_id,1)
        ON CONFLICT(document_id) DO UPDATE SET revision=revision+1;
    END""",
    """CREATE TRIGGER IF NOT EXISTS vector_chunk_insert AFTER INSERT ON knowledge_chunks BEGIN
        INSERT INTO vector_sync_jobs(document_id,revision)
        SELECT document_id,1 FROM document_versions WHERE id=NEW.version_id
        ON CONFLICT(document_id) DO UPDATE SET revision=revision+1;
    END""",
    """CREATE TRIGGER IF NOT EXISTS vector_chunk_update AFTER UPDATE OF payload ON knowledge_chunks BEGIN
        INSERT INTO vector_sync_jobs(document_id,revision)
        SELECT document_id,1 FROM document_versions WHERE id=NEW.version_id
        ON CONFLICT(document_id) DO UPDATE SET revision=revision+1;
    END""",
    # 检索、问答和周报共用这个视图，防止旧向量或旧链接绕过版本校验。
    """CREATE VIEW IF NOT EXISTS usable_chunks AS
        SELECT c.*, d.code, v.document_id, v.filename, v.kind, v.sha256, v.revision,
               v.status, v.discipline, v.stage, v.date, v.source, v.owner
        FROM knowledge_chunks c JOIN document_versions v ON v.id=c.version_id
        JOIN documents d ON d.current_version_id=v.id AND d.id=v.document_id
        JOIN readiness_checks r ON r.version_id=v.id AND r.ready=1
        WHERE v.status IN ('Approved','For Coordination')""",
)

VERSIONS = """SELECT v.*,d.code,coalesce(d.current_version_id=v.id,0) AS current,
    r.ready,r.problems,
    (SELECT count(*) FROM knowledge_chunks c WHERE c.version_id=v.id) AS chunk_count,
    (SELECT count(*) FROM document_versions x WHERE x.document_id=d.id) AS version_count
    FROM document_versions v JOIN documents d ON v.document_id=d.id
    JOIN readiness_checks r ON r.version_id=v.id """


def now() -> str:
    """所有版本操作统一使用 UTC 时间。"""
    return datetime.now(timezone.utc).isoformat()


def version(row: sqlite3.Row | None) -> Version:
    """解码数据库行，保留历史版本的检查结果。"""
    if row is None:
        raise LibraryError("资料版本不存在", 404)
    fields = dict(row)
    fields["problems"] = json.loads(fields["problems"])
    return Version.model_validate(fields)


def get_version(db: sqlite3.Connection, version_id: int) -> Version:
    """通过不可变编号取得指定版本。"""
    return version(db.execute(VERSIONS + " WHERE v.id=?", (version_id,)).fetchone())


def list_versions(db: sqlite3.Connection, document_id: int | None = None) -> list[Version]:
    """默认每份资料显示最新上传的版本，详情可查询全部版本。"""
    if document_id is None:
        rows = db.execute(
            VERSIONS
            + """ WHERE v.id IN
            (SELECT max(id) FROM document_versions GROUP BY document_id) ORDER BY v.id DESC"""
        )
    else:
        rows = db.execute(VERSIONS + " WHERE d.id=? ORDER BY v.id DESC", (document_id,))
    versions = [version(row) for row in rows]
    if document_id is not None and not versions:
        raise LibraryError("资料不存在", 404)
    return versions


def chunks(
    db: sqlite3.Connection, version_id: int, offset: int = 0, limit: int = -1
) -> list[Chunk]:
    """按页码或空间导入顺序返回片段。"""
    rows = db.execute(
        "SELECT id,payload FROM knowledge_chunks WHERE version_id=? ORDER BY id LIMIT ? OFFSET ?",
        (version_id, limit, offset),
    )
    return [
        Chunk(id=row["id"], version_id=version_id, **json.loads(row["payload"])) for row in rows
    ]


def store_parts(
    db: sqlite3.Connection, version_id: int, parts: list[Fragment], tokens: list[str]
) -> None:
    """保持页码或空间编号稳定，重新解析不能把已有链接移到别的片段。"""
    known = {
        r[0]
        for r in db.execute(
            "SELECT locator FROM knowledge_chunks WHERE version_id=?", (version_id,)
        )
    }
    if known and known != {part.locator for part in parts}:
        raise LibraryError("页面或空间编号已变化，请上传新版本", 409)
    db.executemany(
        """INSERT INTO knowledge_chunks(version_id,locator,payload,tokens)
        VALUES (?,?,?,?) ON CONFLICT(version_id,locator) DO UPDATE SET
        payload=excluded.payload,tokens=excluded.tokens,embedding=NULL,embedding_model=NULL""",
        [
            (version_id, p.locator, p.model_dump_json(), t)
            for p, t in zip(parts, tokens, strict=True)
        ],
    )


def index_terms(code: str, filename: str, parts: list[Fragment]) -> list[str]:
    """在写事务外执行分词，减少批量导入时的锁等待。"""
    return [" ".join(words(f"{code} {filename} {p.topic} {p.text}")) for p in parts]


def apply_checks(
    db: sqlite3.Connection,
    document_id: int,
    version_id: int,
    meta: Metadata,
    parts: list[Fragment],
    *,
    activate: bool,
) -> Version:
    """仅合格版本可以成为当前版本，未通过的新版不会影响在用资料。"""
    problems = assess(meta, parts)
    db.execute(
        """INSERT INTO readiness_checks(version_id,ready,problems) VALUES (?,?,?)
        ON CONFLICT(version_id) DO UPDATE SET ready=excluded.ready,problems=excluded.problems""",
        (version_id, not problems, json.dumps(problems, ensure_ascii=False)),
    )
    if problems:
        db.execute(
            "UPDATE documents SET current_version_id=NULL WHERE id=? AND current_version_id=?",
            (document_id, version_id),
        )
    elif activate:
        # 已有版本不按文件名或版本号字典序排序，以明确发布操作为准。
        db.execute(
            "UPDATE documents SET current_version_id=? WHERE id=?", (version_id, document_id)
        )
    refresh_index(db, document_id)
    return get_version(db, version_id)
