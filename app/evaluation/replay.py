"""只读采集业务依据，使用与在线业务相同的计算函数复算。"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime

from app.changes.schemas import ChangeError
from app.design.schemas import Batch, Comparison
from app.design.service import compare, evaluate
from app.estimates.repository import fetch
from app.evaluation import professional
from app.fabrication import monitor
from app.feasibility.evidence import parse_clause
from app.operations.monitor import assess
from app.progress.store import DB, Data, get
from app.repository import Repository

# 通过标签独立判定误放行，避免把缺失证据计作通过。
LABELS = {
    "planning": ["已识别", "待核"],
    "design": ["入围", "冲突", "待论证", "待补证"],
    "equipment": ["正常", "异常", "缺证"],
    "manufacturing": ["未触发", "异常", "待补证"],
}
LABELS.update({k: v[1] for k, v in professional.SPECIAL.items()})
PASS = {v[0] for v in LABELS.values()}
TITLES = dict(
    planning="规划条件提取",
    design="方案筛查与比选",
    equipment="设备运行诊断",
    manufacturing="制造风险分析",
)


TITLES.update({k: v[0] for k, v in professional.SPECIAL.items()})


def freeze(db: DB, kind: str, key: int, subject: str, repo: Repository | None = None) -> Data:
    """从只读版本取证，保存计算所需的原始量及关联资料编号。"""
    if kind in professional.SPECIAL:
        if subject:
            raise ChangeError("专业结论仅允许使用业务版本编号")
        if not repo:
            raise ChangeError("缺少项目上下文")
        return professional.capture(db, kind, key, repo)
    if kind == "planning":
        row = db.execute(
            "SELECT version_id,payload FROM usable_chunks WHERE id=?", (key,)
        ).fetchone()
        if not row or not subject.strip() or subject not in json.loads(row[1])["text"]:
            raise ChangeError("请选取资料中可定位的原句")
        raw = json.loads(row[1])
        return dict(text=subject, version=row[0], chunk=key, page=raw.get("page"))
    if kind == "design":
        source = fetch(db, key, "batch", "comparison")
        record = source
        choice = {}
        if source["kind"] == "comparison":
            names = [x["name"] for x in source["data"]["rows"]]
            if subject not in names:
                raise ChangeError("方向未参与本次比选")
            choice = dict(names=names, weights=source["data"]["weights"])
            record = fetch(db, source["parent_id"], "batch")
        row = next((x for x in record["data"]["rows"] if x["name"] == subject), None)
        if not row:
            raise ChangeError("方向不属于该批次")
        run = fetch(db, record["parent_id"], "feasibility")["data"]
        links = []
        # 核验方向和归一化排名均依赖整批候选，冻结全部相关版本。
        seen = set()
        for candidate in record["data"]["rows"]:
            for attr, category in (
                ("cost_id", "cost"),
                ("carbon_id", "carbon"),
                ("estimate_id", "estimate"),
            ):
                src = candidate["input"].get(attr)
                if src and src not in seen:
                    report = fetch(db, src, category)
                    links.append(report)
                    seen.add(src)
                    ref = report["data"].get("estimate_id")
                    if ref and ref not in seen:
                        links.append(fetch(db, ref, "estimate"))
                        seen.add(ref)
        return dict(
            run=run,
            batch=record["data"]["request"],
            subject=subject,
            batch_id=record["id"],
            estimate_id=row.get("estimate_id"),
            option=row["input"],
            choice=choice,
            links=links,
            parent=record["parent_id"],
            original=row["group"],
        )
    if kind == "equipment":
        d = get(db, key, "fm_diagnosis")["data"]
        return dict(
            asset=d["asset"],
            version=d["asset_id"],
            start=d["start"],
            rows=d["rows"],
            refs=d["citations"],
            original=d["status"],
            rule=d["rule"],
        )
    d = get(db, key, "fab_run")["data"]
    return dict(
        config=d["batch"],
        version=d["batch_id"],
        log=d["log_id"],
        layer=d["layer"],
        until=d["until"],
        rows=get(db, d["log_id"], "fab_log")["data"]["rows"],
        original=d["status"],
        rule=d["rule"],
    )


def design_result(data: Data) -> Data:
    """在内存中重建只含冻结清单的查询环境，禁止向项目写入派生成果。"""
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE ledger_versions(id INTEGER PRIMARY KEY,kind TEXT,payload TEXT)"
        )
        db.executemany(
            "INSERT OR IGNORE INTO ledger_versions VALUES(?,?,?)",
            [(r["id"], r["kind"], json.dumps(r["data"])) for r in data["links"]],
        )
        model = Batch.model_validate(data["batch"])
        # 条款可引用同批其他候选，筛选只能发生在整批核算完成之后。
        rows = evaluate(db, model, data["run"])
        comparison = compare(
            rows, Comparison(batch_id=data.get("batch_id", 1), **data.get("choice", {}))
        )
        rows = comparison["rows"]
        target = next(r for r in rows if r["name"] == data["subject"])
        return dict(
            **target,
            ranking=comparison["ranking"],
            shortlist=[r["name"] for r in rows if r["group"] == LABELS["design"][0]],
            reasons={
                r["name"]: dict(
                    group=r["group"],
                    points=r.get("points"),
                    score=r.get("score"),
                    gaps=r["gaps"],
                    checks=r["checks"],
                )
                for r in rows
            },
            blocked=comparison["blocked"],
            weights=comparison["weights"],
        )


def calculate(kind: str, data: Data) -> Data:
    """返回可逐字段比对的判定、数值、依据及风险项。"""
    if kind in professional.SPECIAL:
        return professional.replay(kind, data)
    if kind == "planning":
        terms = parse_clause(data["text"])
        pending = [v["value"] for v in terms if v.get("pending")]
        return dict(
            status="待核" if pending or not terms else "已识别",
            terms=terms,
            missing=pending or ([] if terms else ["无可核实的条件"]),
            sources=[data["chunk"]],
        )
    if kind == "design":
        row = design_result(data)
        return dict(
            status=row["group"],
            ranking=row["ranking"],
            shortlist=row["shortlist"],
            reasons=row["reasons"],
            blocked=row["blocked"],
            weights=row["weights"],
            metrics=row["metrics"],
            missing=row["gaps"],
            checks=row["checks"],
            sources=[x["source"] for x in row["checks"] if x.get("source")],
            cost=row["cost"],
            carbon=row["carbon"],
        )
    if kind == "equipment":
        metrics, signals, missing, status = assess(
            data["asset"], data["rows"], datetime.fromisoformat(data["start"])
        )
        return dict(
            status=status,
            metrics=metrics,
            risks=signals,
            missing=missing,
            sources=[c["chunk_id"] for c in data["refs"]],
        )
    query = monitor.Run(log_id=data["log"], layer=data["layer"], until=data["until"])
    row = monitor.assess(query, data["config"], data["rows"], data["version"])
    return dict(
        status=row["status"],
        metrics=row["metrics"],
        risks=row["flags"],
        missing=row["missing"],
        maturity=row["maturity"],
        sources=[data["log"], data["config"]["source"]],
    )


def numeric_unit(path: str, actual: Data | None) -> str:
    """仅业务实测量、金额和碳总量可放宽，禁止调用方用容差匹配编号。"""
    parts = path.split(".")
    if path in {"cost.total", "carbon.total", "cost.subtotal", "carbon.subtotal"}:
        return str(
            (actual or {}).get(parts[0], {}).get("unit", "")
            if actual and actual.get(parts[0])
            else "按原报告"
        )
    if path in ("total", "subtotal", "delta") and actual and actual.get("unit"):
        return str(actual["unit"])
    if path == "maturity":
        return "°C·h"
    if path == "limit" and actual is None:
        return "原单位"
    if len(parts) == 3 and parts[0] == "metrics" and parts[-1] in {"mean", "value", "average"}:
        return str((actual or {}).get("metrics", {}).get(parts[1], {}).get("unit", ""))
    if (
        len(parts) == 2
        and parts[0] == "metrics"
        and parts[1] in {"area", "height", "public", "daylight"}
    ):
        return {"area": "m²", "height": "m", "public": "m²", "daylight": "m"}[parts[1]]
    return ""


def differences(
    expected: object,
    actual: object,
    tolerance: float = 0,
    prefix: str = "",
    limits: Data | None = None,
) -> list[Data]:
    """人工预期支持部分字段；基线与运行输出比较时由调用方补上新增字段。"""
    if isinstance(expected, dict) and isinstance(actual, dict):
        return [
            d
            for k, v in expected.items()
            for d in differences(
                v, actual.get(k), tolerance, (prefix + "." if prefix else "") + k, limits
            )
        ]
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        return [
            d
            for i, v in enumerate(expected)
            for d in differences(v, actual[i], tolerance, f"{prefix}[{i}]", limits)
        ]
    if (
        limits
        and prefix in limits
        and isinstance(actual, str)
        and isinstance(expected, (int, float, str))
    ):
        from decimal import Decimal, InvalidOperation

        try:
            if abs(Decimal(str(expected)) - Decimal(actual)) <= Decimal(
                str(limits[prefix]["absolute"])
            ):
                return []
        except InvalidOperation:
            pass
    if type(expected) in (int, float) and type(actual) in (int, float):
        # 旧标注仅对已登记的实测字段保留兼容。引用、限值和各类标识始终精确。
        allowed = 0.0
        if (
            limits
            and prefix in limits
            and not prefix.startswith(
                ("sources", "terms", "checks", "reasons", "ranking", "shortlist")
            )
        ):
            allowed = limits[prefix]["absolute"]
        elif numeric_unit(prefix, None) or (
            prefix.startswith("metrics.") and prefix.endswith((".mean", ".value", ".average"))
        ):
            allowed = tolerance
        if abs(expected - actual) <= allowed:
            return []
    elif expected == actual and type(expected) is type(actual):
        return []
    return [dict(field=prefix, expected=expected, actual=actual)]


def version_diff(before: Data, after: Data) -> list[Data]:
    """版本差异同时包含新增和删除的字段，人工判据仍支持子集匹配。"""
    changed = differences(before, after)
    paths = {item["field"] for item in changed}
    for item in differences(after, before):
        if item["field"] not in paths:
            changed.append(
                dict(field=item["field"], expected=item["actual"], actual=item["expected"])
            )
    return changed
