"""造价、隐含碳及采购的版本输入。所有金额和因子按十进制传输。"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.schemas import Name, Record, Text

Value = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=6)]
Positive = Annotated[Value, Field(gt=0)]
Currency = Literal["CNY", "GBP", "USD", "EUR"]
Unit = Literal["m²", "kg", "m³", "m", "件", "t"]
Key = Annotated[int, Field(gt=0, le=9007199254740991)]
Rating = Annotated[int, Field(ge=1, le=5)]
Note = Annotated[str, Field(max_length=500)]


class Document(Record):
    """每次另存生成新编号，允许同名修订。"""

    name: Name
    change_id: Key | None = None
    currency: Currency = "CNY"


class Specification(Record):
    """匹配键包含计量口径，避免净量与含损耗量混算。"""

    spec: Name
    unit: Unit
    basis: Name


class Line(Specification):
    """稳定编号跨版本匹配，数量来源定位到原资料行。"""

    code: Name
    component: Name
    quantity: Value
    source: Note = ""
    factor_id: Note = ""
    mass_per_m2: Positive | None = None
    conversion_ref: Note = ""


class Rate(Specification):
    """单价留空允许先登记待询价项目。"""

    price: Value | None = None
    quoted: date | None = None
    source: Note = ""


class Factor(Record):
    """因子按分母单位登记，数值单位为 kgCO₂e / 分母。"""

    factor_id: Name
    component: Name
    unit: Unit
    value: Value | None = None
    scope: Name = "A1-A3"
    indicator: Name = "GWP-total"
    source: Note = ""
    verified: bool = False


class Allowance(Record):
    """单独列示暂列金额及出处。"""

    name: Name
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    source: Text


def unique(keys: list[object], label: str) -> None:
    """将重复定位到模板行号，便于一次修订。"""
    seen: dict[object, int] = {}
    for i, key in enumerate(keys, 2):
        if key in seen:
            raise ValueError(f"{label}第 {i} 行与第 {seen[key]} 行重复")
        seen[key] = i


class Estimate(Document):
    """一个方案一个清单版本，独立保存本次使用的价格与因子。"""

    area: Positive | None = None
    exclusions: Note = ""
    lines: list[Line] = Field(min_length=1, max_length=1000)
    required: list[Name] = Field(default_factory=list, max_length=1000)
    rates: list[Rate] = Field(default_factory=list, max_length=1000)
    factors: list[Factor] = Field(default_factory=list, max_length=1000)
    allowances: list[Allowance] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def check_keys(self) -> Self:
        """拒绝对同一清单行产生多个匹配结果的数据。"""
        unique([v.code for v in self.lines], "清单编号")
        unique([(v.spec, v.unit, v.basis) for v in self.rates], "单价")
        unique([v.factor_id for v in self.factors], "因子编号")
        unique(self.required, "必需构件")
        unique([v.name for v in self.allowances], "暂列金额")
        return self


class Compare(Record):
    """对比时按编号读取基准快照。"""

    baseline_id: Key | None = None


class Criteria(Record):
    """百分制权重、满分及零分锚点。"""

    cost: Value = Decimal(40)
    time: Value = Decimal(25)
    carbon: Value = Decimal(20)
    reliability: Value = Decimal(10)
    supply: Value = Decimal(5)
    best_cost: Value = Decimal(0)
    best_weeks: int = Field(default=0, ge=0, le=519)
    best_carbon: Value = Decimal(0)
    worst_carbon: Positive = Decimal(100)


class Package(Document):
    """上限取预算和交期；独立采购可直接登记数量。"""

    estimate_id: Key | None = None
    line_code: Note = ""
    quantity: Positive
    unit: Unit
    budget: Positive
    weeks: int = Field(gt=0, le=520)
    scope: Text
    criteria: Criteria = Field(default_factory=Criteria)

    @model_validator(mode="after")
    def boundaries(self) -> Self:
        """校验评分斜率和关联关系。"""
        c = self.criteria
        if bool(self.estimate_id) != bool(self.line_code):
            raise ValueError("关联清单时请同时指定清单行")
        if c.cost + c.time + c.carbon + c.reliability + c.supply != 100:
            raise ValueError("五项权重合计必须为 100%")
        if (
            c.best_cost >= self.budget
            or c.best_weeks >= self.weeks
            or c.best_carbon >= c.worst_carbon
        ):
            raise ValueError("满分值必须小于对应零分值（预算、交期上限、碳排上限）")
        return self


class Bid(Record):
    """供应商报价的包版本及核对依据随原始报价保留。"""

    vendor: Name
    package_id: Key
    price: Value
    extras: Value = Decimal(0)
    weeks: int = Field(gt=0, le=520)
    carbon: Value | None = None
    carbon_ref: Note = ""
    accepted: bool = False
    review_ref: Note = ""
    quote_ref: Text
    reliability: Rating
    supply: Rating


class Offers(Record):
    """一次提交为一个完整的报价版本，便于修订或移除供方。"""

    bids: list[Bid] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        """同一批报价每家只取一份。"""
        unique([b.vendor.casefold() for b in self.bids], "供应商")
        return self


class Evaluation(Record):
    """明确指定报价版本，防止另一个标签页提交后静默改变输入。"""

    bids_id: Key
