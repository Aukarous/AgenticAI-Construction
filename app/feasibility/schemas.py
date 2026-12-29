"""规划与场地输入。长度使用米，面积使用平方米，日期均以项目统计日为准。"""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.estimates.schemas import Key
from app.schemas import Name, Record, Text

Measure = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]
Positive = Annotated[Measure, Field(gt=0)]
Note = Annotated[str, Field(max_length=500)]
Metric = Literal["floors", "height", "setback", "public", "far", "coverage", "daylight", "area"]
Status = Literal["满足", "冲突", "待论证", "缺证", "不适用"]


class Brief(Record):
    """项目任务书。同一名称的新记录代表同一项目修订。"""

    name: Name
    zone: Name
    area: Positive = Field(gt=0.0001)
    as_of: date
    basis: Literal["建筑面积", "总内部面积", "净使用面积"]
    targets: dict[Name, Positive] = Field(min_length=1, max_length=20)
    storey: Positive
    podium_height: Positive
    freshness_months: int = Field(default=12, ge=1, le=120)
    priorities: list[Name] = Field(default_factory=list, max_length=10)
    count_podium: bool = True
    daylight_factor: Positive | None = None
    daylight_basis: Note = ""

    @model_validator(mode="after")
    def basis_required(self) -> Self:
        """经验系数必须可追溯。"""
        if self.daylight_factor is not None and not self.daylight_basis:
            raise ValueError("请提供采光筛查系数依据")
        return self


class Rule(Record):
    """每个阈值独立核验，触发条件和例外保留原文。"""

    metric: Metric
    op: Literal["min", "max"]
    limit: Measure
    mode: Literal["硬约束", "需论证", "指导意见"]
    source: Text
    subject: Name = "全地块"
    above: Measure | None = None
    exception: Note = ""
    version: Key | None = None
    chunk: Key | None = None
    excerpt: Note = ""
    unit: Name = ""

    @model_validator(mode="after")
    def units(self) -> Self:
        """按指标强制统一计量单位。"""
        expected = {
            "floors": "层",
            "height": "m",
            "setback": "m",
            "public": "m²",
            "area": "m²",
            "far": "倍",
            "coverage": "%",
            "daylight": "m",
        }[self.metric]
        if self.unit and self.unit != expected:
            raise ValueError("指标单位应为" + expected)
        self.unit = expected
        if self.above is not None and not self.above.is_integer():
            raise ValueError("触发层数须为整数")
        if self.metric == "floors" and not self.limit.is_integer():
            raise ValueError("层数须为整数")
        if not self.version and self.excerpt:
            raise ValueError("请从资料候选绑定原句，手录条款在依据栏登记")
        if bool(self.version) != bool(self.chunk) or self.version and not self.excerpt:
            raise ValueError("请绑定原文和资料片段")
        return self


class Rules(Record):
    """一组可独立修订的项目约束。"""

    name: Name
    rules: list[Rule] = Field(min_length=1, max_length=100)


class Survey(Record):
    """专项调查及专业意见。"""

    topic: Name
    region: Name
    status: Status
    source: Text
    advice: Text
    discipline: Name


class Market(Record):
    """同类案例，租售单价和距离按独立口径登记。"""

    name: Name
    date: date
    distance_km: Measure
    use: Name
    basis: Name
    currency: Name
    price: Positive
    source: Text
    risk: Note = ""


class Site(Record):
    """统一采用项目局部或投影平面米制坐标。"""

    name: Name
    crs: Name
    source: Text
    geojson: dict[str, object] = Field(default_factory=dict)
    surveys: list[Survey] = Field(default_factory=list, max_length=200)
    market: list[Market] = Field(default_factory=list, max_length=200)


class Run(Record):
    """固定本次使用的三个版本。"""

    brief_id: Key
    rules_id: Key
    site_id: Key


class Extract(Record):
    """可限制至一页，模型只用于筛选原句。"""

    version: Key
    page: int | None = Field(default=None, gt=0)
    model: bool = False
