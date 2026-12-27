"""在出站边界重新检查项目身份、来源快照和一次性审批许可。"""

import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.core import Settings
from app.governance.access import CLEARANCE, LEVELS, actor, audit, digest, role, scope
from app.knowledge.citations import intact
from app.knowledge.schemas import LibraryError
from app.repository import Repository

origin: ContextVar[tuple[str, tuple[int, ...], str]] = ContextVar(
    "origin", default=("", (), "")
)
batch_verified: ContextVar[str] = ContextVar("batch_verified", default="")
ticket: ContextVar[str] = ContextVar("ticket", default="")
session: ContextVar[str] = ContextVar("session", default="")


class Held(LibraryError):
    """由接口返回待审编号，业务层可同时反馈本机处理结果。"""

    def __init__(self, task: str, message: str, status: int = 409) -> None:
        """用统一错误类型阻止业务降级时误认为外部请求已成功。"""
        self.task = task
        super().__init__(message + " · " + task, status)


def bind(purpose: str, versions: list[int], extra: str = "") -> None:
    """来源仅从服务端已解析的版本或已计算的结果中取得。"""
    origin.set((purpose, tuple(sorted(set(versions))), extra))


def levels(db: sqlite3.Connection, versions: list[int]) -> list[dict[str, Any]]:
    """相同原件的任何别名都继承最高等级，分级调整使旧许可失效。"""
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


def reviewer_for(level: str, purpose: str) -> set[str]:
    """数据权限与业务审批岗位同时生效。"""
    if level == "restricted":
        return {"security"}
    if level == "confidential":
        return {"commercial", "security"}
    return {"lead", "security", "admin"}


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
    """先记录决定再发送，重复点击仅一个线程能原子领取相同批准。"""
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
        destination = route(settings, level, purpose)
        endpoint = (
            settings.private_url
            if destination == "private"
            else settings.embedding_url
            if purpose == "远程向量"
            else settings.model_url
        )
        target = destination + " / " + model
        context = [
            auth,
            declared,
            why,
            kind,
            digest(extra),
            digest(endpoint),
            settings.internal_external,
        ]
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
            target = destination + " / " + model
            context[5] = digest(settings.private_url if destination == "private" else endpoint)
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
        elif level != "public" or purpose in {"工程建议", "设计变更"}:
            # 许可只绑定一份固定请求，其他申请人的许可不能被复用。
            db.execute(
                "UPDATE approval_requests SET status='expired' WHERE status IN ('pending','approved') AND expires<=?",
                (now,),
            )
            permit = db.execute(
                """SELECT * FROM approval_requests WHERE applicant=? AND digest=?
             AND status IN ('pending','approved') ORDER BY created DESC LIMIT 1""",
                (user, fingerprint),
            ).fetchone()
            if ticket.get() and (not permit or permit["id"] != ticket.get()):
                blocked = "审批内容已变化，请刷新并重新发起"
            elif permit:
                task = permit["id"]
                if permit["status"] == "pending":
                    state = "pending"
                elif permit["reviewer"] == user or role(
                    db, permit["reviewer"]
                ) not in reviewer_for(level, purpose):
                    blocked = "审批资格发生变化"
                else:
                    db.execute(
                        "UPDATE approval_requests SET status='used',used_at=? WHERE id=? AND status='approved'",
                        (now, task),
                    )
            else:
                state = "pending"
                db.execute(
                    """INSERT INTO approval_requests
                  (id,applicant,purpose,level,target,sources,digest,status,expires,created,preview,context)
                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        task,
                        user,
                        purpose,
                        level,
                        target,
                        json.dumps(sources, ensure_ascii=False),
                        fingerprint,
                        state,
                        now + 3600,
                        now,
                        f"{len(json.dumps(payload, ensure_ascii=False).encode())} 字节 · {why[:100]}",
                        json.dumps(context, ensure_ascii=False),
                    ),
                )
        if state == "pending" and not blocked:
            # 暂存重新执行所需的业务标识。原始图像、凭据与模型响应不进入队列。
            if kind in {"工程建议", "扫描识别", "单页识别"}:
                db.execute(
                    "INSERT OR IGNORE INTO approval_retry VALUES(?,?,?)", (task, kind, extra)
                )
        if blocked:
            state = "denied"
            detail["reason"] = blocked
        audit(db, state, task, detail)
    if blocked:
        raise Held(task, blocked, 403)
    if state == "pending":
        raise Held(task, "已登记审批，获批后请原申请人继续相同操作", 409)
    return task, destination


@contextmanager
def outbound(
    settings: Settings,
    purpose: str,
    model: str,
    payload: object,
    versions: list[int] | None = None,
) -> Iterator[str]:
    """在外发前消耗许可，异常仅记录分类，禁止自动重复发送。"""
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
            db.execute(
                "UPDATE approval_requests SET status=? WHERE id=? AND status='used'",
                (outcome, task),
            )
            audit(db, outcome, task, {"purpose": purpose, "model": model})
