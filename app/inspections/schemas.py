"""现场数据契约。核算阈值由项目输入，服务端固定规则与配准声明。"""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.estimates.schemas import Key, Note
from app.schemas import Name, Record, Text

Millimetres = Annotated[float, Field(gt=0, le=10000, allow_inf_nan=False)]
Ratio = Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]


class Link(Record):
    """一个构件可跨多个活动、区域和采购包。"""

    guid: Name
    activity_id: Name
    zone_id: Name
    work_package: Name
    package_id: Key | None = None
    change_id: Key | None = None


class Mapping(Record):
    """明确楼板范围，避免模型换版后继续使用旧编号。"""

    version_id: Key
    links: list[Link] = Field(min_length=1, max_length=2000)


class Upload(Record):
    """分块上传只接受总长度，服务端生成随机编号。"""

    total: int = Field(gt=0, le=2**31)


class Capture(Record):
    """扫描证据与配准依据，单位和坐标系必须能与模型直接对应。"""

    token: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: Name
    collected: date
    method: Name
    tier: Literal[1, 2, 3]
    system: Name
    unit: Literal["m", "mm"]
    aligned: bool
    rms: float = Field(ge=0, le=10000, allow_inf_nan=False)
    source: Text


class Limits(Record):
    """带项目出处的证据边界与计算参数。"""

    limit: Millimetres
    radius: Millimetres
    max_rms: Millimetres
    density: float = Field(gt=0, le=1000000, allow_inf_nan=False)
    coverage: Ratio
    grid: float = Field(ge=0.01, le=20, allow_inf_nan=False)
    basis: Literal["grid", "density", "both"]
    reference: Text
    system: Name
    unit: Literal["m", "mm"]

    @model_validator(mode="after")
    def effective(self) -> Self:
        """归属距离不能在偏差判定之前裁去全部超限点。"""
        if self.radius <= self.limit or self.max_rms > self.limit:
            raise ValueError("须满足配准限值 ≤ 容差 < 归属半径")
        return self


class Launch(Record):
    """按已登记活动范围计算，复测须明确指定原任务。"""

    mapping_id: Key
    capture_id: Key
    rules: Limits
    parent: Key | None = None
    engine: Literal["auto", "numpy", "open3d"] = "auto"


class Decision(Record):
    """本人作出现场结论，身份由会话带入。"""

    action: Literal["confirm", "dismiss", "rescan"]
    note: Text
    owner: Note = ""


class Repair(Record):
    """登记现场完成情况，等待独立的复测数据。"""

    action: Text
    date_done: date
    owner: Name
    reference: Text


class Retest(Record):
    """复测与关闭分开留痕，均在当前会话执行。"""

    run_id: Key
    note: Text
