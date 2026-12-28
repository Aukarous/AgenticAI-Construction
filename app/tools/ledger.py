"""本地清单计算。缺数和零值分开处理，模型只能解释既有结论。"""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.changes.schemas import ChangeError
from app.estimates.schemas import Estimate, Specification

Rows = list[dict[str, Any]]
ZERO = Decimal(0)


def money(value: Decimal) -> Decimal:
    """每行结算到分，合计和导出的明细可核对。"""
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def key(row: Specification) -> tuple[str, str, str]:
    """规格、单位、口径三者同时一致才能直接比较。"""
    return row.spec, row.unit, row.basis


def price(book: Estimate) -> dict[str, Any]:
    """保留待询价项，即使所有行都缺价也能生成补证清单。"""
    rates = {key(r): r for r in book.rates}
    rows: Rows = []
    subtotal = ZERO
    gaps = []
    for line in book.lines:
        rate = rates.get(key(line))
        issues = []
        if not line.source:
            issues.append("缺工程量来源")
        if not rate or rate.price is None:
            issues.append("未匹配单价，请核对规格、单位及计量口径")
        elif not rate.source or not rate.quoted:
            issues.append("缺报价日期或依据")
        amount = None
        if issues:
            gaps.append(line.code + " · " + "、".join(issues))
        else:
            assert rate and rate.price is not None
            amount = money(line.quantity * rate.price)
            subtotal += amount
        rows.append(
            dict(
                code=line.code,
                quantity=line.quantity,
                price=rate.price if rate else None,
                amount=amount,
                issues=issues,
                source=line.source,
                rate_source=rate.source if rate else "",
            )
        )
    allowance = sum((money(r.amount) for r in book.allowances), ZERO)
    return dict(
        lines=rows,
        subtotal=subtotal,
        allowance=allowance,
        total=None if gaps else subtotal + allowance,
        missing=gaps,
    )


def emissions(book: Estimate) -> dict[str, Any]:
    """仅合并相同边界与指标；换算必须有独立的单位面积质量依据。"""
    factors = {f.factor_id: f for f in book.factors}
    required = set(book.required)
    present = {line.component for line in book.lines}
    gaps = [f"缺少构件 · {item}" for item in sorted(required - present)]
    risks: list[str] = []
    if not book.area:
        risks.append("缺少核算面积，无法折算单位面积排放")
    if not required:
        gaps.append("未定义必需构件")
    rows: Rows = []
    subtotal = ZERO
    for line in book.lines:
        f = factors.get(line.factor_id)
        issues = []
        qty = line.quantity
        if not line.source:
            issues.append("缺工程量来源")
        if not f or f.component != line.component or f.value is None:
            issues.append("缺匹配构件的碳因子")
        else:
            if f.scope != "A1-A3" or f.indicator != "GWP-total":
                issues.append("核算范围或指标不符")
            if not f.source:
                issues.append("缺因子来源")
            if not f.verified:
                risks.append(line.code + " · 产品环境声明未核实，仅供筛选")
            if (
                line.unit == "m²"
                and f.unit == "kg"
                and line.mass_per_m2
                and line.conversion_ref
            ):
                qty *= line.mass_per_m2
            elif line.unit != f.unit or line.unit not in ("m²", "kg"):
                issues.append("单位不匹配或缺少质量换算依据")
        amount = None
        if issues:
            gaps.append(line.code + " · " + "、".join(issues))
        else:
            assert f and f.value is not None
            amount = qty * f.value
            subtotal += amount
        rows.append(
            dict(
                code=line.code,
                quantity=qty,
                unit=f.unit if f else None,
                factor=line.factor_id,
                amount=amount,
                issues=issues,
                source=line.source,
                factor_source=f.source if f else "",
            )
        )
    return dict(
        lines=rows,
        subtotal=subtotal,
        total=None if gaps else subtotal,
        intensity=round(subtotal / book.area, 6) if book.area and not gaps else None,
        missing=gaps,
        risks=risks,
    )


