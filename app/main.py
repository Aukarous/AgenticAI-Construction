"""FastAPI 入口，工作台与接口在同一来源提供，无需跨域配置。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agent import RoleViolation
from app.core import ROOT, Settings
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
from app.service import CoordinationService
from app.workbook import MAX_BYTES, WorkbookError, parse_workbook


def create_app(settings: Settings | None = None) -> FastAPI:
    """装配单项目服务，允许测试使用隔离的临时数据库。"""
    config = settings or Settings.from_env()
    repository = Repository(config)
    service = CoordinationService(repository)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        """仅在服务真正启动时初始化存储。"""
        repository.initialize()
        yield

    api = FastAPI(title="筑序 AI · 设计协调服务", lifespan=lifespan)
    router = APIRouter(prefix="/api/v1")
    api.mount("/workbench", StaticFiles(directory=ROOT / "app" / "web"), name="workbench")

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
    def workbench() -> str:
        """仅服务版加载协调模块，独立 HTML 保持离线且不访问接口。"""
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        assets = (
            '<link rel="stylesheet" href="/workbench/coordination.css">'
            '<script defer src="/workbench/coordination.js"></script>'
        )
        return html.replace("</head>", assets + "</head>", 1)

    @router.get("/health")
    def health() -> dict[str, str | bool]:
        """检查数据库表可读性，提示前端是否使用演示台账。"""
        with repository.transaction() as db:
            db.execute("SELECT id FROM reports LIMIT 1").fetchone()
        return {"status": "ok", "demo": config.demo}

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

    api.include_router(router)
    return api


app = create_app()
