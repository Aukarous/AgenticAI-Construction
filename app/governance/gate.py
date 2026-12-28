"""在出站边界重新检查项目身份、来源快照和模型配置授权。"""

import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

from app.core import Settings
from app.governance.access import CLEARANCE, LEVELS, actor, audit, digest, role, scope
from app.knowledge.citations import intact
from app.knowledge.schemas import LibraryError
from app.repository import Repository

origin: ContextVar[tuple[str, tuple[int, ...], str]] = ContextVar(
    "origin", default=("", (), "")
)
batch_verified: ContextVar[str] = ContextVar("batch_verified", default="")
session: ContextVar[str] = ContextVar("session", default="")


def configuration(settings: Settings) -> str:
    """绑定实际目标、模型及内部资料策略，凭据轮换无需重复授权。"""
    return digest(
        json.dumps(
            [
                settings.model_url,
                settings.text_model,
                settings.vision_model,
                settings.model_available,
                settings.summary_ai,
                settings.openai_native,
                settings.internal_external,
                settings.private_url,
                bool(settings.private_key),
                settings.local_embedding,
                settings.embedding_url,
                settings.embedding_model,
                bool(settings.embedding_key),
            ]
        )
    )


def authorized(db: sqlite3.Connection, settings: Settings) -> bool:
    """授权仅对当前账号和当前配置生效。"""
    return bool(
        db.execute(
            "SELECT 1 FROM model_authorizations WHERE name=? AND configuration=?",
            (actor.get(), configuration(settings)),
        ).fetchone()
    )


def bind(purpose: str, versions: list[int], extra: str = "") -> None:
    """来源仅从服务端已解析的版本或已计算的结果中取得。"""
    origin.set((purpose, tuple(sorted(set(versions))), extra))


def levels(db: sqlite3.Connection, versions: list[int]) -> list[dict[str, Any]]:
    """相同原件的任何别名都继承最高等级，每次调用重新计算。"""
    data = []
    for vid in sorted(set(versions)):
        row = db.execute(
            """SELECT v.sha256,v.updated_at,v.status,d.current_version_id,
          d.code,v.revision FROM document_versions v JOIN documents d ON d.id=v.document_id
          WHERE v.id=?""",
            (vid,),
        ).fetchone()
        if not row:
            raise LibraryError("资料版本不存在", 404)
        aliases = db.execute(
            """SELECT p.level,p.revision,p.version_id FROM source_policies p
         JOIN document_versions v ON v.id=p.version_id WHERE v.sha256=? ORDER BY p.version_id""",
            (row[0],),
        ).fetchall()
        own = any(p[2] == vid for p in aliases)
        level = max((p[0] for p in aliases), key=LEVELS.index, default="internal")
        chunks = db.execute(
            "SELECT id,payload FROM knowledge_chunks WHERE version_id=? ORDER BY id", (vid,)
        )
        data.append(
            {
                "id": vid,
                "code": row["code"],
                "revision": row["revision"],
                "hash": row[0],
                "level": level,
                "classified": own,
                "current": row["current_version_id"],
                "status": row["status"],
                "updated": row["updated_at"],
                "policies": [list(p) for p in aliases],
                "text_hash": digest(json.dumps([tuple(c) for c in chunks])),
            }
        )
    return data


def route(settings: Settings, level: str, purpose: str) -> str:
    """外部模型和专有服务分别配置，没有合规服务时保留本地结果。"""
    if level == "restricted":
        return "local"
    if level == "confidential" or (level == "internal" and not settings.internal_external):
        if settings.private_url and settings.private_key and purpose != "远程向量":
            return "private"
        return "local"
    return "external"


