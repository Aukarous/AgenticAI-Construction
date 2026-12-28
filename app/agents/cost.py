"""造价差额分析。"""

from app.agents.base import Specialist
from app.changes.schemas import Context, Finding
from app.tools.comparison import cost


class CostAgent(Specialist):
    """区分报价和预算暂估，报告变化方向与金额。"""

    key = "cost"
    name = "造价分析"
    role = "商务负责人"
    capability = "按清单核算造价、拆分量价差异并追踪未定价项，也可按面积与单价快速比较。"
    tool = "同面积造价比较"

    def analyze(self, context: Context) -> Finding:
        """只对完整数值报价进行计算。"""
        p = context.change.inputs
        missing = [
            label
            for label, value in (
                ("工程量", p.area),
                ("原单价", p.price_a),
                ("拟用单价", p.price_b),
                ("成本依据", p.cost_source),
            )
            if value in (None, "")
        ]
        if not p.rate_confirmed:
            missing.append("供应商报价尚未确认")
        if p.area is None or p.price_a is None or p.price_b is None:
            return self.finding(
                "造价数据不全，无法计算差额。", "补齐工程量和单价。", missing=missing
            )
        values = cost(p.area, p.price_a, p.price_b)
        direction = (
            "增加" if p.price_b > p.price_a else "减少" if p.price_b < p.price_a else "持平"
        )
        ratio = (
            f"变化率 {values['percent']}%"
            if values["percent"] is not None
            else "原价为零，无可比变化率"
        )
        text = f"{'暂估' if not p.rate_confirmed else ''}造价{direction}，从 {values['original']} 到 {values['proposed']} {p.currency}，差额 {values['delta']} {p.currency}，{ratio}。"
        return self.finding(
            text,
            "核实报价和预算影响后提交商务复核。"
            if missing or p.price_b > p.price_a
            else "请商务负责人核定可比范围。",
            sources=[p.cost_source] if p.cost_source else [],
            missing=missing,
            metrics=values,
            assumptions=[f"两方案均按 {p.area} m²，采用相同计价口径。"],
            risks=["提案成本高于基准"] if p.price_b > p.price_a else [],
            favorable=p.price_b < p.price_a,
        )
