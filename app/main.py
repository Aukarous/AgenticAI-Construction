"""FastAPI 入口，工作台与接口在同一来源提供，无需跨域配置。"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agents.coordination import RoleViolation
from app.changes.api import change_router
from app.changes.schemas import ChangeError
from app.changes.service import ChangeService
from app.core import ROOT, Settings
from app.estimates.api import ledger_router
from app.knowledge.api import knowledge_router
from app.knowledge.schemas import LibraryError
from app.models.api import model_router
from app.repository import ConflictError, MissingReport, Repository
from app.schemas import (
    ImportBatch,
    Issue,
    Report,
    ReportHeader,
    ReportRequest,
    Review,
    Rfi,
    Statistics,
)
from app.tools.workbook import MAX_BYTES, WorkbookError, parse_workbook
from app.workflows.coordination import CoordinationService


def create_app(
    settings: Settings | None = None, *, restart: Callable[[], None] | None = None
) -> FastAPI:
    """装配单项目服务。仅由本机启动入口传入当前进程的重启回调。"""
    config = settings or Settings.from_env()
    repository = Repository(config)
    service = CoordinationService(repository)
    changes = ChangeService(repository)
    instance = uuid4().hex
    restarting = False

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        """仅在服务真正启动时初始化存储。"""
        repository.initialize()
        from app.evaluation.jobs import resume

        await run_in_threadpool(resume, repository)
        from app.checks.service import process

        # 上次未提交结论的任务可从已冻结的资料重新计算。
        with repository.transaction(write=True) as db:
            db.execute("UPDATE check_runs SET status='queued' WHERE status='running'")
            queued = [
                r[0] for r in db.execute("SELECT id FROM check_runs WHERE status='queued'")
            ]
            # 只迁移旧库，保留调用历史，旧版待办直接失效。
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='approval_requests'"
            ).fetchone():
                db.execute(
                    """UPDATE approval_requests SET status=CASE status
                    WHEN 'used' THEN 'interrupted' ELSE 'revoked' END
                    WHERE status IN ('pending','approved','used')"""
                )
        for key in queued:
            await run_in_threadpool(process, repository, key)
        # 仅恢复未完成的执行或已领取的人工决定，待审批次等待人工输入。
        for run_id in changes.store.initialize():
            await run_in_threadpool(changes.process, run_id)

        async def synchronize() -> None:
            """后台重试持久队列，失败时保留任务并让普通检索继续可用。"""
            from app.knowledge.vectorstore import sync_pending

            while True:
                try:
                    with repository.transaction() as db:
                        pending = db.execute(
                            "SELECT 1 FROM vector_sync_jobs LIMIT 1"
                        ).fetchone()
                    if pending:
                        await asyncio.to_thread(sync_pending, repository)
                except (LibraryError, OSError, RuntimeError, ValueError):
                    pass
                await asyncio.sleep(5)

        from app.inspections.jobs import dispatch

        scanner = asyncio.create_task(dispatch(repository))
        worker = asyncio.create_task(synchronize()) if config.local_embedding else None
        try:
            yield
        finally:
            scanner.cancel()
            await asyncio.gather(scanner, return_exceptions=True)
            if worker:
                worker.cancel()
                try:
                    await worker
                except asyncio.CancelledError:
                    pass

    api = FastAPI(title="筑序 AI · 设计协调服务", lifespan=lifespan)
    router = APIRouter(prefix="/api/v1")
    api.mount("/workbench", StaticFiles(directory=ROOT / "app" / "web"), name="workbench")

    @api.exception_handler(ChangeError)
    @api.exception_handler(LibraryError)
    async def library_error(_: Request, error: LibraryError | ChangeError) -> JSONResponse:
        """仅反馈经过分类的资料操作错误。"""
        return JSONResponse(status_code=error.status, content={"detail": str(error)})

    @api.exception_handler(MissingReport)
    @api.exception_handler(ConflictError)
    @api.exception_handler(WorkbookError)
    @api.exception_handler(RoleViolation)
    async def domain_error(_: Request, error: Exception) -> JSONResponse:
        """只对已知的业务异常公开提示，避免泄露本地文件路径。"""
        codes = {
            MissingReport: 404,
            ConflictError: 409,
            WorkbookError: 422,
            RoleViolation: 403,
        }
        return JSONResponse(status_code=codes[type(error)], content={"detail": str(error)})

    @api.get("/", response_class=HTMLResponse, include_in_schema=False)
    def workbench(response: Response) -> str:
        """仅服务版加载协调模块，独立 HTML 保持离线且不访问接口。"""
        # 不允许外部站点把本机控制按钮嵌入其他页面。
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        assets = (
            '<link rel="stylesheet" href="/workbench/coordination.css">'
            '<script defer src="/workbench/coordination.js"></script>'
            '<script defer src="/workbench/restart.js"></script>'
            '<link rel="stylesheet" href="/workbench/knowledge.css">'
            '<script defer src="/workbench/knowledge.js"></script>'
            '<link rel="stylesheet" href="/workbench/changes.css">'
            '<script defer src="/workbench/changes.js"></script>'
            '<link rel="stylesheet" href="/workbench/ledger.css">'
            '<script defer src="/workbench/ledger.js"></script>'
            '<link rel="stylesheet" href="/workbench/checks.css">'
            '<script defer src="/workbench/checks.js"></script>'
            '<link rel="stylesheet" href="/workbench/field.css">'
            '<script defer src="/workbench/field.js"></script>'
            '<link rel="stylesheet" href="/workbench/design.css">'
            '<script defer src="/workbench/design.js"></script>'
            '<link rel="stylesheet" href="/workbench/industry.css">'
            '<script defer src="/workbench/industry.js"></script>'
            '<link rel="stylesheet" href="/workbench/evaluation.css">'
            '<script defer src="/workbench/evaluation.js"></script>'
            '<script defer src="/workbench/evidence.js"></script>'
        )
        return html.replace("</head>", assets + "</head>", 1)

    @router.get("/health")
    def health(response: Response) -> dict[str, str | bool]:
        """检查数据库表可读性，提示前端是否使用演示台账。"""
        with repository.transaction() as db:
            db.execute("SELECT id FROM reports LIMIT 1").fetchone()
        response.headers["Cache-Control"] = "no-store"
        if restart is not None:
            response.headers["X-Workbench-Instance"] = instance
        return {"status": "ok", "demo": config.demo}

    @router.post("/service/restart", status_code=202)
    async def restart_service(request: Request, tasks: BackgroundTasks) -> dict[str, str]:
        """只接受本机同源页面对当前实例的请求，发送响应后再开始退出。"""
        nonlocal restarting
        host = request.headers.get("host")
        server = request.scope.get("server")
        port = server[1] if server else None
        suffix = "" if port == 80 else f":{port}"
        if (
            not request.client
            or request.client.host != "127.0.0.1"
            or port is None
            or host not in {f"127.0.0.1{suffix}", f"localhost{suffix}"}
            or request.headers.get("origin") != f"http://{host}"
        ):
            raise HTTPException(403, "只能从本机工作台重启服务")
        if restart is None:
            raise HTTPException(409, "当前启动方式未启用一键重启")
        if request.headers.get("X-Workbench-Instance") != instance:
            raise HTTPException(409, "服务实例已更换，请刷新页面")
        # 同一事件循环中检查并置位，中间不让出执行权，避免多标签页重复触发。
        if restarting:
            raise HTTPException(409, "服务正在重启")
        restarting = True
        tasks.add_task(restart)
        return {"status": "restarting"}

    @router.get("/issues")
    def issues() -> list[Issue]:
        """列出完整问题台账，包括已关闭记录。"""
        return repository.ledger().issues

    @router.get("/rfis")
    def rfis() -> list[Rfi]:
        """列出完整信息请求台账。"""
        return repository.ledger().rfis

    @router.post("/coordination/import", status_code=201)
    def import_records(batch: ImportBatch) -> dict[str, int]:
        """以 JSON 整批追加，编号冲突时全部回滚。"""
        return repository.import_batch(batch)

    @router.post(
        "/coordination/import/excel",
        status_code=201,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            }
        },
    )
    async def import_excel(request: Request) -> dict[str, int]:
        """接收原始 xlsx 数据流，解析和数据库操作放在线程池中。"""
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_BYTES:
                raise HTTPException(413, "文件上限为 2 MiB")
            data.extend(chunk)
        batch = await run_in_threadpool(parse_workbook, bytes(data))
        return await run_in_threadpool(repository.import_batch, batch)

    @router.get("/coordination/statistics")
    def statistics(as_of: date | None = None) -> Statistics:
        """指定统计日，省略时使用服务所在地区的当天日期。"""
        return service.statistics(as_of or date.today())

    @router.post("/coordination/reports", status_code=201)
    def generate(request: ReportRequest) -> Report:
        """生成待复核的周报，不修改任何台账。"""
        return service.generate(request)

    @router.get("/coordination/reports")
    def history() -> list[ReportHeader]:
        """按生成顺序倒序查看历史。"""
        return repository.history()

    @router.get("/coordination/reports/{report_id}")
    def detail(report_id: int) -> Report:
        """查看报告、生成依据及复核轨迹。"""
        return repository.get(report_id)

    @router.post("/coordination/reports/{report_id}/review")
    def review(report_id: int, decision: Review) -> Report:
        """登记人工复核结果，不自动分发或改变问题状态。"""
        return repository.review(report_id, decision)

    router.include_router(knowledge_router(repository))
    router.include_router(model_router(config))
    router.include_router(change_router(changes))
    from app.design.api import design_router
    from app.evaluation.api import router_for as evaluation_router
    from app.inspections.api import field_router
    from app.operations.api import industry_router
    from app.progress.api import progress_router

    router.include_router(evaluation_router(repository))
    router.include_router(industry_router(repository))
    router.include_router(design_router(repository))
    router.include_router(ledger_router(repository))
    router.include_router(progress_router(repository))
    router.include_router(field_router(repository))
    from app.checks.api import router_for
    from app.governance.api import install

    router.include_router(router_for(repository))
    router.include_router(install(api, repository))
    api.include_router(router)
    return api


app = create_app()
