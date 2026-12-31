"""计划版本、对比分析、现场联报与可复核导出。"""

import csv
import json
from datetime import date, datetime
from io import BytesIO, StringIO
from typing import Annotated, Literal

from fastapi import APIRouter, File, Response, UploadFile
from openpyxl import Workbook
from pydantic import ValidationError

from app.agents.progress import ProgressAnalyst
from app.changes.schemas import ChangeError
from app.estimates.repository import catalog as purchases
from app.estimates.repository import fetch
from app.inspections.schemas import Capture, Limits, Link, Repair
from app.inspections.service import open_items, ticket
from app.progress.schemas import Comparison, Observation, Plan, Report, Scenario, Snapshot
from app.progress.service import compare, join
from app.progress.store import Data, catalog, get, records, save
from app.repository import Repository
from app.tools.workbook import MAX_BYTES, read_tables

TABLES = {"plans": Plan, "actuals": Observation}
PUBLIC = ("snapshot", "comparison", "scenario", "report", "capture", "run", "mapping")


def spreadsheet(tables: dict[str, list[Data]], filename: str) -> Response:
    """导出单元格强制为文本或原生数值，避免资料名被解释为可执行公式。"""
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in tables.items():
        ws = wb.create_sheet(name)
        ws.freeze_panes = "B2"
        headers = list(dict.fromkeys(k for row in rows for k in row))
        ws.append(headers)
        for i, row in enumerate(rows, 2):
            for j, k in enumerate(headers, 1):
                value = row.get(k)
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False)
                if isinstance(value, str) and len(value) > 32767:
                    raise ChangeError("明细超出单元格限制，请导出 JSON")
                cell = ws.cell(i, j, value)
                if isinstance(value, str):
                    cell.data_type = "s"
        for cell in ws[1]:
            ws.column_dimensions[cell.column_letter].width = 20
    buf = BytesIO()
    wb.save(buf)
    return Response(
        buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
    )


def parse(content: bytes, name: str, kind: str) -> Data:
    """两表或单表预览；CSV 使用同一英文表头，保留空行之外的每条工程事实。"""
    if not content or len(content) > MAX_BYTES:
        raise ChangeError("请上传非空且不超过 2 MiB 的文件")
    source: Data = {}
    if name.lower().endswith(".xlsx"):
        source = read_tables(content, TABLES)
    elif name.lower().endswith(".csv"):
        try:
            reader = csv.DictReader(StringIO(content.decode("utf-8-sig")), strict=True)
            keys = reader.fieldnames or []
            if (
                not keys
                or len(keys) != len(set(keys))
                or set(keys) - TABLES[kind].model_fields.keys()
            ):
                raise ChangeError("请按模板核对 CSV 表头及导入类别")
            source[kind] = []
            for i, row in enumerate(reader, 2):
                if i > 1001 or None in row:
                    raise ChangeError(f"第 {i} 行超出范围")
                source[kind].append({k: v for k, v in row.items() if v})
        except (UnicodeDecodeError, csv.Error) as exc:
            raise ChangeError("请使用 UTF-8 CSV") from exc
    else:
        raise ChangeError("请选择 CSV 或 XLSX")
    for title, rows in source.items():
        for i, row in enumerate(rows, 2):
            for k, v in list(row.items()):
                if isinstance(v, datetime):
                    row[k] = v.date().isoformat()
                elif (
                    isinstance(v, (int, float))
                    and TABLES[title].model_fields[k].annotation is str
                ):
                    row[k] = str(v)
            try:
                TABLES[title].model_validate(row)
            except ValidationError as exc:
                raise ChangeError(
                    f"{title} 第 {i} 行，请检查 {exc.errors()[0]['loc']}"
                ) from exc
    try:
        return Snapshot.model_validate(dict(name=name, **source)).model_dump(mode="json")
    except ValidationError as exc:
        raise ChangeError(exc.errors()[0]["msg"]) from exc


