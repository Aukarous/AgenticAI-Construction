"""SQLite 台账与周报仓储，每个事务使用独立连接。"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone

from app.core import AgentContext, Settings
from app.demo import sample_ledger
from app.knowledge.citations import confirmed
from app.knowledge.repository import SCHEMA as LIBRARY_SCHEMA
from app.schemas import (
    AuditEvent,
    Finding,
    ImportBatch,
    Issue,
    Ledger,
    Report,
    ReportHeader,
    Review,
    Rfi,
)

# 快照与状态分开存放。历史列表只读取索引，不需要反序列化全部证据。
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS issues (id TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS rfis (id TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY,
        as_of TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','approved','rejected')),
        result TEXT NOT NULL,
        review TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY,
        report_id INTEGER NOT NULL REFERENCES reports(id),
        event TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS audit_report ON audit(report_id, id)",
)


class ConflictError(Exception):
    """编号冲突或报告已经复核。"""


class MissingReport(Exception):
    """所请求的周报不存在。"""


def _insert_batch(db: sqlite3.Connection, batch: ImportBatch) -> None:
    """整批追加，任意重复编号触发事务回滚，禁止覆盖已有记录。"""
    try:
        db.executemany(
            "INSERT INTO issues VALUES (?, ?)",
            [(item.issue_id, item.model_dump_json()) for item in batch.issues],
        )
        db.executemany(
            "INSERT INTO rfis VALUES (?, ?)",
            [(item.rfi_id, item.model_dump_json()) for item in batch.rfis],
        )
    except sqlite3.IntegrityError as exc:
        raise ConflictError("问题或信息请求编号重复，整批未导入") from exc


class Repository:
    """一个实例对应一个项目数据库，连接只在单次读写期间存在。"""

    def __init__(self, settings: Settings) -> None:
        """保存项目数据库位置，启动前不产生文件。"""
        self.settings = settings

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """两张台账共用一致的读快照，写操作在修改前获取写锁。"""
        with closing(sqlite3.connect(self.settings.database, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def initialize(self) -> None:
        """幂等建表，默认演示库仅在首次创建表时写入样例。"""
        self.settings.database.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(write=True) as db:
            fresh = not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='issues'"
            ).fetchone()
            for statement in (*SCHEMA, *LIBRARY_SCHEMA):
                db.execute(statement)
            from app.checks.service import setup
            from app.governance.access import SCHEMA as ACCESS_SCHEMA

            for sql in ACCESS_SCHEMA:
                db.execute(sql)
            from app.progress.store import initialize

            setup(db)
            initialize(db)
            from app.operations.monitor import initialize as equipment_tables

            equipment_tables(db)
            if self.settings.local_embedding:
                initialized = db.execute(
                    "SELECT 1 FROM vector_sync_meta WHERE name='bootstrap'"
                ).fetchone()
                if not initialized:
                    db.execute(
                        "INSERT OR IGNORE INTO vector_sync_jobs(document_id) SELECT id FROM documents"
                    )
                    db.execute(
                        "INSERT INTO vector_sync_meta(name,value) VALUES('bootstrap','1')"
                    )
            if self.settings.demo and fresh:
                _insert_batch(db, sample_ledger(date.today()))

    def import_batch(self, batch: ImportBatch) -> dict[str, int]:
        """导入已校验的问题及信息请求，返回每类新增数量。"""
        with self.transaction(write=True) as db:
            _insert_batch(db, batch)
        return {"issues": len(batch.issues), "rfis": len(batch.rfis)}

    def ledger(self) -> Ledger:
        """按编号读取台账，保证同样的输入产生顺序一致的报告。"""
        with self.transaction() as db:
            return self._ledger(db)

    def context(self, as_of: date) -> AgentContext:
        """在同一读事务中冻结台账与当日可用的确认依据。"""
        with self.transaction() as db:
            citations, outdated = confirmed(db, as_of, self.settings.database)
            return AgentContext(as_of, self._ledger(db), tuple(citations), frozenset(outdated))

    @staticmethod
    def _ledger(db: sqlite3.Connection) -> Ledger:
        """读取事务中的完整台账。"""
        return Ledger(
            issues=[
                Issue.model_validate_json(row[0])
                for row in db.execute("SELECT payload FROM issues ORDER BY id")
            ],
            rfis=[
                Rfi.model_validate_json(row[0])
                for row in db.execute("SELECT payload FROM rfis ORDER BY id")
            ],
        )

    def save(self, result: Finding, task: str) -> Report:
        """周报和创建事件同事务保存，模型调用在事务以外完成。"""
        now = datetime.now(timezone.utc)
        event = AuditEvent(
            action="generated",
            actor=result.agent,
            occurred_at=now,
            task=task,
            tools_used=["专业与区域分组", "逾期与资料核对", result.wording],
            sources=result.sources,
            output_summary=result.finding[:200],
        )
        with self.transaction(write=True) as db:
            report_id = db.execute(
                "INSERT INTO reports(as_of, created_at, result) VALUES (?, ?, ?)",
                (
                    result.statistics.as_of.isoformat(),
                    now.isoformat(),
                    result.model_dump_json(),
                ),
            ).lastrowid
            assert report_id is not None
            db.executemany(
                "INSERT INTO report_citations VALUES (?,?,?,?)",
                [
                    (report_id, item.issue_id, item.chunk_id, item.model_dump_json())
                    for item in result.statistics.citations
                ],
            )
            db.execute(
                "INSERT INTO audit(report_id, event) VALUES (?, ?)",
                (report_id, event.model_dump_json()),
            )
            return self._read(db, report_id)

    def review(self, report_id: int, review: Review) -> Report:
        """只允许一次从待复核到通过或退回的转换，避免并发覆盖。"""
        with self.transaction(write=True) as db:
            changed = db.execute(
                """UPDATE reports SET status=?, review=?
                   WHERE id=? AND status='pending'""",
                (review.decision, review.model_dump_json(), report_id),
            ).rowcount
            if not changed:
                if not db.execute("SELECT 1 FROM reports WHERE id=?", (report_id,)).fetchone():
                    raise MissingReport("周报不存在")
                raise ConflictError("周报已复核，请刷新查看最新结果")
            event = AuditEvent(
                action=review.decision,
                actor=review.reviewer,
                occurred_at=datetime.now(timezone.utc),
                task="人工复核设计协调周报",
                tools_used=[],
                sources=[f"report:{report_id}"],
                output_summary=review.comment or "复核通过",
            )
            db.execute(
                "INSERT INTO audit(report_id, event) VALUES (?, ?)",
                (report_id, event.model_dump_json()),
            )
            return self._read(db, report_id)

    def history(self) -> list[ReportHeader]:
        """最新的周报排在前面。"""
        with self.transaction() as db:
            rows = db.execute(
                "SELECT id, as_of, created_at, status FROM reports ORDER BY id DESC"
            )
            return [ReportHeader.model_validate(dict(row)) for row in rows]

    def get(self, report_id: int) -> Report:
        """读出指定周报及其审计记录。"""
        with self.transaction() as db:
            return self._read(db, report_id)

    @staticmethod
    def _read(db: sqlite3.Connection, report_id: int) -> Report:
        """在当前事务内读取快照，保证正文、复核状态与审计记录一致。"""
        row = db.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if not row:
            raise MissingReport("周报不存在")
        events = db.execute(
            "SELECT event FROM audit WHERE report_id=? ORDER BY id", (report_id,)
        )
        return Report(
            id=row["id"],
            as_of=row["as_of"],
            created_at=row["created_at"],
            status=row["status"],
            result=Finding.model_validate_json(row["result"]),
            review=Review.model_validate_json(row["review"]) if row["review"] else None,
            audit=[AuditEvent.model_validate_json(event[0]) for event in events],
        )
