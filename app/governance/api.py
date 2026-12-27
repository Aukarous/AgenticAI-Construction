"""项目成员、资料等级、调用决定及独立审计接口。"""

import json
import secrets
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app.governance.access import (
    CLEARANCE,
    LEVELS,
    Credentials,
    Level,
    Member,
    actor,
    add,
    audit,
    digest,
    identity,
    password_hash,
    require,
    role,
    scope,
)
from app.governance.gate import levels, origin, reviewer_for, session
from app.knowledge.schemas import Contract, LibraryError
from app.repository import Repository


class Classification(Contract):
    """按原件定级，下调必须说明理由。"""

    level: Level
    reason: str = Field(min_length=1, max_length=500)


class Decision(Contract):
    """身份由会话取得，拒绝客户端代签。"""

    decision: Literal["approve", "reject", "cancel"]
    reason: str = Field(min_length=1, max_length=500)


class Access:
    """单项目部署中的请求身份在整个业务调用和后台任务内有效。"""

    def __init__(self, app: ASGIApp, repo: Repository) -> None:
        """静态资源可在登录前加载。"""
        self.app = app
        self.repo = repo

    async def __call__(self, environ: Scope, receive: Receive, send: Send) -> None:
        """优先检查来源，拒绝无会话访问已启用成员管理的项目。"""
        path = environ.get("path", "")
        if environ["type"] != "http" or not path.startswith("/api/"):
            await self.app(environ, receive, send)
            return
        req = Request(environ)
        token = req.cookies.get("project_session", "")
        try:
            if (
                req.method != "GET"
                and req.headers.get("origin")
                and urlsplit(req.headers["origin"]).netloc != req.headers.get("host")
            ):
                raise LibraryError("请从工作台执行操作", 403)
            name = identity(self.repo, token)
            actor.set(name)
            session.set(digest(token) if name else "")
            from app.governance.gate import ticket

            ticket.set("")
            origin.set(("", (), ""))
            declared = req.headers.get("x-data-level", "internal")
            if declared not in LEVELS:
                raise LibraryError("无效的请求等级")
            scope.set((declared, req.headers.get("x-purpose", "")[:100]))
            if (
                not name
                and not path.startswith("/api/v1/governance/")
                and path != "/api/v1/health"
            ):
                with self.repo.transaction() as db:
                    if (
                        not db.execute("SELECT 1 FROM project_members").fetchone()
                        and req.client
                        and req.client.host
                        not in {"127.0.0.1", "::1", "localhost", "testclient"}
                    ):
                        raise LibraryError("请在本机初始化项目账号", 403)
            if path not in {
                "/api/v1/governance/login",
                "/api/v1/governance/me",
                "/api/v1/health",
                "/api/v1/governance/logout",
            }:
                with self.repo.transaction() as db:
                    current = role(db)
                    if (
                        current != "demo"
                        and req.method == "POST"
                        and path.rstrip("/").endswith("/review")
                        and "/checks/" not in path
                    ):
                        require(db, "lead", "admin", "security")
                    # 历史台账、报告和工作流包含衍生证据，统一按项目最高等级保护。
                    if current != "demo" and (
                        not path.startswith("/api/v1/governance/")
                        or path.rstrip("/").endswith("/resume")
                    ):
                        highest = max(
                            (
                                LEVELS.index(r[0])
                                for r in db.execute(
                                    "SELECT DISTINCT level FROM source_policies"
                                )
                            ),
                            default=1,
                        )
                        if CLEARANCE[current] < highest:
                            raise LibraryError(
                                "项目含超出当前权限的资料，请由安全负责人核定访问范围", 403
                            )
        except LibraryError as exc:
            await JSONResponse({"detail": str(exc)}, status_code=exc.status)(
                environ, receive, send
            )
            return
        await self.app(environ, receive, send)


