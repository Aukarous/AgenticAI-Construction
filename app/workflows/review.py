"""专业分歧与复核分流。模型描述和自然语言关键词不参与判断。"""

from decimal import Decimal

from app.changes.schemas import Assessment, Finding


def compare(findings: list[Finding], high_risk: bool) -> Assessment:
    """同时报告相反意见、造价与碳排权衡、缺证和低置信度。"""
    conflicts = []
    missing = []
    reasons = []
    positive = [f.agent for f in findings if f.position == "support"]
    concerns = [f.agent for f in findings if f.position == "concern"]
    if positive and concerns:
        conflicts.append(f"{'、'.join(positive)} 有利，{'、'.join(concerns)} 有保留意见")
    # 碳排依据尚待核实时仍要披露暂估数字之间的权衡。
    delta = next((f.metrics["delta"] for f in findings if "delta" in f.metrics), None)
    carbon = next((f.metrics["per_m2"] for f in findings if "per_m2" in f.metrics), None)
    if delta is not None and carbon is not None and Decimal(delta) * Decimal(carbon) < 0:
        conflicts.append(
            "造价上升、单位碳排下降" if Decimal(delta) > 0 else "造价下降、单位碳排上升"
        )
    if high_risk:
        reasons.append("申请标记为高风险")
    for item in findings:
        missing.extend(f"{item.agent} · {m}" for m in item.missing)
        if not item.sources:
            missing.append(f"{item.agent} · 未列明依据")
        if item.confidence == "Low":
            reasons.append(f"{item.agent}置信度低")
    if conflicts:
        reasons.append("存在跨专业权衡")
    if missing:
        reasons.append("证据不完整")
    if concerns:
        reasons.append("存在专业保留意见")
    return Assessment(
        route="human_review" if reasons else "prepare_summary",
        conflicts=conflicts,
        missing_evidence=missing,
        reasons=reasons,
        summary="\n".join(f"{f.agent} · {f.finding} {f.recommended_action}" for f in findings),
    )
