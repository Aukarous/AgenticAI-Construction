"""计划、日志及未承诺的资源比选输入。"""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.estimates.schemas import Key, Value
from app.schemas import Name, Record


class Activity(Record):
    """同一活动可跨区域、统计期重复出现。"""

    activity_id: Name
    zone_id: Name
    data_date: date


class Plan(Activity):
    """计划快照保留施工包及成本口径。"""

    planned_pct: Value | None = None
    work_package: Name
    cost_code: str = Field(default="", max_length=120)
    revision: Name


class Observation(Activity):
    """现场自报即使无依据也能登记，但只能列入补证。"""

    observed_pct: Value | None = None
    evidence_ref: str = Field(default="", max_length=240)
    verified: bool = False
    note: str = Field(default="", max_length=500)
    document_id: Key | None = None


class Snapshot(Record):
    """一个批次只含一份计划版本和按日这一次采集的实际清单。"""

    name: Name
    plans: list[Plan] = Field(default_factory=list, max_length=1000)
    actuals: list[Observation] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def unique_keys(self) -> Self:
        """保留缺行，禁止对重复工程量做笛卡尔积。"""
        if not self.plans and not self.actuals:
            raise ValueError("请选择计划或实测记录")
        if len({p.revision for p in self.plans}) > 1:
            raise ValueError("计划版本混用，请分批导入")
        for label, rows in (("计划", self.plans), ("实测", self.actuals)):
            seen = {}
            for index, row in enumerate(rows, 2):
                key = (row.activity_id, row.zone_id, row.data_date)
                if key in seen:
                    raise ValueError(f"{label}第 {index} 行与第 {seen[key]} 行重复")
                seen[key] = index
        return self


class Comparison(Record):
    """两张表可来自不同的导入批次。"""

    plan_id: Key
    actual_id: Key
    cutoff: date


class Report(Record):
    """固定测算和本次可见的事件，独立于后续最新动态。"""

    comparison_id: Key
    as_of: date


class Scenario(Record):
    """计价依据由用户指定，零人转移时转场成本为零。"""

    comparison_id: Key
    activity_id: Name
    zone_id: Name
    crew: Annotated[int, Field(gt=0, le=100000)]
    shifts: Annotated[int, Field(gt=0, le=10000)]
    rate: Value
    move: Annotated[int, Field(ge=0)]
    capacity: Annotated[int, Field(ge=0, le=100000)]
    fee: Value
    destination: Name
    confirmed: bool = False
    currency: Literal["CNY", "GBP", "EUR", "USD"] = "CNY"
    source: Name
    package_id: Key | None = None
