"""台账、统计、周报快照和人工复核的共享数据契约。"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from typing_extensions import Self

from app.knowledge.schemas import Citation

Name = Annotated[str, StringConstraints(min_length=1, max_length=80)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=1000)]
Decision = Literal["approved", "rejected"]


class Record(BaseModel):
    """统一去除首尾空格，拒绝客户端额外传入权限或状态字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Entry(Record):
    """一条由专业团队登记的工程记录。"""

    discipline: Name
    zone: Name
    raised_date: date
    due_date: date

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        """阻止截止日期早于提出日期的记录进入台账。"""
        if self.due_date < self.raised_date:
            raise ValueError("截止日期不能早于提出日期")
        return self


class Issue(Entry):
    """设计协调问题，已解决但未关闭的记录仍需跟进。"""

    issue_id: Name
    description: Text
    status: Literal["Open", "In Progress", "In Review", "Pending", "Resolved", "Closed"]
    linked_document: str | None = Field(default=None, max_length=240)


class Rfi(Entry):
    """工程信息请求，仅待答复记录进入周报。"""

    rfi_id: Name
    question: Text
    status: Literal["Open", "Answered", "Closed", "Pending", "In Review"]


class Ledger(Record):
    """在同一个读事务中取得的问题和信息请求。"""

    issues: list[Issue] = Field(default_factory=list)
    rfis: list[Rfi] = Field(default_factory=list)


class ImportBatch(Ledger):
    """限制单次批量写入的记录数。"""

    @model_validator(mode="after")
    def validate_size(self) -> Self:
        """拒绝空批次或超出工作台处理规模的导入。"""
        if not 1 <= len(self.issues) + len(self.rfis) <= 1000:
            raise ValueError("请一次导入 1 至 1000 条记录")
        return self


class Group(Record):
    """同专业、同区域的未关闭问题及风险编号。"""

    discipline: str
    zone: str
    open_issues: list[Issue] = Field(default_factory=list)
    overdue_issues: list[str] = Field(default_factory=list)
    unlinked_issues: list[str] = Field(default_factory=list)


class Statistics(Record):
    """截至指定日期的存量及最近七天新增的未关闭问题。"""

    as_of: date
    open_issues: int
    overdue_issues: int
    unlinked_issues: int
    new_issues: int
    open_rfis: int
    groups: list[Group]
    rfis: list[Rfi]
    # 旧报告只包含台账文字，对新增字段使用空默认值以兼容原始快照。
    citations: list[Citation] = Field(default_factory=list)
    unverified: list[str] = Field(default_factory=list)
    outdated: list[str] = Field(default_factory=list)


class ReportRequest(Record):
    """仅接受统计日与任务描述，统计结果由服务端读取。"""

    as_of: date = Field(default_factory=date.today)
    request: Text = "起草设计协调周报"
    report_refs: list[Annotated[int, Field(gt=0, le=9007199254740991)]] = Field(
        default_factory=list, max_length=5
    )
    issue_refs: list[Annotated[int, Field(gt=0, le=9007199254740991)]] = Field(
        default_factory=list, max_length=40
    )


class Finding(Record):
    """固定证据快照，确保后续导入不会影响历史复核。"""

    agent: str
    statistics: Statistics
    finding: str
    sources: list[str]
    assumptions: list[str]
    risks: list[str]
    confidence: Literal["High", "Medium"]
    recommended_action: str
    requires_human_approval: Literal[True] = True
    wording: str


class Review(Record):
    """复核只针对报告本身，退回时需给出修改意见。"""

    reviewer: Name
    decision: Decision
    comment: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def require_reason(self) -> Self:
        """让重新起草的人了解退回原因。"""
        if self.decision == "rejected" and not self.comment:
            raise ValueError("退回时请填写复核意见")
        return self


class AuditEvent(Record):
    """保留任务、执行工具、来源、结果与操作时间。"""

    action: Literal["generated", "approved", "rejected"]
    actor: str
    occurred_at: datetime
    task: str
    tools_used: list[str]
    sources: list[str]
    output_summary: str


class ReportHeader(Record):
    """历史列表仅传输报告索引，按需加载完整证据。"""

    id: int
    as_of: date
    created_at: datetime
    status: Literal["pending", "approved", "rejected"]


class Report(ReportHeader):
    """将不可变的报告正文与复核状态、审计事件组合返回。"""

    result: Finding
    review: Review | None
    audit: list[AuditEvent]
