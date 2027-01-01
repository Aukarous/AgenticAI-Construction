"""楼控读数的定窗统计和证据定位。原始单位与归一化值一起保留。"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.changes.schemas import ChangeError
from app.knowledge.citations import evidence, intact
from app.operations.schemas import Asset, Query, Reading
from app.progress.store import DB, Data, get, records, save


def initialize(db: DB) -> None:
    """原始观测单独索引，避免窗口检索反复解包整项目。"""
    db.execute("""CREATE TABLE IF NOT EXISTS equipment_points(
    alias TEXT PRIMARY KEY, code TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS equipment_alias_history(
        alias TEXT PRIMARY KEY,code TEXT NOT NULL)""")
    db.execute(
        """INSERT OR IGNORE INTO equipment_alias_history SELECT alias,code FROM equipment_points"""
    )
    db.execute("""CREATE TABLE IF NOT EXISTS equipment_history(
    code TEXT NOT NULL,at TEXT NOT NULL,origin INTEGER REFERENCES field_records(id),
    payload TEXT NOT NULL,PRIMARY KEY(code,at))""")
    db.execute("""CREATE TABLE IF NOT EXISTS equipment_imports(
        batch INTEGER NOT NULL REFERENCES field_records(id),code TEXT NOT NULL,at TEXT NOT NULL,
        PRIMARY KEY(batch,code,at),FOREIGN KEY(code,at) REFERENCES equipment_history(code,at))""")
    db.execute("""CREATE INDEX IF NOT EXISTS equipment_events ON field_records(parent,id)""")


def digest(item: object) -> str:
    """稳定内容键用于重试；业务字段顺序不影响批次。"""
    return hashlib.sha256(
        json.dumps(item, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def code(db: DB, value: str) -> str:
    """所有别名在导入和查询时共享同一映射。"""
    row = db.execute(
        "SELECT code FROM equipment_points WHERE alias=?", (value.casefold(),)
    ).fetchone()
    if not row:
        raise ChangeError("未映射点位或设备：" + value, 404)
    return row[0]


def register(db: DB, assets: list[Asset]) -> Data:
    """别名不允许跨设备复用，修改参数用同编号新版本。"""
    keys = []
    for entry in assets:
        key = entry.code
        aliases = {v.casefold() for v in [key, entry.registry, entry.point, entry.ifc_id] if v}
        for alias in aliases:
            found = db.execute(
                "SELECT code FROM equipment_alias_history WHERE alias=?", (alias,)
            ).fetchone()
            if found and found[0] != key:
                raise ChangeError("资产别名冲突：" + alias, 409)
            db.execute(
                "INSERT OR IGNORE INTO equipment_alias_history VALUES(?,?)", (alias, key)
            )
            db.execute("INSERT OR IGNORE INTO equipment_points VALUES(?,?)", (alias, key))
        item = entry.model_dump(mode="json")
        old = db.execute(
            "SELECT id,payload FROM field_records WHERE kind='fm_asset' AND title=? ORDER BY id DESC LIMIT 1",
            (key,),
        ).fetchone()
        if (
            not old
            and db.execute(
                "SELECT 1 FROM field_records WHERE kind='fm_asset' AND lower(title)=lower(?)",
                (key,),
            ).fetchone()
        ):
            raise ChangeError("设备编号仅大小写不同", 409)
        if old and json.loads(old[1]) == item:
            keys.append(old[0])
            continue
        if (
            old
            and db.execute(
                "SELECT 1 FROM field_records WHERE kind='fm_asset' AND title=? AND json_extract(payload,'$.version')=?",
                (key, entry.version),
            ).fetchone()
        ):
            raise ChangeError("同版设备信息有差异，请更换版号", 409)
        if old:
            for row in records(db, "fm_ticket"):
                if row["data"]["code"] == key and not records(db, "fm_closed", row["id"]):
                    raise ChangeError("请先完成原版本未结维修任务", 409)
            db.execute("DELETE FROM equipment_points WHERE code=?", (key,))
            db.executemany(
                "INSERT INTO equipment_points VALUES(?,?)", [(a, key) for a in aliases]
            )
        keys.append(save(db, "fm_asset", key, item, old[0] if old else None))
    return dict(id=keys[-1], ids=keys, count=len(keys))


def asset_record(db: DB, key: str) -> Data:
    """冻结规范编号所指的最新配置。"""
    canonical = code(db, key)
    row = db.execute(
        "SELECT id FROM field_records WHERE kind='fm_asset' AND title=? ORDER BY id DESC LIMIT 1",
        (canonical,),
    ).fetchone()
    return get(db, row[0], "fm_asset")


def readings(db: DB, rows: list[Reading]) -> Data:
    """同点同时不同值整批回滚，保留来源和原记录。"""
    points = {}
    for row in rows:
        identity = (code(db, row.asset), row.time.isoformat())
        data = row.model_dump(mode="json", exclude={"asset", "time"})
        data.update(
            flow_m3s=row.flow / 3600
            if row.flow_unit.endswith("/h") and row.flow is not None
            else row.flow,
            pressure_pa=row.pressure * 1000
            if row.pressure_unit == "kPa" and row.pressure is not None
            else row.pressure,
        )
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
        previous = db.execute(
            "SELECT payload FROM equipment_history WHERE code=? AND at=?", identity
        ).fetchone()
        if (previous and previous[0] != raw) or (
            identity in points and points[identity] != raw
        ):
            raise ChangeError("同一设备时刻已有不同读数，请检查时间和单位", 409)
        points[identity] = raw
    order = sorted((k, t, p) for (k, t), p in points.items())
    token = "fm-read:" + digest(order)
    batch = save(
        db,
        "fm_readings",
        "运行读数",
        dict(count=len(order), devices=sorted({k for k, _ in points}), hash=token),
        token=token,
    )
    db.executemany(
        "INSERT OR IGNORE INTO equipment_history VALUES(?,?,?,?)",
        [(k, t, batch, p) for k, t, p in order],
    )
    db.executemany(
        "INSERT OR IGNORE INTO equipment_imports VALUES(?,?,?)",
        [(batch, k, t) for k, t, _ in order],
    )
    return dict(id=batch, count=len(order))


def manual(db: DB, path: Path, a: Data, day: str) -> list[Data]:
    """在指定设备的获批现行手册中选取相关段落，核对文件摘要。"""
    if not a["manual_id"]:
        return []
    pages = db.execute(
        """SELECT * FROM usable_chunks WHERE version_id=? AND status='Approved' AND date<=? ORDER BY id""",
        (a["manual_id"], day),
    ).fetchall()
    if not pages or not intact(path, pages[0]["sha256"]):
        return []
    terms = ["过滤", "滤网", "风量", "压差", "filter", "airflow", "pressure", "检修"]
    scored = []
    for page in pages:
        text = json.loads(page["payload"])["text"].lower()
        score = sum(word in text for word in terms)
        if score:
            scored.append((score, page))
    return [
        evidence(p, terms).model_dump(mode="json")
        for _, p in sorted(scored, key=lambda it: -it[0])[:3]
    ]


def diagnose(db: DB, path: Path, q: Query, after: str = "") -> Data:
    """在半开窗口中验证时间覆盖、量纲和证据，异常只形成检查假设。"""
    version = asset_record(db, q.asset)
    a = version["data"]
    key = a["code"]
    latest = db.execute(
        "SELECT max(at) FROM equipment_history WHERE code=?", (key,)
    ).fetchone()[0]
    if not latest:
        raise ChangeError("该设备暂无运行记录")
    end = q.end.astimezone(timezone.utc) if q.end else datetime.fromisoformat(latest)
    start = end - timedelta(minutes=a["window"])
    # 窗口左开，维修完成时刻的第一条读数可计入，但不能用维修前的数据拼接。
    if after and start + timedelta(minutes=a["period"]) < datetime.fromisoformat(after):
        raise ChangeError("维修后采样量不足", 409)
    items = [
        dict(time=t, batch=i, **json.loads(raw))
        for t, i, raw in db.execute(
            "SELECT at,origin,payload FROM equipment_history WHERE code=? AND at>? AND at<=? ORDER BY at",
            (key, start.isoformat(), end.isoformat()),
        )
    ]
    metrics, signals, gaps, report = assess(a, items, start)
    required = a["window"] // a["period"]
    if after and end > datetime.now(timezone.utc):
        raise ChangeError("未来读数不能用于复测", 409)
    # 不允许把局部缺测的时长误标为连续异常。
    if gaps:
        for item in metrics.values():
            item["longest_minutes"] = None
    if after and gaps:
        raise ChangeError("维修后未形成连续有效窗口，请补充新记录", 409)
    # 明确项目保修口径，避免带时区查询与自动复测跨日时出现不同结论。
    day = end.astimezone().date()
    refs = manual(db, path, a, day.isoformat())
    missing = list(gaps)
    if not refs:
        missing.append("缺当前适用且已批准的手册段落")
    if not a["terms"] or not a["warranty_end"]:
        missing.append("保修资料不完整")
    warranty = (
        "待核"
        if not a["warranty_end"]
        else "已过保"
        if a["warranty_end"] < day.isoformat()
        else "未起保"
        if a["warranty_start"] and a["warranty_start"] > day.isoformat()
        else "在保"
    )
    opened = [
        t["id"]
        for t in records(db, "fm_ticket")
        if t["data"]["code"] == key and not records(db, "fm_closed", t["id"])
    ]
    hypothesis = (
        "疑似滤网堵塞或气流受阻，核对滤网及风路"
        if len(signals) == 3 and not gaps
        else "补齐数据并核对传感器和运行模式"
        if gaps or signals
        else "本窗口未触发阈值"
    )
    previous = [
        dict(
            id=t["id"],
            status="已关闭" if records(db, "fm_closed", t["id"]) else "在办",
            created=t["created"],
            repairs=[
                v["data"]
                for v in records(db, "fm_event", t["id"])
                if v["data"].get("time") and v["data"]["time"] <= end.isoformat()
            ],
        )
        for t in records(db, "fm_ticket")
        if t["data"]["code"] == key
        and get(db, t["parent"], "fm_diagnosis")["data"]["end"] <= end.isoformat()
    ]
    result = dict(
        history=previous,
        business_date=day.isoformat(),
        code=key,
        asset_id=version["id"],
        asset=a,
        start=start.isoformat(),
        end=end.isoformat(),
        rule="运行窗口 1.0",
        expected=required,
        count=len(items),
        metrics=metrics,
        signals=signals,
        status=report,
        missing=missing,
        citations=refs,
        warranty=warranty,
        open_tickets=opened,
        hypothesis=hypothesis,
        rows=items,
    )
    return dict(
        id=save(
            db, "fm_diagnosis", key, result, version["id"], "fm-diagnosis:" + digest(result)
        ),
        **result,
    )


def assess(
    a: Data, items: list[Data], start: datetime
) -> tuple[Data, list[str], list[str], str]:
    """实时诊断和隔离评测共用窗口判定，仅读取冻结的设备参数和实测值。"""
    required = a["window"] // a["period"]
    gaps = []
    period = timedelta(minutes=a["period"])
    if len(items) != required or any(
        datetime.fromisoformat(v["time"]) != start + (i + 1) * period
        for i, v in enumerate(items)
    ):
        gaps.append("采样不连续或窗口未覆盖")
    metrics = {}
    signals = []
    for field, label, limit, unit, high in [
        ("fan", "风机转速", a["fan_limit"], "%", True),
        ("flow_m3s", "送风量", a["flow_min"], "m³/s", False),
        ("pressure_pa", "过滤器压差", a["pressure_max"], "Pa", True),
    ]:
        values = [v[field] for v in items if v["valid"] and v[field] is not None]
        if len(values) != required:
            gaps.append(label + " 缺测或无效")
        mean = sum(values) / len(values) if values else None
        exceeded = mean is not None and (mean > limit if high else mean < limit)
        longest = streak = 0
        for v in items:
            hit = (
                v["valid"]
                and v[field] is not None
                and (v[field] > limit if high else v[field] < limit)
            )
            streak = streak + 1 if hit else 0
            longest = max(streak, longest)
        metrics[field] = dict(
            label=label,
            mean=round(mean, 5) if mean is not None else None,
            unit=unit,
            limit=limit,
            count=len(values),
            longest_minutes=None if gaps else longest * a["period"],
            direction="上限" if high else "下限",
        )
        if exceeded:
            signals.append(label + ("偏高" if high else "偏低"))
    report = "缺证" if gaps else "异常" if signals else "正常"
    if gaps:
        for measure in metrics.values():
            measure["longest_minutes"] = None
    return metrics, signals, gaps, report
