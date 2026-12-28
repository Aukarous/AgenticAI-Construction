"""清单与采购接口。预览、入库和计算各自独立，历史只读。"""

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, Response, UploadFile

from app.changes.schemas import ChangeError
from app.estimates.excel import LABELS, preview, template
from app.estimates.repository import PROFESSIONS, catalog, fetch, save
from app.estimates.schemas import Bid, Compare, Estimate, Evaluation, Offers, Package
from app.repository import Repository
from app.tools.bids import evaluate
from app.tools.ledger import compare, references
from app.tools.workbook import MAX_BYTES


def ledger_router(repo: Repository) -> APIRouter:
    """本机用户通过统一项目会话读写，与资料、审查共享访问范围。"""
    router = APIRouter(tags=["造价、隐含碳与采购"])
    packages = "/procurement/packages"

    @router.get("/estimates/options")
    def options() -> dict[str, Any]:
        """表单按同一套类型、单位和默认值生成。"""
        return {
            "labels": LABELS,
            "estimate": Estimate.model_json_schema(),
            "package": Package.model_json_schema(),
            "bid": Bid.model_json_schema(),
        }

    @router.get("/estimates/template")
    def download(kind: Literal["estimate", "bids"] = "estimate") -> Response:
        """下载清单或供应商报价模板。"""
        return template(kind == "bids")

    @router.post("/estimates/import")
    def parse(
        file: Annotated[UploadFile, File()], kind: Literal["estimate", "bids"] = "estimate"
    ) -> dict[str, Any]:
        """预览时不分配版本或改变项目状态。"""
        return preview(file.file.read(MAX_BYTES + 1), kind == "bids")

    @router.get("/estimates")
    def books() -> list[dict[str, Any]]:
        """列出方案及修订。"""
        with repo.transaction() as db:
            return catalog(db, "estimate")

    @router.post("/estimates", status_code=201)
    def create(book: Estimate) -> dict[str, int]:
        """保存完整清单，防止一个版本混入后续变动的基础数据。"""
        with repo.transaction(write=True) as db:
            return {"id": save(db, "estimate", book.name, book, book.change_id)}

    @router.get("/estimates/{key}")
    def detail(key: int) -> dict[str, Any]:
        """回看清单或作为另存版本的起点。"""
        with repo.transaction() as db:
            return fetch(db, key, "estimate")

    @router.get("/estimates/{key}/reference")
    def reference(key: int, code: str) -> dict[str, Any]:
        """允许单独建包时直接核对行预算和碳排依据，无需先生成报告。"""
        with repo.transaction() as db:
            return references(Estimate.model_validate(fetch(db, key, "estimate")["data"]), code)

    @router.post("/estimates/{key}/{kind}")
    def calculate(
        key: int, kind: Literal["cost", "carbon"], options: Compare
    ) -> dict[str, Any]:
        """两个版本和结果在同一事务中固定，保留原始依据。"""
        with repo.transaction(write=True) as db:
            row = fetch(db, key, "estimate")
            base = fetch(db, options.baseline_id, "estimate") if options.baseline_id else None
            if base and base["id"] == key:
                raise ChangeError("基准与拟用版本相同")
            if (
                base
                and base["change_id"]
                and row["change_id"]
                and base["change_id"] != row["change_id"]
            ):
                raise ChangeError("基准和拟用清单关联了不同变更")
            book = Estimate.model_validate(row["data"])
            old = Estimate.model_validate(base["data"]) if base else None
            data = dict(
                rule_version="1.0",
                estimate_id=key,
                baseline_id=options.baseline_id,
                estimate=row,
                baseline=base,
                result=compare(kind, book, old),
            )
            change = book.change_id or (old.change_id if old else None)
            return fetch(db, save(db, kind, book.name, data, change, key), kind)

    @router.get(packages)
    def listing() -> list[dict[str, Any]]:
        """读取采购包索引。"""
        with repo.transaction() as db:
            return catalog(db, "package")

    @router.post(packages, status_code=201)
    def register(package: Package) -> dict[str, int]:
        """关联采购量及口径由服务端复核，仍允许单独建包。"""
        with repo.transaction(write=True) as db:
            if package.estimate_id:
                row = fetch(db, package.estimate_id, "estimate")
                book = Estimate.model_validate(row["data"])
                line = next((v for v in book.lines if v.code == package.line_code), None)
                if not line or (line.quantity, line.unit, book.currency) != (
                    package.quantity,
                    package.unit,
                    package.currency,
                ):
                    raise ChangeError("清单行、数量、单位或币种与指定版本不一致")
                if book.change_id and package.change_id and book.change_id != package.change_id:
                    raise ChangeError("采购包和清单关联变更不一致")
                package = package.model_copy(
                    update={"change_id": book.change_id or package.change_id}
                )
            return {
                "id": save(
                    db, "package", package.name, package, package.change_id, package.estimate_id
                )
            }

    @router.get(packages + "/{key}")
    def package_detail(key: int) -> dict[str, Any]:
        """提供修订底稿和本包所有报价批次。"""
        with repo.transaction() as db:
            row = fetch(db, key, "package")
            row["versions"] = [v for v in catalog(db, "bids") if v["parent_id"] == key]
            return row

    @router.post(packages + "/{key}/bids", status_code=201)
    def submit(key: int, offers: Offers) -> dict[str, int]:
        """保留未通过校验的供应商业务事实，评分时再逐家列出原因。"""
        with repo.transaction(write=True) as db:
            row = fetch(db, key, "package")
            return {"id": save(db, "bids", row["name"], offers, row["change_id"], key)}

    @router.get(packages + "/{key}/bids/{batch}")
    def quotes(key: int, batch: int) -> dict[str, Any]:
        """取回历史整组报价供修订。"""
        with repo.transaction() as db:
            row = fetch(db, batch, "bids")
            if row["parent_id"] != key:
                raise ChangeError("报价批次与采购包不一致")
            return row

    @router.post(packages + "/{key}/evaluate")
    def score(key: int, request: Evaluation) -> dict[str, Any]:
        """评估只读指定报价批次和采购包。"""
        with repo.transaction(write=True) as db:
            row = fetch(db, key, "package")
            package = Package.model_validate(row["data"])
            bids = fetch(db, request.bids_id, "bids")
            if bids["parent_id"] != key:
                raise ChangeError("报价批次与采购包不一致")
            result = evaluate(key, package, Offers.model_validate(bids["data"]))
            source = fetch(db, package.estimate_id, "estimate") if package.estimate_id else None
            if source:
                result["reference"] = references(
                    Estimate.model_validate(source["data"]), package.line_code
                )
                for offer in result["rows"]:
                    budget = result["reference"]["budget"]
                    carbon = result["reference"]["carbon_per_unit"]
                    offer["cost_delta"] = (
                        offer["total"] - budget if budget is not None else None
                    )
                    offer["carbon_delta"] = (
                        offer["carbon"] - carbon
                        if carbon is not None and offer["carbon"] is not None
                        else None
                    )
            data = dict(
                rule_version="1.0",
                package=row,
                bids=bids,
                result=result,
                estimate_id=package.estimate_id,
                estimate=source,
            )
            return fetch(
                db,
                save(db, "evaluation", package.name, data, package.change_id, key),
                "evaluation",
            )

    @router.get("/analyses")
    def history() -> list[dict[str, Any]]:
        """为历史页和变更选择器返回专业与输入版本。"""
        with repo.transaction() as db:
            rows = catalog(db, *PROFESSIONS)
            links = db.execute("""SELECT id,json_extract(payload,'$.baseline_id'),json_extract(payload,'$.estimate_id')
                FROM ledger_versions WHERE kind IN ('cost','carbon','evaluation')""")
            ids = {k: (b, e) for k, b, e in links}
            for row in rows:
                row["baseline_id"], row["estimate_id"] = ids[row["id"]]
            return rows

    @router.get("/analyses/{key}")
    def report(key: int) -> dict[str, Any]:
        """返回包括输入、计算规则及逐行证据的完整快照。"""
        with repo.transaction() as db:
            return fetch(db, key, *PROFESSIONS)

    @router.get("/analyses/{key}/export")
    def export(key: int) -> Response:
        """按原始精度导出 JSON，避免电子表格执行原始资料中的公式文本。"""
        return Response(
            json.dumps(report(key), ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="analysis-{key}.json"'},
        )

    return router
