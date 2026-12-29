"""现场业务的追加式版本、关联查询及项目级幂等约束。"""

import json
import sqlite3
from typing import Any

from app.changes.schemas import ChangeError
from app.governance.access import actor, audit
from app.knowledge.repository import now

Data = dict[str, Any]
DB = sqlite3.Connection


def initialize(db: DB) -> None:
    """任务状态可恢复，进度输入和现场业务事件只追加，不覆盖历史证据。"""
    for query in (
        """CREATE TABLE IF NOT EXISTS field_records(
            id INTEGER PRIMARY KEY,kind TEXT NOT NULL, title TEXT NOT NULL, created TEXT NOT NULL,
            author TEXT NOT NULL, parent INTEGER REFERENCES field_records(id), payload TEXT NOT NULL,
            token TEXT UNIQUE)""",
        "CREATE INDEX IF NOT EXISTS field_lookup ON field_records(kind,parent,id)",
        """CREATE TABLE IF NOT EXISTS scan_jobs(
            id INTEGER PRIMARY KEY REFERENCES field_records(id), digest TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL,message TEXT NOT NULL,output TEXT,attempt INTEGER NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS scan_events(
            id INTEGER PRIMARY KEY,job INTEGER REFERENCES scan_jobs(id),created TEXT,detail TEXT)""",
        """CREATE TABLE IF NOT EXISTS scan_uploads(
            token TEXT PRIMARY KEY,author TEXT NOT NULL,created TEXT NOT NULL, bytes INTEGER NOT NULL,
            total INTEGER NOT NULL, digest TEXT)""",
    ):
        db.execute(query)


def user() -> str:
    """采用与其他台账一致的单机身份。"""
    return actor.get() or "本机"


def save(
    db: DB,
    kind: str,
    title: str,
    payload: Data,
    parent: int | None = None,
    token: str | None = None,
) -> int:
    """在同一事务中写入依据和操作记录，幂等请求返回已有编号。"""
    if token:
        old = db.execute("SELECT id FROM field_records WHERE token=?", (token,)).fetchone()
        if old:
            return old[0]
    cur = db.execute(
        """INSERT INTO field_records(kind,title,created,author,parent,payload,token)
        VALUES(?,?,?,?,?,?,?)""",
        (
            kind,
            title,
            now(),
            user(),
            parent,
            json.dumps(payload, ensure_ascii=False, allow_nan=False, default=str),
            token,
        ),
    )
    assert cur.lastrowid
    audit(db, kind, "现场记录", {"id": cur.lastrowid, "parent": parent})
    return cur.lastrowid


def unpack(row: sqlite3.Row) -> Data:
    """解包只读记录。"""
    obj = dict(row)
    obj["data"] = json.loads(obj.pop("payload"))
    obj.pop("token")
    return obj


def get(db: DB, key: int, *kinds: str) -> Data:
    """按资源类型核验编号，防止把另一个专业的行当作本次证据。"""
    row = db.execute("SELECT * FROM field_records WHERE id=?", (key,)).fetchone()
    if not row or row["kind"] not in kinds:
        raise ChangeError(f"找不到对应现场版本 #{key}", 404)
    return unpack(row)


def records(db: DB, kind: str, parent: int | None = None) -> list[Data]:
    """只读取指定类别和父版本下的记录。"""
    return [
        unpack(row)
        for row in db.execute(
            """SELECT * FROM field_records WHERE kind=? AND (? IS NULL OR parent=?) ORDER BY id""",
            (kind, parent, parent),
        )
    ]


def catalog(db: DB) -> list[Data]:
    """索引仅返回标题及日期，明细另取。"""
    return [
        dict(row)
        for row in db.execute("""SELECT id,kind,title,parent,author,created FROM field_records
           WHERE kind IN ('snapshot','comparison','scenario','report','mapping','capture','run') ORDER BY id DESC""")
    ]
