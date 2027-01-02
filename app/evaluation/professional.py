"""从工程审查与清单台账取得不可变依据，所有重算仅返回值。"""

import json

from app.changes.schemas import ChangeError
from app.checks.engine import Launch, Rule
from app.checks.engine import evaluate as verify
from app.checks.service import collect, current
from app.estimates.repository import fetch
from app.estimates.schemas import Estimate, Offers, Package
from app.progress.store import DB, Data
from app.repository import Repository
from app.tools.bids import evaluate
from app.tools.ledger import compare, references

SPECIAL = {
    "bim": ("模型审查", ["通过", "发现", "待核验"]),
    "cost": ("清单造价", ["可比", "缺证", "超支"]),
    "carbon": ("材料隐含碳", ["可比", "缺证", "增加"]),
    "procurement": ("供应商评审", ["入围", "缺证", "未入围"]),
}


def sources(db: DB) -> list[Data]:
    """批量索引只读已经完成的业务报告，编号与领域必须成对使用。"""
    rows = [
        dict(workflow="bim", id=r[0], title="模型审查 · " + r[1])
        for r in db.execute(
            "SELECT id,created FROM check_runs WHERE status='done' ORDER BY id DESC"
        )
    ]
    for r in db.execute(
        "SELECT id,kind,name FROM ledger_versions WHERE kind IN ('carbon','cost','evaluation') ORDER BY id DESC"
    ):
        rows.append(
            dict(id=r[0], workflow="procurement" if r[1] == "evaluation" else r[1], title=r[2])
        )
    return rows


def capture(db: DB, kind: str, key: int, repo: Repository) -> Data:
    """严格校验专业，版本失效的审查不能借用现行模型计算历史结论。"""
    if kind == "bim":
        row = db.execute(
            "SELECT * FROM check_runs WHERE id=? AND status='done'", (key,)
        ).fetchone()
        if not row:
            raise ChangeError("找不到已完成的审查", 404)
        request = Launch.model_validate_json(row["request"])
        rules = [(v["id"], v["rule"]) for v in json.loads(row["coverage"])]
        if not current(db, repo, row):
            raise ChangeError("资料已变更，请从现行依据重新审查", 409)
        instances, observations = collect(db, request)
        return dict(
            run=key,
            rules=rules,
            versions=request.versions,
            objects=instances,
            facts=observations,
            snapshot=json.loads(row["snapshot"]),
            original=[v["counts"] for v in json.loads(row["coverage"])],
        )
    report = fetch(db, key, "evaluation" if kind == "procurement" else kind)
    d = report["data"]
    inputs = {k: v for k, v in d.items() if k != "result"}
    return dict(
        report=key,
        kind=kind,
        change=report["change_id"],
        revision=report["revision"],
        inputs=inputs,
        rule=d.get("rule_version"),
        original=d["result"]["summary"],
    )


def replay(kind: str, data: Data) -> Data:
    """保留金额和排放的十进制精度，对比前按业务台账格式编码。"""
    return json.loads(
        json.dumps(recompute(kind, data), ensure_ascii=False, default=str, allow_nan=False)
    )


def recompute(kind: str, data: Data) -> Data:
    """业务引擎只消费冻结对象，复算不写业务表。"""
    if kind == "bim":
        report = verify(
            [(i, Rule.model_validate(item)) for i, item in data["rules"]],
            data["objects"],
            data["facts"],
        )
        found = report["findings"]
        pending = [f["reason"] for f in found if f["state"] == "待核验"]
        status = (
            "发现"
            if any(f["state"] == "发现" for f in found)
            else "待核验"
            if pending
            else "通过"
        )
        return dict(
            status=status,
            missing=pending,
            checks=report["coverage"],
            findings=found,
            objects=sorted(
                {x["object_id"] for f in found for x in f["evidence"] if x.get("object_id")}
            ),
            sources=data["versions"],
        )
    d = data["inputs"]
    if kind == "procurement":
        package = Package.model_validate(d["package"]["data"])
        report = evaluate(d["package"]["id"], package, Offers.model_validate(d["bids"]["data"]))
        if d.get("estimate"):
            link_budget(
                report, Estimate.model_validate(d["estimate"]["data"]), package.line_code
            )
        eligible = [x["vendor"] for x in report["rows"] if x["rank"] is not None]
        return dict(
            status="未入围" if not eligible else "缺证" if report["missing"] else "入围",
            suppliers=report["rows"],
            ranking=eligible,
            shortlist=[x["vendor"] for x in report["rows"] if x["rank"] == 1],
            missing=report["missing"],
            sources=[
                d["package"]["id"],
                d["bids"]["id"],
                *[x["quote"] for x in report["rows"]],
            ],
            reference=report.get("reference"),
        )
    book = Estimate.model_validate(d["estimate"]["data"])
    old = Estimate.model_validate(d["baseline"]["data"]) if d.get("baseline") else None
    value = compare(kind, book, old)
    delta = value["delta"]
    status = (
        "缺证"
        if value["missing"] or value["current"]["total"] is None
        else (SPECIAL[kind][1][2] if delta is not None and delta > 0 else "可比")
    )
    lines = value["current"]["lines"]
    return dict(
        status=status,
        missing=value["missing"],
        risks=value["risks"],
        lines=lines,
        unit=value["unit"],
        total=value["current"]["total"],
        subtotal=value["current"]["subtotal"],
        delta=delta,
        baseline=value["baseline"],
        movement=value["movement"],
        sources=[d["estimate_id"], *([d["baseline_id"]] if old else [])]
        + [x[k] for x in lines for k in ("rate_source", "factor_source") if x.get(k)],
    )


def link_budget(result: Data, book: Estimate, line: str) -> None:
    """比选与回放按同一预算行和排放口径比较。"""
    result["reference"] = references(book, line)
    for offer in result["rows"]:
        budget = result["reference"]["budget"]
        carbon = result["reference"]["carbon_per_unit"]
        offer["cost_delta"] = offer["total"] - budget if budget is not None else None
        offer["carbon_delta"] = (
            offer["carbon"] - carbon
            if carbon is not None and offer["carbon"] is not None
            else None
        )
