"""协调台账与变更范围的交叉核对。"""

from app.agents.base import Specialist
from app.changes.schemas import Context, Finding


class BimAgent(Specialist):
    """按区域核对台账，保留每个未关闭问题和可定位空间。"""

    key = "bim"
    name = "BIM 协调审查"
    role = "BIM 负责人"
    capability = "查询变更区域未关闭问题，核对关联的 IFC 空间。暂不进行几何碰撞检测。"
    tool = "区域问题与空间关联"

    def analyze(self, context: Context) -> Finding:
        """没有区域记录时明确覆盖范围未知。"""
        active = [i for i in context.issues if i.status != "Closed"]
        spaces = [
            d.ifc_id for d in context.documents if d.ifc_id and d.agent in (self.key, None)
        ]
        risks = [f"{i.issue_id} · {i.description}" for i in active]
        risks.extend(context.checks)
        missing = [] if context.issues else ["该区域无可核对的协调台账记录"]
        text = (
            f"{context.change.zone} 有 {len(active)} 项未关闭问题，选定 {len(spaces)} 个空间。"
        )
        if context.checks:
            text += f" 另有 {len(context.checks)} 组关联资料检查结果。"
        if missing and not context.checks:
            text = "尚无法确认该区域的协调问题。"
        return self.finding(
            text,
            "核对区域台账和接口，再由专业负责人确认。"
            if missing or risks
            else "保留区域台账核对记录。",
            sources=[f"问题 {i.issue_id}" for i in context.issues] + context.checks,
            risks=risks,
            missing=missing,
            assumptions=["按区域名称精确匹配，采用执行时状态。未检查模型几何。"],
            metrics={"open": len(active) if context.issues else None, "spaces": len(spaces)},
        )
