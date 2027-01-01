"""在出站边界重新检查项目身份、来源快照和资料外发策略。"""

import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError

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


# 后台回放只接收本任务实际产生的调用编号，不靠最近一条全局调用猜测关联。
call_ids: ContextVar[list[str] | None] = ContextVar("call_ids", default=None)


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
        if settings.private_available and purpose != "远程向量":
            return "private"
        return "local"
    # 单独配置私有周报时，即使系统另有通用密钥，也禁止借用它发送汇总数据。
    if purpose == "周报汇总" and settings.openai_native:
        return "private" if settings.private_available else "local"
    if purpose != "远程向量" and not settings.external_available:
        return "private" if settings.private_available else "local"
    return "external"


def probe_route(settings: Settings) -> str:
    """固定样例优先测试默认业务目标，只有外部配置时仅验证外部连通性。"""
    if settings.private_available and route(settings, "internal", "工程建议") == "private":
        return "private"
    return "external"


def authorize(
    settings: Settings, purpose: str, model: str, payload: object, versions: list[int]
) -> tuple[str, str]:
    """每次发送前自动检查资料分级、会话和来源。"""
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
        if blocked:
            state = "denied"
            detail["reason"] = blocked
        audit(db, state, task, detail)
        linked = call_ids.get()
        if linked is not None:
            linked.append(task)
    if blocked:
        raise LibraryError(blocked, 403)
    return task, destination


def _failure_reason(error: Exception) -> str:
    """沿显式异常链归类，仅保留固定文案和状态码，避免暴露正文或凭据。"""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, (httpx.TimeoutException, APITimeoutError, TimeoutError)):
            return "模型请求超时"
        if isinstance(cause, (httpx.HTTPStatusError, APIStatusError)):
            return f"模型服务返回 HTTP {cause.response.status_code}"
        if isinstance(cause, (httpx.RequestError, APIConnectionError)):
            return "模型服务连接失败"
        if isinstance(cause, (ValueError, LookupError, TypeError, AttributeError)):
            return "模型响应解析失败"
        cause = cause.__cause__
    if isinstance(error, LibraryError):
        # 仅映射已知的本地校验结果，禁止直接记录第三方异常文本。
        return {
            "模型测试未返回内容，请检查配置后重试": "模型返回空内容",
            "周报摘要未通过核验": "周报摘要未通过核验",
            "本地向量维度异常，请检查模型文件后重试": "本地向量维度异常",
            "本地向量模型不可用，请检查模型文件": "本地向量模型不可用",
            "本地向量模型返回无效数据": "本地向量模型返回无效数据",
            "向量数据格式或数量异常": "向量数据格式或数量异常",
            "模型未返回可解析的文本": "模型响应解析失败",
        }.get(str(error), "模型调用未通过校验")
    return "模型调用异常"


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
    if purpose in {"连通验证", "本地向量测试"}:
        # 固定样例不携带业务数据，仍使用与业务调用相同的任务编号及结果记录。
        destination = "local" if purpose == "本地向量测试" else probe_route(settings)
        endpoint = settings.private_url if destination == "private" else settings.model_url
        host = urlsplit(endpoint).hostname if destination != "local" else ""
        task = secrets.token_hex(12)
        disabled = destination != "local" and not settings.model_available
        detail = {
            "purpose": purpose,
            "target": " / ".join(filter(None, (destination, host, model))),
            "sources": [],
        }
        if disabled:
            detail["reason"] = "模型服务尚未配置或未启用"
        with Repository(settings).transaction(write=True) as db:
            role(db)
            audit(db, "denied" if disabled else "sent", task, detail)
        if disabled:
            raise LibraryError(str(detail["reason"]), 409)
    else:
        task, destination = authorize(settings, purpose, model, payload, versions or [])
    outcome = "failed"
    result = {"purpose": purpose, "model": model}
    try:
        yield destination
        outcome = "success"
    except Exception as exc:
        result["reason"] = _failure_reason(exc)
        raise
    finally:
        with Repository(settings).transaction(write=True) as db:
            audit(db, outcome, task, result)
