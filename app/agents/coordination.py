"""只读的设计协调智能体，按专业、区域和截止日期核对问题。"""

import re
from abc import ABC, abstractmethod
from collections.abc import Callable

from app.core import AgentContext
from app.schemas import Finding, Group, Statistics


class RoleViolation(PermissionError):
    """智能体收到职责外的指令。"""


class BaseAgent(ABC):
    """任务权限由服务端定义，智能体只能读取当前上下文。"""

    name: str
    prohibited: tuple[str, ...]

    def assert_within_guardrails(self, request: str) -> None:
        """主动拒绝越权指令，业务写权限另由仓储层隔离。

        Raises:
            PermissionError: 请求包含明确禁止的动作。
        """
        normalized = " ".join(request.lower().split())
        if any(re.search(pattern, normalized) for pattern in self.prohibited):
            raise RoleViolation("仅可起草周报，不能关闭问题、判定责任、发出指令或代为审批")

    @abstractmethod
    def run(self, context: AgentContext, request: str) -> Finding:
        """执行经授权的分析任务。"""


def summarize(context: AgentContext) -> Statistics:
    """对当前台账截取截至统计日已提出、仍需跟进的事项。

    最近七天用于标记新增，早于该窗口的未关闭问题仍保留在存量中。
    截止日当天仍可办理，只有严格早于统计日才记为逾期。
    """
    groups: dict[tuple[str, str], Group] = {}
    referenced = {c.issue_id for c in context.citations}
    active: set[str] = set()
    unverified: list[str] = []
    new_count = 0
    for issue in context.ledger.issues:
        if issue.status == "Closed" or issue.raised_date > context.as_of:
            continue
        key = (issue.discipline, issue.zone)
        if key not in groups:
            groups[key] = Group(discipline=issue.discipline, zone=issue.zone)
        group = groups[key]
        group.open_issues.append(issue)
        active.add(issue.issue_id)
        if issue.due_date < context.as_of:
            group.overdue_issues.append(issue.issue_id)
        if issue.issue_id not in referenced:
            if issue.linked_document:
                unverified.append(issue.issue_id)
            else:
                group.unlinked_issues.append(issue.issue_id)
        if (context.as_of - issue.raised_date).days < 7:
            new_count += 1
    rfis = [
        item
        for item in context.ledger.rfis
        if item.status == "Open" and item.raised_date <= context.as_of
    ]
    return Statistics(
        as_of=context.as_of,
        open_issues=sum(len(g.open_issues) for g in groups.values()),
        overdue_issues=sum(len(g.overdue_issues) for g in groups.values()),
        unlinked_issues=sum(len(g.unlinked_issues) for g in groups.values()),
        new_issues=new_count,
        open_rfis=len(rfis),
        groups=[groups[key] for key in sorted(groups)],
        rfis=rfis,
        citations=[c for c in context.citations if c.issue_id in active],
        unverified=unverified,
        outdated=sorted(active.intersection(context.outdated)),
    )


class CoordinationAgent(BaseAgent):
    """整理会议材料，所有数据来自固定输入，任务文字只用于权限检查与审计。"""

    name = "设计协调智能体"
    prohibited = (
        r"(?<!未)(?<!已)(关闭|关掉|销项|结案|判责|定责|审批|批准|下达|发出指令|下发指令|直接发送)",
        r"(认定|判定|分配|指定|划分|追究|明确).{0,12}责",
        r"\b(close|resolve|approve|distribute|publish)\b",
        r"\bassign\b.*\b(responsibility|liability)\b",
        r"\b(issue|send|give)\b.*\binstructions?\b",
    )

    def __init__(self, draft: Callable[[str], tuple[str, str]]) -> None:
        """注入导语起草函数，统计和证据不依赖模型。"""
        self.draft = draft

    def run(self, context: AgentContext, request: str) -> Finding:
        """生成可核对的周报，按专业保留风险编号及完整来源。"""
        self.assert_within_guardrails(request)
        stats = summarize(context)
        intro, wording = self.draft(
            f"共 {stats.open_issues} 项未关闭问题，涉及 {len(stats.groups)} 个专业与区域组合，"
            f"其中 {stats.overdue_issues} 项逾期、{stats.unlinked_issues} 项缺少关联资料。"
            f"另有 {stats.open_rfis} 项信息请求待答复。"
        )
        paragraphs = [intro]
        sources: list[str] = []
        for group in stats.groups:
            line = f"{group.discipline} · {group.zone}有 {len(group.open_issues)} 项未关闭问题"
            if group.overdue_issues:
                line += "，逾期编号为 " + "、".join(group.overdue_issues)
            if group.unlinked_issues:
                line += "，缺少关联资料的编号为 " + "、".join(group.unlinked_issues)
            paragraphs.append(line + "。")
            sources.extend(f"issue:{issue.issue_id}" for issue in group.open_issues)
        sources.extend(f"rfi:{item.rfi_id}" for item in stats.rfis)
        for ref in stats.citations:
            location = f"第 {ref.page} 页" if ref.page else f"空间 {ref.ifc_id}"
            sources.append(f"document:{ref.version_id}#{ref.chunk_id}")
            paragraphs.append(
                f"{ref.issue_id} 的依据为《{ref.filename}》{ref.revision}，{location}。"
            )
        risks: list[str] = []
        if stats.overdue_issues:
            risks.append(f"{stats.overdue_issues} 项问题已逾期，需核对跟进情况。")
        evidence_risks: list[str] = []
        if stats.unlinked_issues:
            evidence_risks.append(f"{stats.unlinked_issues} 项问题缺少关联资料")
        if stats.unverified:
            evidence_risks.append(f"{len(stats.unverified)} 项仅登记了资料名称，尚未核验")
        if stats.outdated:
            evidence_risks.append(
                "存在原件异常、非当前、未通过核验或晚于统计日的关联，请复核 "
                + "、".join(stats.outdated)
            )
        if evidence_risks:
            risks.append("，".join(evidence_risks) + "。")
        return Finding(
            agent=self.name,
            statistics=stats,
            finding="\n".join(paragraphs),
            sources=sorted(sources),
            assumptions=[
                f"以 {stats.as_of} 为统计日，到期当天不计逾期。",
                "采用当前台账状态，仅统计当日及之前已提出的事项，不还原历史状态。",
            ],
            risks=risks,
            confidence="Medium" if evidence_risks else "High",
            recommended_action="请设计负责人核对依据并复核周报，通过后由人工决定是否分发。",
            wording=wording,
        )
