"""变更申请与不可变的执行输入。专业事实缺失时保留空值。"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.knowledge.schemas import Evidence, Link
from app.schemas import Issue, Name, Record, Review, Text

Number = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
Note = Annotated[str, Field(max_length=1000)]
AgentKey = Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,39}$")]


class Supplier(Record):
    """一个备选供应商及产能确认情况。"""

    name: Name
    weeks: int = Field(gt=0, le=520)
    confirmed: bool = False
    notes: Note = ""


class Parameters(Record):
    """A 为现状，B 为提案。金额使用十进制定点数，碳因子须在相同边界下填报。"""

    area: Number | None = Field(default=None, gt=0)
    currency: Literal["CNY", "GBP", "USD", "EUR"] = "CNY"
    price_a: Number | None = None
    price_b: Number | None = None
    rate_confirmed: bool = False
    cost_source: Note = ""
    carbon_a: Number | None = None
    carbon_b: Number | None = None
    life_a: int | None = Field(default=None, gt=0, le=1000)
    life_b: int | None = Field(default=None, gt=0, le=1000)
    carbon_scope: Note = ""
    epd_confirmed: bool = False
    base_weeks: int | None = Field(default=None, gt=0, le=520)
    planning_ref: Note = ""
    planning_note: Note = ""
    planning_confirmed: bool = False
    operations_note: Note = ""
    requires_fm_review: bool = True


class Inputs(Parameters):
    """允许单独导入或随申请一同提交。"""

    suppliers: list[Supplier] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        """同一供方不得重复计数。"""
        if len({v.name.casefold() for v in self.suppliers}) != len(self.suppliers):
            raise ValueError("供应商名称重复")
        return self


class Reference(Link):
    """人工选定的资料片段，可限定提供给某个专业。"""

    agent: AgentKey | None = None


class Change(Record):
    """服务端分配申请编号，提交人仅填写业务字段。"""

    maintenance_id: int | None = Field(default=None, gt=0, le=9007199254740991)
    design_id: int | None = Field(default=None, gt=0, le=9007199254740991)
    title: Text
    zone: Name
    requested_by: Name
    option_a: Text
    option_b: Text
    reason: Note = ""
    high_risk: bool = False
    specialists: list[AgentKey] | None = Field(default=None, min_length=1, max_length=30)
    parallel: bool = True
    analysis_ids: list[Annotated[int, Field(gt=0, le=9007199254740991)]] = Field(
        default_factory=list, max_length=3
    )
    report_refs: list[Annotated[int, Field(gt=0, le=9007199254740991)]] = Field(
        default_factory=list, max_length=5
    )
    issue_refs: list[Annotated[int, Field(gt=0, le=9007199254740991)]] = Field(
        default_factory=list, max_length=40
    )
    inputs: Inputs = Field(default_factory=Inputs)
    documents: list[Reference] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def different(self) -> Self:
        """防止相同方案或重复引用造成误导。"""
        if self.option_a == self.option_b:
            raise ValueError("请分别填写原方案和变更方案")
        if len({(r.agent, r.chunk_id, r.excerpt_start) for r in self.documents}) != len(
            self.documents
        ):
            raise ValueError("请勿重复选择同一片段")
        return self


class Launch(Record):
    """可选专业子集，默认并行执行全部已注册专业。"""

    agents: list[AgentKey] | None = Field(default=None, min_length=1, max_length=30)
    parallel: bool | None = None
    use_model: bool = False
    revision: int | None = Field(default=None, ge=1)


class Source(Evidence):
    """执行时核验过的资料，保留原文及专业范围。"""

    agent: str | None = None


class AnalysisReference(Record):
    """变更启动时冻结的结论及原始记录定位，不接受前端自行填写。"""

    id: int
    name: str
    version: str
    summary: str
    missing: list[str]
    risks: list[str]
    favorable: bool


class Context(Record):
    """单次分析的只读数据边界，不向智能体传入数据库连接或密钥。"""

    change_id: int
    revision: int
    as_of: date
    change: Change
    agents: list[str]
    parallel: bool
    use_model: bool
    issues: list[Issue]
    documents: list[Source]
    analyses: dict[str, AnalysisReference] = Field(default_factory=dict)
    maintenance: list[str] = Field(default_factory=list)
    site_evidence: list[str] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)


class Finding(Record):
    """计算结果独立于表述，审核只使用结构化字段。"""

    agent: str
    reviewer_role: str
    finding: str
    sources: list[str]
    assumptions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    confidence: Literal["Low", "Medium", "High"]
    position: Literal["support", "concern", "neutral"]
    recommended_action: str
    metrics: dict[str, str | int | None] = Field(default_factory=dict)
    requires_human_approval: Literal[True] = True


class Assessment(Record):
    """完整保留分歧和补证项，常规路径也需要人签署。"""

    route: Literal["human_review", "prepare_summary"]
    conflicts: list[str]
    missing_evidence: list[str]
    reasons: list[str]
    summary: str
    narrative: str = ""
    wording: str = "本地规则"


class Decision(Review):
    """沿用周报的退回原因校验。"""

    reviewer_role: Name = "设计负责人"


Status = Literal[
    "draft", "running", "pending", "ready", "reviewing", "approved", "rejected", "failed"
]


class RunHeader(Record):
    """批次列表不必载入全部证据。"""

    id: str
    change_id: int
    status: Status
    created_at: str


class Detail(Record):
    """可编辑申请与只读历史分离。"""

    id: int
    revision: int
    updated_at: str
    status: Status
    current: str | None
    change: Change
    runs: list[RunHeader]


class Entry(Record):
    """持久化进度，序号可用于断线续传。"""

    id: int
    action: str
    actor: str
    message: str
    occurred_at: str


class Run(RunHeader):
    """冻结的输入、分析结果、决定和执行轨迹。"""

    context: Context
    findings: dict[str, Finding]
    assessment: Assessment | None
    decision: Decision | None
    audit: list[Entry]
    error: str | None


class ChangeError(Exception):
    """可安全传给界面的业务异常。"""

    def __init__(self, message: str, status: int = 422) -> None:
        """保存客户端可处理的 HTTP 状态。"""
        super().__init__(message)
        self.status = status
