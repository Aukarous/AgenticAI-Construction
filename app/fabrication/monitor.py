"""逐层记录、经验筛查及工艺建议。所有限值都带批次依据，不连接设备。"""

from typing import Literal

from pydantic import Field, model_validator
from typing_extensions import Self

from app.changes.schemas import ChangeError
from app.operations.monitor import digest
from app.operations.schemas import Key, Number, Percent, Temp, Timestamp
from app.progress.store import DB, Data, get, records, save
from app.schemas import Name, Record, Text


class Batch(Record):
    """批次采用统一的分钟、毫米、摄氏度、巴和百分数。"""

    code: Name
    component: Name
    activity: Name
    zone: Name
    mix: Name
    device: Name
    source: Text
    revision: Name = "1"
    open_minutes: Number = Field(gt=0)
    target_mm: Number = Field(gt=0)
    tolerance_mm: Number
    min_temp: Temp
    max_slope: Number
    ratio: Number = Field(gt=0, le=1)
    datum: Temp
    required: Number = Field(gt=0)
    speed: Number
    accelerator: Percent
    pause: Number
    speed_min: Number
    speed_max: Number
    speed_step: Percent
    dose_min: Percent
    dose_max: Percent
    dose_step: Percent = 25
    pause_min: Number = 0
    pause_max: Number = 10
    pause_step: Percent = 100
    window: int = Field(default=6, ge=2, le=100)
    max_gap: Number = Field(default=90, gt=0)
    plan_id: Key | None = None
    mapping_id: Key | None = None

    @model_validator(mode="after")
    def ranges(self) -> Self:
        """校验参数上下界和登记基准。"""
        for p, base in [
            ("speed", self.speed),
            ("dose", self.accelerator),
            ("pause", self.pause),
        ]:
            if not getattr(self, p + "_min") <= base <= getattr(self, p + "_max"):
                raise ValueError("登记值不在项目核定范围内：" + p)
        return self


class Layer(Timestamp):
    """按层标明原始出处，温度缺失不按常温填补。"""

    layer: int = Field(ge=1, le=1000000)
    pump: Number | None = None
    ambient: Temp | None = None
    temperature: Temp | None = None
    height: Number | None = None
    interval: Number | None = None
    source: Name
    unit: Literal["bar"] = "bar"
    length_unit: Literal["mm"] = "mm"
    time_unit: Literal["min"] = "min"
    valid: bool = True


class Log(Record):
    """一份完整快照，可含修正记录。"""

    batch_id: Key
    rows: list[Layer] = Field(min_length=1, max_length=10000)


class Run(Record):
    """指定待查日志和起算层。"""

    log_id: Key
    layer: int = Field(default=1, ge=1, le=1000000)
    until: int | None = Field(default=None, gt=0)


class Proposal(Record):
    """每项仅允许选择一个工艺变量。"""

    run_id: Key
    parameter: Literal["speed", "accelerator", "pause"]
    value: Number
    reason: Text


def new_batch(db: DB, config: Batch) -> int:
    """同名、同版规则只能有一份。计划关联要能找到具体作业。"""
    if config.plan_id:
        baseline = get(db, config.plan_id, "snapshot")["data"]
        if not any(
            x["activity_id"] == config.activity and x["zone_id"] == config.zone
            for x in baseline["plans"]
        ):
            raise ChangeError("作业和区段与计划版本不匹配")
    if config.mapping_id:
        mapping = get(db, config.mapping_id, "mapping")["data"]
        if not any(
            x["guid"] == config.component
            and x["activity_id"] == config.activity
            and x["zone_id"] == config.zone
            for x in mapping["links"]
        ):
            raise ChangeError("构件和活动映射不一致")
    data = config.model_dump(mode="json")
    for record in records(db, "fab_batch"):
        if record["title"] == config.code and record["data"]["revision"] == config.revision:
            if data != record["data"]:
                raise ChangeError("同版参数不同，请登记新版", 409)
            return record["id"]
    return save(db, "fab_batch", config.code, data)


