"""设施运维变更审查。"""

from app.agents.base import Specialist
from app.changes.schemas import Context, Finding


class OperationsAgent(Specialist):
    """检查运维说明和检修条件确认状态。"""

    key = "operations"
    name = "设施运维"
    role = "运维负责人"
    capability = "核对维护通道、设备能力、更换条件和运维复核意见。"
    tool = "运维影响登记检查"

    def analyze(self, context: Context) -> Finding:
        """保留运维提出的限制和待复核事项。"""
        p = context.change.inputs
        missing = [] if p.operations_note else ["缺少维护和更换条件说明"]
        if p.requires_fm_review:
            missing.append("需要运维负责人确认")
        return self.finding(
            p.operations_note or "运维影响尚未评估。",
            "核对检修通道、设备能力与更换条件。" if missing else "保存运维核对记录。",
            sources=["申报运维说明"] if p.operations_note else [],
            missing=missing,
            risks=["运维条件未确认"] if p.requires_fm_review else [],
        )
