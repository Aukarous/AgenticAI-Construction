"""变更比较计算。金额最后一步取整，缺少基准时不产生误导性百分比。"""

from decimal import ROUND_HALF_UP, Decimal


def money(amount: Decimal) -> str:
    """金额保留两位小数。"""
    return str(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def cost(area: Decimal, base: Decimal, proposal: Decimal) -> dict[str, str | None]:
    """同面积比较两种已安装单价，不隐含工期及配套费用。"""
    a, b = area * base, area * proposal
    delta = b - a
    ratio = (
        str((100 * delta / a).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)) if a else None
    )
    return {"original": money(a), "proposed": money(b), "delta": money(delta), "percent": ratio}


def carbon(base: Decimal, proposal: Decimal, area: Decimal | None) -> dict[str, str | None]:
    """仅比较申报边界内的隐含碳，不将寿命差折算为全生命周期值。"""
    delta = proposal - base
    return {"per_m2": str(delta), "total_kg": str(delta * area) if area else None}


def lead_time(weeks: int, baseline: int | None) -> str:
    """供应周期差使用周为单位。"""
    if baseline is None:
        return f"{weeks} 周"
    delta = weeks - baseline
    change = "与基准相同" if not delta else f"{'增加' if delta > 0 else '缩短'} {abs(delta)} 周"
    return f"{weeks} 周（{change}）"