def ingest(db: DB, request: Log) -> int:
    """按层号排序后核验时序；每次导入冻结独立数据，不拼接不明缺口。"""
    batch = get(db, request.batch_id, "fab_batch")
    rows = sorted(request.rows, key=lambda r: r.layer)
    if any(a.layer == b.layer or a.time >= b.time for a, b in zip(rows, rows[1:])):
        raise ChangeError("层号重复或时间未按层递增")
    data = dict(batch_id=batch["id"], rows=[r.model_dump(mode="json") for r in rows])
    return save(db, "fab_log", batch["title"], data, batch["id"], "fab-import:" + digest(data))


def inspect(db: DB, q: Run) -> Data:
    """压力按层回归，成熟度采用相邻温度梯形积分，断档不外推。"""
    log = get(db, q.log_id, "fab_log")
    version = get(db, log["parent"], "fab_batch")
    result = assess(q, version["data"], log["data"]["rows"], version["id"])
    b = Batch.model_validate(version["data"])
    return dict(
        id=save(db, "fab_run", b.code, result, q.log_id, "fab-run:" + digest(result)), **result
    )


def assess(q: Run, config: Data, rows: list[Data], batch_id: int) -> Data:
    """完整日志和当时参数作为唯一输入，不查询当前批次或创建业务事件。"""
    b = Batch.model_validate(config)
    series = [Layer(**x) for x in rows if not q.until or x["layer"] <= q.until]
    if q.until and (not series or series[-1].layer != q.until):
        raise ChangeError("截止层无原始记录")
    if not series or q.layer not in {x.layer for x in series}:
        raise ChangeError("起算层不存在于所选时段")
    latest = series[-1]
    tail = series[-b.window :]
    metrics: Data = {}
    missing = []
    flags = []

    def check(
        key: str, label: str, value: float | None, limit: float, unit: str, low: bool = False
    ) -> None:
        """先用未舍入数值判定越界，再生成可显示读数。"""
        if value is None:
            missing.append(label + " 缺证")
        elif value < limit if low else value > limit:
            flags.append(label)
        metrics[key] = dict(
            label=label,
            value=value,
            limit=limit,
            unit=unit,
            direction="下限" if low else "上限",
            layer=latest.layer,
            source=latest.source,
        )

    pressure = None
    if (
        len(tail) == b.window
        and all(v.valid and v.pump is not None for v in tail)
        and tail[-1].layer - tail[0].layer == len(tail) - 1
    ):
        mid = sum(v.layer for v in tail) / len(tail)
        pressure = sum((v.layer - mid) * (v.pump or 0) for v in tail) / sum(
            (v.layer - mid) ** 2 for v in tail
        )
    check(
        "interval",
        "层间间隔比",
        latest.interval / b.open_minutes
        if latest.valid and latest.interval is not None
        else None,
        b.ratio,
        "倍",
    )
    check(
        "height",
        "层高绝对偏差",
        abs(latest.height - b.target_mm)
        if latest.valid and latest.height is not None
        else None,
        b.tolerance_mm,
        "mm",
    )
    check(
        "ambient", "环境低温", latest.ambient if latest.valid else None, b.min_temp, "°C", True
    )
    check("pump", "泵压上升趋势", pressure, b.max_slope, "bar/层")
    points = [x for x in series if x.layer >= q.layer]
    total = 0.0
    trace = []
    complete = len(points) >= 2
    for a, z in zip(points, points[1:]):
        minutes = (z.time - a.time).total_seconds() / 60
        valid = (
            all(v.valid and v.temperature is not None for v in [a, z])
            and z.layer == a.layer + 1
            and minutes <= b.max_gap
        )
        increment = None
        if valid and a.temperature is not None and z.temperature is not None:
            increment = (
                (max(a.temperature - b.datum, 0) + max(z.temperature - b.datum, 0))
                * minutes
                / 120
            )
            total += increment
        else:
            complete = False
        trace.append(
            dict(start=a.time, end=z.time, layer=z.layer, minutes=minutes, increment=increment)
        )
    if q.layer != series[0].layer:
        missing.append("分段积分未覆盖首层，仅作局部查看")
    if not complete:
        missing.append("温度时段缺失、层号不连续或超采样间隔")
    if any(
        z.layer != a.layer + 1 or (z.time - a.time).total_seconds() > b.max_gap * 60
        for a, z in zip(tail, tail[1:])
    ):
        missing.append("近期观测断档")
    immature = complete and total < b.required
    conflict = immature and "层间间隔比" in flags
    status = "待补证" if missing else "异常" if flags or immature else "未触发"
    result = dict(
        batch=b.model_dump(mode="json"),
        batch_id=batch_id,
        log_id=q.log_id,
        layer=q.layer,
        until=latest.layer,
        rule="分层监测 1.0",
        status=status,
        flags=flags,
        metrics=metrics,
        missing=missing,
        conflict=conflict,
        maturity=round(total, 6) if complete else None,
        insufficient=immature,
        trace=trace,
        window=tail,
        advice="层间时效与成熟度存在冲突，建议先核对专项依据"
        if conflict
        else "复核风险与缺项"
        if status != "未触发"
        else "保留观测",
        action="未下发",
    )
    # 风险依赖窗口与温度起算点分开保留，明细不能截断积分的原始出处。
    result["units"] = dict(maturity="°C·h", pressure="bar", length="mm", time="min")
    result["window"] = [v.model_dump(mode="json") for v in tail]
    result["trace"] = [
        {**v, "start": v["start"].isoformat(), "end": v["end"].isoformat()} for v in trace
    ]
    return result