def progress_router(repo: Repository) -> APIRouter:
    """以数据库主键读取固定批次，预览不产生业务流水。"""
    router = APIRouter(tags=["施工进度与现场报告"])

    @router.get("/progress/options")
    def options() -> Data:
        """下发正式字段及枚举，工作台直接沿用服务器的约束。"""
        return {
            m.__name__: m.model_json_schema()
            for m in [Plan, Observation, Scenario, Link, Capture, Limits, Repair]
        }

    @router.get("/progress")
    def index() -> Data:
        """供设计变更和工作台共用的版本目录。"""
        with repo.transaction() as db:
            return dict(
                records=catalog(db),
                packages=purchases(db, "package"),
                date=date.today().isoformat(),
            )

    @router.get("/progress/template")
    def template() -> Response:
        """下载空模板，表头顺序对应手填项目。"""
        return spreadsheet(
            {k: [dict.fromkeys(v.model_fields)] for k, v in TABLES.items()}, "progress"
        )

    @router.post("/progress/import")
    def preview(
        file: Annotated[UploadFile, File()], kind: Literal["plans", "actuals"] = "plans"
    ) -> Data:
        """导入前预览。"""
        return parse(file.file.read(MAX_BYTES + 1), file.filename or "", kind)

    @router.post("/progress/snapshots", status_code=201)
    def upload(request: Snapshot) -> Data:
        """版本与操作者同存，关联资料可在对比时重验。"""
        with repo.transaction(write=True) as db:
            return dict(id=save(db, "snapshot", request.name, request.model_dump(mode="json")))

    @router.post("/progress/comparisons", status_code=201)
    def comparison(request: Comparison) -> Data:
        """以确定的计划和日志生成不可变明细。"""
        with repo.transaction(write=True) as db:
            data = compare(db, repo, request)
            return get(
                db,
                save(
                    db,
                    "comparison",
                    f"{request.cutoff} · " + data["plan_name"],
                    data,
                    request.plan_id,
                ),
                "comparison",
            )

    @router.post("/progress/scenarios", status_code=201)
    def options_for_activity(request: Scenario) -> Data:
        """测算只保留条件，不记入造价台账。"""
        with repo.transaction(write=True) as db:
            origin = get(db, request.comparison_id, "comparison")["data"]
            if not any(
                r["activity_id"] == request.activity_id and r["zone_id"] == request.zone_id
                for r in origin["rows"]
            ):
                raise ChangeError("请选择本次对比中的工序和区域")
            data = request.model_dump(mode="json")
            if request.package_id:
                pkg = fetch(db, request.package_id, "package")
                if pkg["data"]["currency"] != request.currency:
                    raise ChangeError("测算币种和采购包不符")
                data["package"] = pkg["name"]
            data["result"] = ProgressAnalyst.scenario(data)
            return get(
                db,
                save(db, "scenario", request.destination, data, request.comparison_id),
                "scenario",
            )

    @router.post("/field/reports", status_code=201)
    def create(options: Report) -> Data:
        """报告永久保存计算时点的进度与已确认工单。"""
        with repo.transaction(write=True) as db:
            return get(
                db,
                save(
                    db, "report", str(options.as_of), join(db, options), options.comparison_id
                ),
                "report",
            )

    @router.get("/progress/versions/{key}")
    def detail(key: int) -> Data:
        """获取已登记资料的原始版本。"""
        with repo.transaction() as db:
            return get(db, key, *PUBLIC)

    @router.get("/field/reports/{key}")
    def read(key: int) -> Data:
        """历史报告原文只读，最新问题由另一个接口叠加。"""
        with repo.transaction() as db:
            return get(db, key, "report")

    @router.get("/field/reports/{key}/latest")
    def latest(key: int) -> Data:
        """区分后续变化与冻结数据。"""
        with repo.transaction() as db:
            history = get(db, key, "report")["data"]
            return dict(
                as_of=date.today(),
                open=open_items(db, date.today().isoformat()),
                later=[
                    ticket(db, t["id"])
                    for t in records(db, "issue")
                    if t["created"][:10] > history["as_of"]
                    or any(e["id"] > key for e in ticket(db, t["id"])["events"])
                ],
            )

    @router.get("/field/reports/{key}/export")
    def export(key: int, format: Literal["json", "xlsx"] = "json") -> Response:
        """返回结构化依据和方便筛选的台账。"""
        report = read(key)
        data = report["data"]
        if format == "xlsx":
            return spreadsheet(
                {
                    "报告": [
                        {k: v for k, v in report.items() if k != "data"}
                        | {k: v for k, v in data.items() if not isinstance(v, list)}
                    ],
                    "进度": data["rows"],
                    "现场问题": data["issues"],
                    # 有制造异常时再加明细页，兼容既有四表模板。
                    **({"制造异常": data["fabrication"]} if data.get("fabrication") else {}),
                    "调配方案": [dict(**r["data"], id=r["id"]) for r in data["scenarios"]],
                },
                f"field-{key}",
            )
        return Response(
            json.dumps(report, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="field-{key}.json"'},
        )

    return router
