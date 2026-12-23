"""规划报批资料核对。"""

from app.agents.base import Specialist
from app.changes.schemas import Context, Finding


class PlanningAgent(Specialist):
    """核实变更是否已由规划专业审阅。"""

    key = "planning_risk"
    name = "规划风险"
    role = "规划顾问"
    capability = "核对规划申报依据、变更影响说明及顾问复核状态。"
    tool = "规划申报记录核对"

    def analyze(self, context: Context) -> Finding:
        """最终合规判断留给规划顾问。"""
        c = context.change
        p = c.inputs
        missing = [
            label
            for label, value in (
                ("缺少规划申报文件编号", p.planning_ref),
                ("缺少规划影响说明", p.planning_note),
                ("规划顾问尚未确认", p.planning_confirmed),
            )
            if not value
        ]
        return self.finding(
            f"{c.option_a} 改为 {c.option_b}。{p.planning_note or '规划影响待确认。'}",
            "请规划顾问确认是否需修改申报材料。" if missing else "归档规划复核意见。",
            sources=[p.planning_ref] if p.planning_ref else [],
            missing=missing,
            risks=["变更可能影响原申报内容"] if not p.planning_confirmed else [],
        )
