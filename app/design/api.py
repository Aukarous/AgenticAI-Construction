"""项目可行性、方案推演与取舍记录的同源接口。"""

import json
from io import BytesIO
from typing import Any

from fastapi import APIRouter, Response, UploadFile
from openpyxl import Workbook
from pydantic import ValidationError

from app.changes.schemas import ChangeError
from app.design.history import KINDS, draft, lineage, outdated
from app.design.schemas import Batch, Benchmark, Comparison, Option, Pair, Selection
from app.design.service import compare, evaluate
from app.estimates.repository import catalog, fetch, save
from app.feasibility.evidence import extract, verify
from app.feasibility.schemas import Brief, Extract, Market, Rules, Run, Site, Survey
from app.repository import Repository
from app.tools.massing import expand
from app.tools.site import feasibility, layers
from app.tools.workbook import MAX_BYTES, read_tables

Data = dict[str, Any]
TABLES = {"调查": Survey, "市场": Market, "方案": Option}


def design_router(repo: Repository) -> APIRouter:
    """每次写入只提交一个完整版本。"""
    router = APIRouter(tags=["项目可行性与体量比选"])

    @router.get("/design/history")
    def history() -> list[Data]:
        """台账只列轻量索引。"""
        with repo.transaction() as db:
            return catalog(db, *KINDS, "estimate", "cost", "carbon")

    @router.get("/design/records/{key}")
    @router.get("/design/comparisons/{key}")
    def detail(key: int) -> Data:
        """历史照原样返回，额外附上目前受影响的方案。"""
        with repo.transaction() as db:
            chain = lineage(db, key)
            result = next(iter(chain.values()))
            item = chain.get("comparison") or chain.get("batch")
            if item:
                result["stale"] = outdated(
                    db, repo, chain["feasibility"]["data"], item["data"]["rows"]
                )
            result["history"] = {k: v["id"] for k, v in chain.items()}
            return result

    @router.get("/design/records/{key}/export")
    def export(key: int) -> Response:
        """下载含证据、操作者和输入参数的完整历史链。"""
        with repo.transaction() as db:
            return Response(
                json.dumps(lineage(db, key), ensure_ascii=False, indent=2),
                media_type="application/json",
                headers={"Content-Disposition": f"attachment; filename=design-{key}.json"},
            )

    @router.get("/design/template")
    def template() -> Response:
        """给可选工作表生成字段表头。"""
        book = Workbook()
        book.remove(book.active)
        for name, model in TABLES.items():
            book.create_sheet(name).append(list(model.model_fields))
        output = BytesIO()
        book.save(output)
        return Response(
            output.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=design.xlsx"},
        )

    @router.post("/design/import")
    def upload(file: UploadFile) -> Data:
        """清洗工作簿，预览时不写库。"""
        data = read_tables(file.file.read(MAX_BYTES + 1), TABLES)
        result = {}
        for name, rows in data.items():
            items = []
            for index, row in enumerate(rows, 2):
                try:
                    if name == "方案" and "uses" in row:
                        row["uses"] = json.loads(str(row["uses"]))
                    if name == "市场" and hasattr(row.get("date"), "date"):
                        row["date"] = row["date"].date()
                    items.append(
                        TABLES[name]
                        .model_validate(row)
                        .model_dump(mode="json", exclude_none=True)
                    )
                except (ValueError, ValidationError) as exc:
                    raise ChangeError(
                        f"{name} 第 {index} 行格式错误，请核对表头和数值"
                    ) from exc
            result[name] = items
        return result

    @router.post("/feasibility/briefs")
    def briefs(item: Brief) -> int:
        """同名任务书另存新版本。"""
        with repo.transaction(write=True) as db:
            return save(db, "brief", item.name, item)

    @router.post("/feasibility/constraints/extract")
    def candidates(request: Extract) -> list[Data]:
        """返回待核对原句，禁止直接替换在用条款。"""
        return extract(repo, request)

    @router.post("/feasibility/constraint-sets")
    def constraints(item: Rules) -> int:
        """固定条款、出处与当时的资料状态。"""
        with repo.transaction(write=True) as db:
            sources = verify(db, repo, item)
            return save(
                db,
                "constraints",
                item.name,
                {**item.model_dump(mode="json"), "sources": sources},
            )

    @router.post("/feasibility/sites/import")
    def sites(item: Site) -> int:
        """校验场地几何后再保存。"""
        layers(item)
        with repo.transaction(write=True) as db:
            return save(db, "site", item.name, item)

    @router.post("/feasibility/runs")
    def run(request: Run) -> Data:
        """保留当前人口径、优先级和地理叠加事实。"""
        with repo.transaction(write=True) as db:
            brief = Brief.model_validate(fetch(db, request.brief_id, "brief")["data"])
            site = Site.model_validate(fetch(db, request.site_id, "site")["data"])
            data = fetch(db, request.rules_id, "constraints")["data"]
            rules = Rules(name=data["name"], rules=data["rules"])
            if verify(db, repo, rules) != data["sources"]:
                raise ChangeError("依据已修订，请核对新条款", 409)
            result = feasibility(brief, site)
            if any(
                r.metric in ("floors", "height") and r.subject in (brief.zone, "全地块")
                for r in rules.rules
            ):
                for r in result["risks"]:
                    if (
                        r["topic"] == "高度与体量"
                        and r["status"] == "缺证"
                        and not any(
                            v.topic == r["topic"] and v.region in (brief.zone, "全地块")
                            for v in site.surveys
                        )
                        and r["source"] == site.source
                    ):
                        r.update(status="不适用", advice="转入逐方案规则核对")
            payload = {
                **request.model_dump(),
                **result,
                "brief": brief.model_dump(mode="json"),
                "site": site.model_dump(mode="json"),
                "constraints": rules.model_dump(mode="json"),
                "sources": data["sources"],
            }
            return fetch(db, save(db, "feasibility", brief.name, payload), "feasibility")

    @router.post("/design/options/preview")
    def preview(batch: Batch) -> Data:
        """先预览组合量，不产生批次。"""
        options = expand(batch)
        return dict(count=len(options), examples=options[:3])

    @router.post("/design/batches")
    def batch_create(batch: Batch) -> Data:
        """冻结计算结果和关联台账。"""
        with repo.transaction(write=True) as db:
            run = fetch(db, batch.run_id, "feasibility")
            rows = evaluate(db, batch, run["data"])
            if outdated(db, repo, run["data"], rows):
                raise ChangeError("任务书、条款、场地或清单已修订，请使用新版复算", 409)
            payload = dict(request=batch.model_dump(mode="json"), rows=rows, rule_version="1.0")
            return fetch(
                db, save(db, "batch", run["name"], payload, parent=batch.run_id), "batch"
            )

    @router.post("/design/batches/{key}/estimate")
    def quantity(key: int, name: str) -> dict[str, int]:
        """只移交可核实的建筑面积，价格、碳因子仍由项目清单提供。"""
        from app.estimates.schemas import Estimate, Line

        with repo.transaction(write=True) as db:
            batch = fetch(db, key, "batch")
            row = next((r for r in batch["data"]["rows"] if r["name"] == name), None)
            if not row:
                raise ChangeError("方案不存在", 404)
            if row["estimate_id"]:
                return {"id": row["estimate_id"]}
            existing = db.execute(
                "SELECT id FROM ledger_versions WHERE kind='estimate' AND parent_id=? AND json_extract(payload,'$.lines[0].source')=?",
                (key, f"方案批次 #{key} · {name}"),
            ).fetchone()
            if existing:
                return {"id": existing[0]}
            run = fetch(db, batch["parent_id"], "feasibility")["data"]
            if outdated(db, repo, run, [row]):
                raise ChangeError("关联版本发生变化，请复算", 409)
            line = Line(
                code="AREA",
                component="地上建筑",
                spec="地上建筑",
                basis="建筑面积",
                unit="m²",
                quantity=round(row["gross"], 4),
                source=f"方案批次 #{key} · {name}",
            )
            if line.quantity <= 0:
                raise ChangeError("体量小于清单精度")
            book = Estimate(
                name=f"体量{key} · {name}"[:80],
                area=line.quantity,
                lines=[line],
                required=["地上建筑"],
            )
            return {"id": save(db, "estimate", book.name, book, parent=key)}

    @router.post("/design/batches/{key}/benchmark")
    def benchmark(key: int, reference: Benchmark) -> Data:
        """将已知结论与筛查输出逐个对齐，零分母的指标保留空值。"""
        with repo.transaction(write=True) as db:
            batch = fetch(db, key, "batch")
            rows = [r for r in batch["data"]["rows"] if r["name"] in reference.expected]
            if len(rows) != len(reference.expected):
                raise ChangeError("预标注方向须属于当前批次")
            differences = []
            hard = missed = unknown = false_pass = checks = cited = 0
            for row in rows:
                expected = reference.expected[row["name"]]
                actual = row["group"]
                if expected != actual:
                    differences.append(dict(name=row["name"], expected=expected, actual=actual))
                if expected == "冲突":
                    hard += 1
                    missed += actual != "冲突"
                if expected == "待补证":
                    unknown += 1
                    false_pass += actual == "入围"
                for rule in row["checks"]:
                    if rule["status"] != "不适用":
                        checks += 1
                        cited += bool(rule["source"])
            result = dict(
                count=len(rows),
                miss_rate=missed / hard if hard else None,
                unsafe_rate=false_pass / unknown if unknown else None,
                source_rate=cited / checks if checks else None,
                conflicts=hard,
                unknown=unknown,
                checks=checks,
                differences=differences,
                **reference.model_dump(),
            )
            return fetch(
                db, save(db, "benchmark", batch["name"], result, parent=key), "benchmark"
            )

    @router.post("/design/comparisons")
    def comparisons(choice: Comparison) -> Data:
        """重设权重会生成独立比较记录。"""
        with repo.transaction(write=True) as db:
            chain = lineage(db, choice.batch_id)
            if next(iter(chain)) != "batch":
                raise ChangeError("请选择批次")
            result = compare(chain["batch"]["data"]["rows"], choice)
            if outdated(db, repo, chain["feasibility"]["data"], result["rows"]):
                raise ChangeError("所选方案需先复算", 409)
            return fetch(
                db,
                save(db, "comparison", chain["batch"]["name"], result, parent=choice.batch_id),
                "comparison",
            )

    @router.post("/design/selections")
    def selections(item: Selection) -> Data:
        """记录备选取舍，允许选取风险方案用于变更研究。"""
        with repo.transaction(write=True) as db:
            source = fetch(db, item.comparison_id, "comparison")
            rows = source["data"]["rows"]
            if len(set(item.names)) != len(item.names) or set(item.names) - {
                r["name"] for r in rows
            }:
                raise ChangeError("请核查入选列表")
            run = lineage(db, item.comparison_id)["feasibility"]["data"]
            if outdated(db, repo, run, [r for r in rows if r["name"] in item.names]):
                raise ChangeError("所选方案需先复算", 409)
            return fetch(
                db,
                save(db, "selection", source["name"], item, parent=item.comparison_id),
                "selection",
            )

    @router.post("/design/selections/{key}/change-draft")
    def create_draft(key: int, pair: Pair) -> dict[str, int]:
        """幂等创建方向对，供现有协作界面继续编辑。"""
        with repo.transaction(write=True) as db:
            return {"id": draft(db, repo, key, pair.before, pair.after)}

    @router.get("/design/fields")
    def fields() -> Data:
        """工作台复用服务端的枚举、默认值和字段类型。"""
        from app.feasibility.schemas import Rule

        return {
            model.__name__: model.model_json_schema()["properties"]
            for model in (Brief, Rule, Survey, Market, Option)
        }

    return router
