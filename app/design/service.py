"""在硬约束、证据和口径检查通过后才对同一批次评分。"""

import sqlite3
from typing import Any

from app.changes.schemas import ChangeError
from app.design.schemas import Batch, Comparison, Option
from app.estimates.repository import fetch
from app.feasibility.schemas import Brief, Rules, Site
from app.tools.massing import calculate, expand
from app.tools.site import layers

Data = dict[str, Any]


def finance(db: sqlite3.Connection, v: Option, row: Data) -> None:
    """复用不可变清单测算，基准、排除项和单位保留在比较边界中。"""
    estimate = v.estimate_id
    for kind, key in (("cost", v.cost_id), ("carbon", v.carbon_id)):
        if not key:
            row[kind] = None
            continue
        report = fetch(db, key, kind)["data"]
        if estimate and estimate != report["estimate_id"]:
            raise ChangeError("同一方案的造价与碳必须来自同一清单")
        estimate = report["estimate_id"]
        book = report["estimate"]["data"]
        result = report["result"]
        current = result["current"]
        missing = list(current["missing"])
        if kind == "cost":
            row["currency"] = book["currency"]
        if book.get("area") is None or abs(float(book["area"]) - row["gross"]) > 0.01:
            missing.append("清单面积与方案建筑面积不一致或未登记")
        row[kind] = dict(
            id=key,
            total=current["total"],
            subtotal=current["subtotal"],
            delta=result["delta"],
            unit=result["unit"],
            missing=missing,
            risks=result["risks"],
            boundary=[
                result["unit"],
                book["currency"] if kind == "cost" else "A1-A3",
                book["exclusions"],
                sorted({x["component"] for x in book["lines"]}),
                sorted(book["required"]),
            ],
        )
    row["estimate_id"] = estimate
    if estimate:
        fetch(db, estimate, "estimate")


def evaluate(db: sqlite3.Connection, batch: Batch, run: Data) -> list[Data]:
    """所有候选共用同一场地和规则快照，专项报告只绑定一个方向。"""
    brief = Brief.model_validate(run["brief"])
    rules = Rules.model_validate(run["constraints"])
    shapes = layers(Site.model_validate(run["site"]))
    results = []
    linked = set()
    options = expand(batch)
    unknown = {r.subject for r in rules.rules} - {
        "全地块",
        brief.zone,
        *(o.name for o in options),
    }
    if unknown:
        raise ChangeError("未识别的条款适用对象：" + "、".join(sorted(unknown)))
    # 同一批计算在内存中冻结规则，不携带外部模型状态。
    for option in options:
        row = calculate(option, brief, rules, shapes)
        finance(db, option, row)
        if row["estimate_id"]:
            if row["estimate_id"] in linked:
                raise ChangeError("同一清单不能重复分配给多个方案")
            linked.add(row["estimate_id"])
        row["input"] = option.model_dump(mode="json")
        # 地块与受体距离只定位，方案专项报告或有依据的系数在轮廓计算中判断。
        flags = {v["status"] for v in row["checks"]} | {
            r["status"] for r in run["risks"] if "distance" not in r
        }
        if row["receptors"] and option.daylight is not None:
            row["daylight_report"] = option.daylight_source
        if not any(c["status"] != "不适用" for c in row["checks"]):
            row["gaps"].append("没有适用条款")
        row["needs_evidence"] = bool("缺证" in flags or row["gaps"] or not flags - {"不适用"})
        row["needs_review"] = bool("待论证" in flags or row["warnings"])
        if "冲突" in flags:
            row["group"] = "冲突"
        elif row["needs_evidence"]:
            row["group"] = "待补证"
        elif row["needs_review"]:
            row["group"] = "待论证"
        else:
            row["group"] = "入围"
        results.append(row)
    return results


def compare(rows: list[Data], choice: Comparison) -> dict[str, Any]:
    """仅入围且量纲一致时做极差归一化，平值列等分，不用零填补缺项。"""
    names = set(choice.names)
    selected = [r for r in rows if not names or r["name"] in names]
    weights = {k: v for k, v in choice.weights.items() if v}
    if (
        not weights
        or names
        and (len(names) != len(choice.names) or len(names) != len(selected))
    ):
        raise ChangeError("请核对方案名称并至少设置一个正权重")
    eligible = [r for r in selected if r["group"] == "入围"]
    blocked = []
    for kind in ("cost", "carbon"):
        reports = [r[kind] for r in eligible]
        if kind in weights and (
            any(not m or m["missing"] or m["total"] is None for m in reports)
            or len({str(m["boundary"]) for m in reports if m}) > 1
        ):
            blocked.append(kind + " 缺测算、存在缺项或核算边界不同")
    for r in eligible:
        # 总面积与分业态偏差等权，避免盈亏相抵或未分配面积虚增得分。
        use_gap = sum(abs(x) for x in r["use_delta"].values() if x is not None)
        values = {**r["metrics"], "area": (abs(r["delta"]) + use_gap) / 2}
        r["use_gap"] = use_gap
        for kind in ("cost", "carbon"):
            if r[kind] and r[kind]["total"] is not None:
                values[kind] = float(r[kind]["total"])
        r["values"] = values
        for key in weights:
            if values.get(key) is None:
                blocked.append(key + " 缺值")
    if eligible and not blocked:
        for r in eligible:
            r["points"] = {}
        for key, weight in weights.items():
            values = [r["values"][key] for r in eligible]
            low, high = min(values), max(values)
            for r in eligible:
                value = r["values"][key]
                distance = high - value if key in ("public", "daylight") else value - low
                r["points"][key] = (
                    (1 - distance / (high - low) if high > low else 1)
                    * 100
                    * weight
                    / sum(weights.values())
                )
        for r in eligible:
            r["score"] = round(sum(r["points"].values()), 4)
    ordered = sorted(selected, key=lambda x: -x.get("score", -1))
    return dict(
        rows=ordered,
        blocked=sorted(set(blocked)),
        weights=weights,
        ranking=[r["name"] for r in ordered if "score" in r],
    )
