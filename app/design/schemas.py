"""体量输入与比选契约。塔楼层数使用含裙房的总层数。"""

from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.estimates.schemas import Key
from app.feasibility.schemas import Measure, Note, Positive
from app.schemas import Name, Record, Text

Level = Annotated[int, Field(ge=0, le=500)]
Axis = Annotated[float, Field(ge=-1e8, le=1e8, allow_inf_nan=False)]


class Option(Record):
    """标准层矩形居中叠放，偏移量相对地块包围框左下角。"""

    name: Name
    floors: Level = Field(gt=0)
    width: Positive
    depth: Positive
    podium: Level = 0
    base_width: Positive | None = None
    base_depth: Positive | None = None
    core: Measure | None = None
    base_core: Measure | None = None
    x: Axis = 0
    y: Axis = 0
    public: Measure | None = None
    setback: Measure | None = None
    internal_ratio: float | None = Field(default=None, gt=0, le=1)
    uses: dict[Name, Measure] = Field(default_factory=dict, max_length=20)
    cores: Level = Field(default=1, gt=0)
    transfer: bool = False
    split: bool = False
    irregular: bool = False
    aligned: bool | None = None
    daylight: Measure | None = None
    daylight_source: Note = ""
    estimate_id: Key | None = None
    cost_id: Key | None = None
    carbon_id: Key | None = None

    @model_validator(mode="after")
    def dimensions(self) -> Self:
        """禁止裙房重复算层或用无出处的专项结果。"""
        if (
            self.podium > self.floors
            or self.podium
            and not (self.base_width and self.base_depth)
        ):
            raise ValueError("请检查裙房层数及尺寸")
        if not self.podium and (self.base_width or self.base_depth or self.base_core):
            raise ValueError("无裙房时请清空裙房尺寸和核心筒")
        if self.floors == self.podium and (
            self.width != self.base_width or self.depth != self.base_depth
        ):
            raise ValueError("纯裙房方案的平面尺寸须一致")
        if self.daylight is not None and not self.daylight_source:
            raise ValueError("请注明采光报告")
        return self


class Batch(Record):
    """手工或导入方案可叠加多轴离散步长组合。"""

    run_id: Key
    options: list[Option] = Field(min_length=1, max_length=500)
    grid: dict[
        Literal["floors", "width", "depth", "podium", "x", "y", "public"], list[Measure]
    ] = Field(default_factory=dict, max_length=7)


class Comparison(Record):
    """原则上同一可行性快照内才能比较。"""

    batch_id: Key
    weights: dict[
        Literal["area", "cost", "carbon", "daylight", "public", "height"], Measure
    ] = Field(default_factory=lambda: {"area": 1}, min_length=1)
    names: list[Name] = Field(default_factory=list, max_length=500)


class Selection(Record):
    """保留多个方向和记录取舍。"""

    comparison_id: Key
    names: list[Name] = Field(min_length=1, max_length=50)
    reason: Text


class Pair(Record):
    """由入选列表中的两个版本创建变更。"""

    before: Name
    after: Name


class Benchmark(Record):
    """只评估预先标注的方向，允许市调人员登记从提取到修订的实测工时。"""

    expected: dict[Name, Literal["入围", "冲突", "待论证", "待补证"]] = Field(
        min_length=1, max_length=500
    )
    edited: int = Field(default=0, ge=0, le=10000)
    minutes: Measure | None = None