def authorize(
    settings: Settings, purpose: str, model: str, payload: object, versions: list[int]
) -> tuple[str, str]:
    """每次发送前自动检查当前配置授权、会话和来源。"""
    repo = Repository(settings)
    user = actor.get()
    declared, why = scope.get()
    now = int(time.time())
    task = secrets.token_hex(12)
    blocked = ""
    state = "sent"
    kind, ids, extra = origin.get()
    versions = sorted(set(versions).union(ids))
    with repo.transaction(write=True) as db:
        auth = role(db)
        # 汇总数据和人工台账可能包含项目内任一文件的派生内容。
        if purpose in {"设计变更", "周报汇总"}:
            versions = sorted(
                set(versions).union(
                    r[0]
                    for r in db.execute(
                        "SELECT current_version_id FROM documents WHERE current_version_id IS NOT NULL"
                    )
                )
            )
        sources = levels(db, versions)
        level = max([declared, *[s["level"] for s in sources]], key=LEVELS.index)
        if purpose in {"设计变更", "工程建议", "远程向量", "周报汇总", "参数提取"}:
            level = max(level, "internal", key=LEVELS.index)
        if purpose in {"设计变更", "周报汇总"}:
            # 自由录入内容按项目中最严格的原始记录处理，包含历史与导入值。
            level = max(
                [
                    level,
                    *[r[0] for r in db.execute("SELECT DISTINCT level FROM source_policies")],
                ],
                key=LEVELS.index,
            )
        destination = route(settings, level, purpose)
        endpoint = (
            settings.private_url
            if destination == "private"
            else settings.embedding_url
            if purpose == "远程向量"
            else settings.model_url
        )
        context = [
            auth,
            declared,
            why,
            kind,
            digest(extra),
            digest(endpoint),
            settings.internal_external,
        ]
        # 日志仅展示主机和模型，避免地址中的访问令牌进入界面和日志。
        host = urlsplit(endpoint).hostname if destination != "local" else ""
        target = " / ".join(filter(None, (destination, host, model)))
        fingerprint = digest(
            json.dumps(
                [user, purpose, target, sources, context, payload],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        detail = {
            "purpose": purpose,
            "target": target,
            "sources": versions,
            "level": level,
            "hash": fingerprint,
        }
        if purpose == "远程向量" and destination == "private":
            blocked = "机密资料仅可使用本地向量模型"
        elif auth == "demo" or (not user) or CLEARANCE.get(auth, -1) < LEVELS.index(level):
            blocked = "当前身份无权外发，请先登录并检查权限"
        elif (
            not session.get()
            or not db.execute(
                "SELECT 1 FROM project_sessions WHERE name=? AND digest=? AND expires>?",
                (user, session.get(), now),
            ).fetchone()
        ):
            blocked = "当前会话已失效"
        elif any(not s["classified"] for s in sources):
            blocked = "请先核定全部来源的资料等级"
        elif any(not intact(settings.database, s["hash"]) for s in sources):
            blocked = "原件已失效"
        elif purpose not in {"扫描识别", "单页识别"} and any(
            s["current"] != s["id"] for s in sources
        ):
            blocked = "来源版本已变化"
        elif purpose == "工程建议" and auth == "operator":
            blocked = "当前岗位不能请求专业建议"
        elif destination == "local":
            blocked = "资料限本机处理或缺少合规服务，已阻止发送"
        elif not authorized(db, settings):
            blocked = "请先在项目资料的「模型管理」授权当前模型配置"
        if blocked:
            state = "denied"
            detail["reason"] = blocked
        audit(db, state, task, detail)
    if blocked:
        raise LibraryError(blocked, 403)
    return task, destination


@contextmanager
def outbound(
    settings: Settings,
    purpose: str,
    model: str,
    payload: object,
    versions: list[int] | None = None,
) -> Iterator[str]:
    """同一批次共用校验结果，记录调用结果及失败状态。"""
    if batch_verified.get() and purpose in {"扫描识别", "远程向量"}:
        yield batch_verified.get()
        return
    if purpose == "连通验证":
        # 测试接口仅发送服务端固定样例，禁止接收业务参数。
        with Repository(settings).transaction(write=True) as db:
            role(db)
            audit(db, "固定样例测试", model, purpose)
        yield "external"
        return
    task, destination = authorize(settings, purpose, model, payload, versions or [])
    outcome = "failed"
    try:
        yield destination
        outcome = "success"
    finally:
        with Repository(settings).transaction(write=True) as db:
            audit(db, outcome, task, {"purpose": purpose, "model": model})
