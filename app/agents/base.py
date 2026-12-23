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
        result = self.analyze(context)
        result.sources.insert(0, f"变更申请 #{context.change_id} · 第 {context.revision} 版")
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
