"""不可变业务版本。清单子表随父版本原子存入 SQLite，关联及历史按独立编号查询。"""

import json
import sqlite3
from typing import Any

from pydantic import BaseModel

from app.changes.schemas import AnalysisReference, ChangeError
from app.governance.access import actor
from app.knowledge.repository import now

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ledger_versions(
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL,name TEXT NOT NULL, created TEXT NOT NULL,
    author TEXT NOT NULL, change_id INTEGER REFERENCES change_requests(id), revision INTEGER,
    parent_id INTEGER REFERENCES ledger_versions(id), payload TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ledger_filter ON ledger_versions(kind,parent_id,id)",
)
COLUMNS = "id,kind,name,created,author,change_id,revision,parent_id"
PROFESSIONS = {"cost": "cost", "carbon": "sustainability", "evaluation": "procurement"}


def save(
    db: sqlite3.Connection,
    kind: str,
    name: str,
    data: BaseModel | dict[str, Any],
    change_id: int | None = None,
    parent: int | None = None,
) -> int:
    """读取关联变更当前版号，保存后不提供原地覆盖。"""
    revision = None
    if change_id is not None:
        row = db.execute(
            "SELECT revision FROM change_requests WHERE id=?", (change_id,)
        ).fetchone()
        if not row:
            raise ChangeError("关联变更不存在", 404)
        revision = row[0]
    payload = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
    cursor = db.execute(
        """INSERT INTO ledger_versions(kind,name,created,author,change_id,revision,parent_id,payload)
                       VALUES(?,?,?,?,?,?,?,?)""",
        (
            kind,
            name,
            now(),
            actor.get() or "本机",
            change_id,
            revision,
            parent,
            json.dumps(payload, ensure_ascii=False, default=str, allow_nan=False),
        ),
    )
    assert cursor.lastrowid
    return cursor.lastrowid


def fetch(db: sqlite3.Connection, key: int, *kinds: str) -> dict[str, Any]:
    """按资源类型读取，数字编号跨业务误用时拒绝继续。"""
    row = db.execute("SELECT * FROM ledger_versions WHERE id=?", (key,)).fetchone()
    if not row or row["kind"] not in kinds:
        raise ChangeError(f"未找到指定类型的版本 #{key}", 404)
    result = dict(row)
    result["data"] = json.loads(result.pop("payload"))
    return result


def catalog(db: sqlite3.Connection, *kinds: str) -> list[dict[str, Any]]:
    """列表不携带原始报价、因子或详细结果。"""
    placeholders = ",".join("?" for _ in kinds)
    return [
        dict(row)
        for row in db.execute(
            f"SELECT {COLUMNS} FROM ledger_versions WHERE kind IN ({placeholders}) ORDER BY id DESC",
            kinds,
        )
    ]


def freeze(
    db: sqlite3.Connection, ids: list[int], change_id: int | None, agents: list[str] | None
) -> dict[str, AnalysisReference]:
    """只信任服务器记录的测算快照，约束相关专业使用同一清单。"""
    selected = {}
    versions = set()
    baselines = set()
    for key in ids:
        row = fetch(db, key, *PROFESSIONS)
        agent = PROFESSIONS[row["kind"]]
        if row["change_id"] and row["change_id"] != change_id:
            raise ChangeError("测算已绑定其他变更")
        if agent in selected or (agents is not None and agent not in agents):
            raise ChangeError("每个参与专业只能关联一份对应测算")
        data = row["data"]
        if data.get("estimate_id"):
            versions.add(data["estimate_id"])
        if agent != "procurement":
            baselines.add(data["baseline_id"])
        result = data["result"]
        selected[agent] = AnalysisReference(
            id=key,
            name=row["name"],
            version=data["rule_version"],
            summary=result["summary"],
            missing=result["missing"],
            risks=result["risks"],
            favorable=result["favorable"],
        )
    if len(versions) > 1 or len(baselines) > 1:
        raise ChangeError("请选择基于相同清单与基准版本的测算")
    return selected
