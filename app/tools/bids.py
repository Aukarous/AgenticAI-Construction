"""采购先校验口径与硬约束，再用同一采购包的固定锚点评分。"""

from decimal import Decimal
from typing import Any

from app.estimates.schemas import Offers, Package
from app.tools.ledger import money


def points(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    """低值优先，超出满分及零分边界的部分不再外推。"""
    return min(Decimal(100), max(Decimal(0), 100 * (high - value) / (high - low)))


def evaluate(package_id: int, package: Package, offers: Offers) -> dict[str, Any]:
    """只对合格报价使用百分制，按显示精度并列排名。"""
    c = package.criteria
    rows: list[dict[str, Any]] = []
    gaps = []
    for b in offers.bids:
        total = money(package.quantity * b.price + b.extras)
        flags = []
        if b.package_id != package_id:
            flags.append("采购包版本不符")
        if not b.accepted or not b.review_ref:
            flags.append("技术范围未核对或缺依据")
        if b.carbon is None or not b.carbon_ref:
            flags.append("缺少同口径碳排或依据")
        if total > package.budget:
            flags.append("超预算")
        if b.weeks > package.weeks:
            flags.append("交期过长")
        scores = {}
        score = None
        if flags:
            gaps.append(b.vendor + " · " + "、".join(flags))
        else:
            assert b.carbon is not None
            scores = {
                "cost": points(total, c.best_cost, package.budget),
                "time": points(Decimal(b.weeks), Decimal(c.best_weeks), Decimal(package.weeks)),
                "carbon": points(b.carbon, c.best_carbon, c.worst_carbon),
                "reliability": Decimal(25 * (b.reliability - 1)),
                "supply": Decimal(25 * (5 - b.supply)),
            }
            score = money(sum((v * getattr(c, k) for k, v in scores.items()), Decimal(0)) / 100)
        rows.append(
            dict(
                vendor=b.vendor,
                total=total,
                weeks=b.weeks,
                carbon=b.carbon,
                issues=flags,
                scores={k: money(v) for k, v in scores.items()},
                score=score,
                quote=b.quote_ref,
                rank=None,
            )
        )
    ranked = sorted((r for r in rows if r["score"] is not None), key=lambda r: -r["score"])
    for pos, row in enumerate(ranked):
        row["rank"] = (
            pos + 1
            if not pos or row["score"] != ranked[pos - 1]["score"]
            else ranked[pos - 1]["rank"]
        )
    leaders = [r["vendor"] for r in ranked if r["rank"] == 1]
    summary = f"{len(ranked)} 家入围，首位：" + "、".join(leaders) if leaders else "全部未入围"
    return dict(
        summary=summary,
        rows=ranked + [r for r in rows if r["issues"]],
        missing=gaps,
        risks=[],
        favorable=False,
    )