def check(db: DB, p: Proposal) -> Data:
    """以批次基准校验绝对范围和单次幅度，基准为零时不做除法。"""
    run = get(db, p.run_id, "fab_run")["data"]
    params = run["batch"]
    kind = "dose" if p.parameter == "accelerator" else p.parameter
    low, high, step = (params[kind + "_" + x] for x in ("min", "max", "step"))
    initial = params[p.parameter]
    notes = []
    if not low <= p.value <= high:
        notes.append("超出绝对边界")
    if p.value == initial:
        notes.append("未提出实际变化")
    if not initial and p.value:
        notes.append("零基准缺少可比步长")
    if abs(p.value - initial) > initial * step / 100 + 1e-10:
        notes.append("超过单次调整幅度")
    if run["until"] != get(db, run["log_id"], "fab_log")["data"]["rows"][-1]["layer"]:
        notes.append("复盘历史层，不能沿用为当前建议")
    if records(db, "fab_issue", p.run_id):
        notes.append("已转现场整改，请依据新复核记录分析")
    if run["missing"] or run["conflict"]:
        notes.append("证据不足或方向相互矛盾")
    if run["status"] == "未触发":
        notes.append("暂无触发依据")
    if run["insufficient"] and p.parameter == "speed" and p.value > initial:
        notes.append("成熟度不足，请复核增载影响")
    if records(db, "fab_log", run["batch_id"])[-1]["id"] != run["log_id"] or any(
        v["id"] > run["batch_id"] and v["title"] == params["code"]
        for v in records(db, "fab_batch")
    ):
        notes.append("参数或日志已更新，请重新分析")
    result = dict(
        **p.model_dump(),
        current=initial,
        min=low,
        max=high,
        step=step,
        blocked=bool(notes),
        reasons=notes,
        action="未下发",
        status="已拦截" if notes else "待本机记录取舍",
        sources=[params["source"], *(v["source"] for v in run["window"])],
    )
    return dict(
        id=save(
            db, "fab_proposal", params["code"], result, p.run_id, "proposal:" + digest(result)
        ),
        **result,
    )