def install(api: FastAPI, repo: Repository) -> APIRouter:
    """每个项目单独维护登录会话与审批资格。"""
    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.exceptions import RequestValidationError

    @api.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError) -> Response:
        """认证失败时省略校验器回显的口令，业务表单沿用原有校验提示。"""
        if request.url.path.rstrip("/") in {
            "/api/v1/governance/login",
            "/api/v1/governance/members",
        }:
            return JSONResponse(
                {"detail": "请核对账号、岗位及至少十二位的密码"}, status_code=422
            )
        return await request_validation_exception_handler(request, exc)

    api.add_middleware(Access, repo=repo)
    router = APIRouter(tags=["项目授权"])

    @router.get("/governance/me")
    def me() -> dict[str, Any]:
        """登录前仅公开是否已配置成员。"""
        with repo.transaction() as db:
            configured = bool(db.execute("SELECT 1 FROM project_members").fetchone())
            return {
                "name": actor.get(),
                "role": role(db) if actor.get() else "",
                "configured": configured,
                "private": bool(repo.settings.private_url and repo.settings.private_key),
                "internal_external": repo.settings.internal_external,
            }

    @router.post("/governance/login")
    def login(data: Credentials, response: Response) -> dict[str, str]:
        """验证口令后只下发浏览器不可读的随机会话。"""
        with repo.transaction(write=True) as db:
            row = db.execute(
                "SELECT * FROM project_members WHERE active=1 AND name=?", (data.name,)
            ).fetchone()
            salt, stored = row["password"].split(":") if row else ("invalid", "")
            valid = secrets.compare_digest(password_hash(data.password, salt), stored)
            if row and valid:
                token = secrets.token_urlsafe(32)
                db.execute("DELETE FROM project_sessions WHERE expires<=?", (int(time.time()),))
                db.execute(
                    "INSERT INTO project_sessions VALUES(?,?,?)",
                    (digest(token), data.name, int(time.time()) + 28800),
                )
                audit(db, "登录", "session", row["role"], data.name)
                response.set_cookie(
                    "project_session",
                    token,
                    httponly=True,
                    samesite="strict",
                    max_age=28800,
                    path="/api/v1",
                )
                return {"name": data.name, "role": row["role"]}
            audit(db, "登录失败", "session", data.name)
        raise LibraryError("账号或口令错误", 401)

    @router.post("/governance/logout")
    def logout(response: Response) -> dict[str, bool]:
        """服务端撤销会话。"""
        with repo.transaction(write=True) as db:
            db.execute("DELETE FROM project_sessions WHERE digest=?", (session.get(),))
            audit(db, "退出", "session", "")
        response.delete_cookie("project_session", path="/api/v1")
        return {"ok": True}

    @router.post("/governance/members", status_code=201)
    def member(data: Member) -> dict[str, str]:
        """创建独立项目账号。"""
        with repo.transaction(write=True) as db:
            add(db, data)
        return {"name": data.name, "role": data.role}

    @router.get("/governance/members")
    def members() -> list[dict[str, Any]]:
        """仅列出非敏感账号属性。"""
        with repo.transaction() as db:
            require(db, "admin")
            return [dict(r) for r in db.execute("SELECT name,role,active FROM project_members")]

    @router.post("/governance/members/{name}/disable")
    def disable(name: str) -> dict[str, bool]:
        """停用成员的全部会话及未使用授权。"""
        with repo.transaction(write=True) as db:
            require(db, "admin")
            if (
                name == actor.get()
                or not db.execute(
                    "UPDATE project_members SET active=0 WHERE name=? AND active=1", (name,)
                ).rowcount
            ):
                raise LibraryError("不能停用自己或未知成员", 409)
            db.execute("DELETE FROM project_sessions WHERE name=?", (name,))
            db.execute(
                "UPDATE approval_requests SET status='revoked' WHERE (applicant=? OR reviewer=?) AND status IN ('pending','approved')",
                (name, name),
            )
            audit(db, "停用", name, "会话及许可已撤销")
        return {"ok": True}

    @router.patch("/document-versions/{vid}/classification")
    def classify(vid: int, data: Classification) -> dict[str, Any]:
        """版本与同源副本遵循最严策略。"""
        with repo.transaction(write=True) as db:
            require(db, "admin", "security")
            before = levels(db, [vid])[0]
            db.execute(
                """INSERT INTO source_policies VALUES(?,?,?,1)
                ON CONFLICT(version_id) DO UPDATE SET level=excluded.level,actor=excluded.actor,revision=revision+1""",
                (vid, data.level, actor.get()),
            )
            after = levels(db, [vid])[0]
            for task in db.execute(
                "SELECT id,sources FROM approval_requests WHERE status IN ('pending','approved')"
            ):
                if any(s["hash"] == before["hash"] for s in json.loads(task["sources"])):
                    db.execute(
                        "UPDATE approval_requests SET status='revoked' WHERE id=?",
                        (task["id"],),
                    )
                    audit(db, "分级变更撤销许可", task["id"], vid)
            audit(db, "核定资料", str(vid), [before["level"], after["level"], data.reason])
            return after

    @router.get("/governance/sources")
    def sources() -> list[dict[str, Any]]:
        """资料清单按版本区分待分级、在用与归档。"""
        with repo.transaction() as db:
            require(db, "admin", "security")
            return levels(db, [r[0] for r in db.execute("SELECT id FROM document_versions")])

    @router.get("/governance/approvals")
    def approvals() -> list[dict[str, Any]]:
        """等待工作跨重启保留，自动标记过期或变更的许可。"""
        with repo.transaction(write=True) as db:
            who = role(db)
            result = []
            for row in db.execute("SELECT * FROM approval_requests ORDER BY created DESC"):
                applicant = row["applicant"] == actor.get()
                if (
                    not applicant
                    and who not in reviewer_for(row["level"], row["purpose"])
                    and who != "admin"
                ):
                    continue
                item = dict(row)
                item["mine"] = applicant
                item["sources"] = json.loads(row["sources"])
                if item["status"] in {"pending", "approved"}:
                    state = (
                        "expired"
                        if row["expires"] <= int(time.time())
                        else "stale"
                        if levels(db, [s["id"] for s in item["sources"]]) != item["sources"]
                        else ""
                    )
                    if state:
                        db.execute(
                            "UPDATE approval_requests SET status=? WHERE id=?",
                            (state, row["id"]),
                        )
                        audit(db, state, row["id"], "许可已失效")
                        item["status"] = state
                item["can_decide"] = (
                    not applicant
                    and who in reviewer_for(row["level"], row["purpose"])
                    and item["status"] == "pending"
                )
                item["can_resume"] = bool(
                    applicant
                    and item["status"] == "approved"
                    and db.execute(
                        "SELECT 1 FROM approval_retry WHERE task=?", (row["id"],)
                    ).fetchone()
                )
                result.append(item)
            return result

    @router.post("/governance/approvals/{task}/decision")
    def decide(task: str, data: Decision) -> dict[str, str]:
        """条件更新防止两个复核人同时批准，撤销权归原申请人。"""
        with repo.transaction(write=True) as db:
            row = db.execute("SELECT * FROM approval_requests WHERE id=?", (task,)).fetchone()
            if not row:
                raise LibraryError("审批记录不存在", 404)
            if data.decision == "cancel":
                if actor.get() != row["applicant"]:
                    raise LibraryError("仅申请人可撤销", 403)
            elif actor.get() == row["applicant"] or role(db) not in reviewer_for(
                row["level"], row["purpose"]
            ):
                raise LibraryError("需要独立且具备审批资格的账号", 403)
            if row["status"] != "pending" and not (
                data.decision == "cancel" and row["status"] == "approved"
            ):
                raise LibraryError("已处理，请刷新", 409)
            items = json.loads(row["sources"])
            if (
                row["expires"] <= int(time.time())
                or levels(db, [s["id"] for s in items]) != items
            ):
                raise LibraryError("来源变化或审批已过期", 409)
            status = {"approve": "approved", "reject": "rejected", "cancel": "cancelled"}[
                data.decision
            ]
            db.execute(
                "UPDATE approval_requests SET status=?,reviewer=?,reason=? WHERE id=?",
                (status, actor.get(), data.reason, task),
            )
            audit(db, status, task, data.reason)
        return {"status": status}

    @router.post("/governance/approvals/{task}/resume")
    def resume(task: str) -> object:
        """申请人重启后可继续相同问答或识别，最终出站时再次校验全部内容。"""
        from app.governance.gate import ticket
        from app.knowledge.models import answer
        from app.knowledge.schemas import Question
        from app.knowledge.service import KnowledgeService

        with repo.transaction() as db:
            row = db.execute(
                """SELECT a.*,r.operation,r.arguments FROM approval_requests a
             JOIN approval_retry r ON a.id=r.task WHERE a.id=? AND a.applicant=?""",
                (task, actor.get()),
            ).fetchone()
            if not row or row["status"] != "approved" or row["expires"] <= int(time.time()):
                raise LibraryError("没有可继续的授权", 409)
            sources = json.loads(row["sources"])
            ids = [s["id"] for s in sources]
            if levels(db, ids) != sources:
                raise LibraryError("依据已发生变化", 409)
            context = json.loads(row["context"])
        scope.set((context[1], context[2]))
        ticket.set(task)

        service = KnowledgeService(repo)
        if row["operation"] == "工程建议":
            question = Question.model_validate_json(row["arguments"])
            return answer(repo.settings, question, service.lookup(question))
        if row["operation"] == "单页识别":
            return service.recognize_fragment(ids[0], int(row["arguments"]))
        return service.reparse(ids[0], True)

    @router.get("/governance/events")
    def events(
        task: str = "",
        user: str = "",
        source: int | None = None,
        since: int = 0,
        until: int = 2**40,
    ) -> list[dict[str, Any]]:
        """按任务、人员、资料和时间查询，限制每次返回的条数。"""
        with repo.transaction() as db:
            require(db, "admin", "security")
            return [
                dict(r)
                for r in db.execute(
                    """SELECT * FROM governance_events
            WHERE (?='' OR task=?) AND (?='' OR actor=?) AND created BETWEEN ? AND ?
            AND (? IS NULL OR EXISTS(SELECT 1 FROM json_each(detail,'$.sources') WHERE value=?)
            OR (action='核定资料' AND task=cast(? AS TEXT))) ORDER BY id DESC LIMIT 500""",
                    (task, task, user, user, since, until, source, source, source),
                )
            ]

    return router