def movement(old: Estimate, new: Estimate, before: Rows, after: Rows) -> Rows:
    """使用旧价计算量差，新量计算价差；分位舍入尾差归到价差。"""
    left = {line.code: (line, row) for line, row in zip(old.lines, before, strict=True)}
    right = {line.code: (line, row) for line, row in zip(new.lines, after, strict=True)}
    rows: Rows = []
    for code in sorted(left.keys() | right.keys()):
        row: dict[str, Any] = {"code": code}
        if code not in left:
            row.update(status="新增", delta=right[code][1]["amount"])
        elif code not in right:
            amount = left[code][1]["amount"]
            row.update(status="删除", delta=-amount if amount is not None else None)
        else:
            a, x = left[code]
            b, y = right[code]
            if key(a) != key(b) or a.component != b.component:
                row.update(status="构件、规格、单位或口径变化")
            elif x["amount"] is None or y["amount"] is None:
                row.update(status="未定价")
            else:
                delta = y["amount"] - x["amount"]
                volume = money((b.quantity - a.quantity) * x["price"])
                row.update(
                    status="可比",
                    delta=delta,
                    quantity_effect=volume,
                    price_effect=delta - volume,
                )
        rows.append(row)
    return rows


def compare(kind: str, new: Estimate, old: Estimate | None) -> dict[str, Any]:
    """汇总专业结果，基准缺项时只给出可核实的单版数据。"""
    cost = kind == "cost"
    calculate = price if cost else emissions
    if cost and old and old.currency != new.currency:
        raise ChangeError("跨币种无法比较造价")
    current = calculate(new)
    base = calculate(old) if old else None
    gaps = list(current["missing"])
    risks = current.get("risks", []).copy()
    unit = new.currency if cost else "kgCO₂e"
    title = "造价" if cost else "隐含碳 A1-A3 · GWP-total"
    total = current["total"]
    summary = (
        f"{title}合计 {total} {unit}"
        if total is not None
        else f"{title}待补证，已核算小计 {current['subtotal']} {unit}"
    )
    delta = percent = None
    changes: Rows = []
    if base and old:
        gaps.extend("基准 · " + x for x in base["missing"])
        risks.extend("基准 · " + x for x in base.get("risks", []))
        if cost:
            changes = movement(old, new, base["lines"], current["lines"])
        elif (
            old.area != new.area
            or set(old.required) != set(new.required)
            or old.exclusions != new.exclusions
            or {line.component for line in new.lines} != {line.component for line in old.lines}
        ):
            gaps.append("两版核算面积、构件范围或排除项不同，无法直接比较")
        if not gaps:
            delta = total - base["total"]
            percent = round(delta * 100 / base["total"], 2) if base["total"] else None
            summary += f"，较基准差额 {delta} {unit}" + (
                f"（{percent}%）" if percent is not None else "（基准为零）"
            )
            if delta > 0:
                risks.append(title + "增加")
    if not cost and new.exclusions:
        summary += f"；排除项：{new.exclusions}"
    if cost and base:
        current["allowance_delta"] = current["allowance"] - base["allowance"]
    return dict(
        summary=summary,
        unit=unit,
        current=current,
        baseline=base,
        movement=changes,
        delta=delta,
        percent=percent,
        missing=gaps,
        risks=risks,
        favorable=delta is not None and delta < 0,
    )


def references(book: Estimate, code: str) -> dict[str, Any]:
    """采购限定单行同单位取数，缺项保留问题供另行询价。"""
    line = next((v for v in book.lines if v.code == code), None)
    if not line or not line.quantity:
        raise ChangeError("请选择有采购数量的清单行")
    priced = next(r for r in price(book)["lines"] if r["code"] == code)
    carbon = next(r for r in emissions(book)["lines"] if r["code"] == code)
    return dict(
        budget=priced["amount"],
        rate_source=priced["rate_source"],
        carbon_per_unit=carbon["amount"] / line.quantity
        if carbon["amount"] is not None
        else None,
        factor_source=carbon["factor_source"],
        issues=priced["issues"] + carbon["issues"],
    )
