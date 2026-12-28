"""供应商与基准交期对比。"""

from app.agents.base import Specialist
from app.changes.schemas import Context, Finding
from app.tools.comparison import lead_time


class ProcurementAgent(Specialist):
    """逐家披露供货周期、产能与风险。"""

    key = "procurement"
    name = "采购评估"
    role = "采购负责人"
    capability = "核对采购范围、预算、交期和碳排依据，比较供应商报价与五项得分。"
    tool = "供应台账与基准交期比较"

    def analyze(self, context: Context) -> Finding:
        """未确认产能的供方不可当作承诺交期。"""
        p = context.change.inputs
        missing = [] if p.suppliers else ["未登记候选供应商"]
        if not p.base_weeks:
            missing.append("缺少基准交期")
        risks = []
        rows = []
        for supplier in p.suppliers:
            rows.append(
                f"{supplier.name} {lead_time(supplier.weeks, p.base_weeks)}，{'已确认' if supplier.confirmed else '待确认'}"
            )
            if not supplier.confirmed:
                missing.append(f"{supplier.name} 产能未确认")
            if p.base_weeks and supplier.weeks > p.base_weeks:
                risks.append(f"{supplier.name} 交期长于基准")
            if supplier.notes:
                risks.append(f"{supplier.name} · {supplier.notes}")
        return self.finding(
            "，".join(rows) or "暂无可比较的供应商。",
            "核实供应承诺和关键工期，交采购负责人复核。",
            sources=[s.name for s in p.suppliers],
            risks=risks,
            missing=missing,
            metrics={"count": len(rows)},
            favorable=any(s.weeks < (p.base_weeks or 0) for s in p.suppliers),
        )
