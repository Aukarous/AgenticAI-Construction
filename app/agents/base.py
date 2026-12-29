"""专业智能体的公共契约和证据绑定。"""

from abc import ABC, abstractmethod
from typing import ClassVar

from app.changes.schemas import Context, Finding


class Specialist(ABC):
    """只读取批次快照。原件、台账和决策写入均由服务负责。"""

    key: ClassVar[str]
    name: ClassVar[str]
    role: ClassVar[str]
    capability: ClassVar[str]
    tool: ClassVar[str]

    @abstractmethod
    def analyze(self, context: Context) -> Finding:
        """根据专业数据给出可复核结果。"""

    def run(self, context: Context) -> Finding:
        """补充申报版本与人工选择的资料，不将任意搜索命中视为已核实参数。"""
        # 已绑定的明细即使缺项也有优先权，防止手填参数掩盖缺价或缺证。
        entry = context.analyses.get(self.key)
        if entry:
            result = self.finding(
                entry.summary,
                "补齐缺项后按新版本复算。"
                if entry.missing
                else "在测算明细中核对原始依据与计算口径。",
                sources=[f"测算 #{entry.id} · {entry.name} · 规则 {entry.version}"],
                missing=entry.missing,
                risks=entry.risks,
                favorable=entry.favorable,
                metrics={"测算编号": entry.id},
            )
        else:
            result = self.analyze(context)
        result.sources.insert(0, f"变更申请 #{context.change_id} · 第 {context.revision} 版")
        if self.key in ("bim", "procurement", "cost") and context.site_evidence:
            result.sources.extend(context.site_evidence)
            result.risks.append("已引用现场记录，请核对实测与进度对本次方案的影响。")
            result.position = "concern"
            if result.confidence == "High":
                result.confidence = "Medium"
        for doc in context.documents:
            if doc.agent in (None, self.key):
                where = f"第 {doc.page} 页" if doc.page else f"空间 {doc.ifc_id}"
                result.sources.append(f"{doc.code} · {doc.revision} · {where}")
        return result

    def finding(
        self,
        text: str,
        action: str,
        *,
        sources: list[str] | None = None,
        risks: list[str] | None = None,
        missing: list[str] | None = None,
        assumptions: list[str] | None = None,
        metrics: dict[str, str | int | None] | None = None,
        favorable: bool = False,
    ) -> Finding:
        """缺证优先降为低置信度，条件性风险保留中置信度，独立记录支持和保留意见。"""
        return Finding(
            agent=self.name,
            reviewer_role=self.role,
            finding=text,
            sources=sources or [],
            risks=risks or [],
            missing=missing or [],
            assumptions=assumptions or [],
            metrics=metrics or {},
            confidence="Low" if missing else "Medium" if risks else "High",
            position="concern" if risks or missing else "support" if favorable else "neutral",
            recommended_action=action,
        )
