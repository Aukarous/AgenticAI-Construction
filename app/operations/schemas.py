"""资产、楼控采样、维修与复查的本地输入契约。"""

from datetime import date, datetime, timezone
from typing import Annotated

from pydantic import AwareDatetime, Field, field_validator, model_validator
from typing_extensions import Self

from app.schemas import Name, Record, Text

Key = Annotated[int, Field(gt=0, le=9007199254740991)]
Number = Annotated[float, Field(ge=0, le=1e8, allow_inf_nan=False)]
Percent = Annotated[Number, Field(le=100)]
Temp = Annotated[float, Field(ge=-100, le=300, allow_inf_nan=False)]


class Asset(Record):
    """项目内标准编号、资产编码和楼控点名共用别名空间。"""

    code: Name
    registry: Name
    point: Name
    model: Name
    region: Name
    source: Text
    warranty_end: date | None = None
    warranty_start: date | None = None
    terms: Text | None = None
    ifc_id: Name | None = None
    fan_limit: Percent = 85
    flow_min: Number = 8
    pressure_max: Number = 280
    period: int = Field(default=30, ge=1, le=120)
    window: int = Field(default=360, ge=10, le=1440)
    basis: Text = "示例筛查值，需按设备调试记录核定"
    manual_id: Key | None = None
    version: str = Field(default="1", min_length=1, max_length=30)

    @model_validator(mode="after")
    def meaningful(self) -> Self:
        """工况统计至少需要两个时间点。"""
        if self.window < 2 * self.period or self.window % self.period:
            raise ValueError("窗口须为采样周期的整数倍，至少两条")
        if (
            self.warranty_start
            and self.warranty_end
            and self.warranty_start > self.warranty_end
        ):
            raise ValueError("保修起止日期颠倒")
        return self


class Timestamp(Record):
    """带时区的时间戳在入库前统一转换。"""

    time: AwareDatetime

    @field_validator("time", mode="before")
    @classmethod
    def check_raw(cls, v: object) -> object:
        """只接受包含时区的日期时间，拒绝裸数值自动转为纪元秒。"""
        if (
            not isinstance(v, (str, datetime))
            or isinstance(v, str)
            and (":" not in v or len(v) < 16)
        ):
            raise ValueError("请提供完整日期和带时区的时间")
        return v

    @field_validator("time")
    @classmethod
    def standard(cls, value: datetime) -> datetime:
        """避免同一时刻用不同偏移重复入库。"""
        return value.astimezone(timezone.utc)


class Reading(Timestamp):
    """导入值均为工程单位，空值在输出中单列。"""

    asset: Name
    fan: Percent | None = None
    flow: Number | None = None
    pressure: Number | None = None
    fan_unit: str = Field(default="%", pattern="^%$")
    flow_unit: str = Field(default="m³/s", pattern="^(m³/s|m3/s|m³/h|m3/h)$")
    pressure_unit: str = Field(default="Pa", pattern="^(Pa|kPa)$")
    valid: bool = True
    source: Name = "本地记录"


class Assets(Record):
    """清单整批导入。"""

    rows: list[Asset] = Field(min_length=1, max_length=1000)


class Readings(Record):
    """读数导入版本。"""

    rows: list[Reading] = Field(min_length=1, max_length=10000)


class Query(Record):
    """可指定复盘截止时刻，默认使用最后一条。"""

    asset: Name
    end: AwareDatetime | None = None


class Repair(Timestamp):
    """登记实际维修时间和方法。"""

    note: Text


class Link(Record):
    """评价和取舍只能附于对应记录。"""

    decision: Name
    note: Text
