"""设施维修的证据链。维修和复测均追加，不覆盖诊断时的历史状态。"""

import json
from datetime import datetime, timezone
from pathlib import Path

from app.changes.schemas import Change, ChangeError, Inputs
from app.knowledge.repository import now
from app.operations.monitor import asset_record, diagnose, manual
from app.operations.schemas import Query, Repair
from app.progress.store import DB, Data, get, records, save, user


def detail(db: DB, key: int) -> Data:
    """按写锁内最后一次事件计算状态。"""
    row = get(db, key, "fm_ticket")
    events = [x for x in records(db, "fm_event", key)]
    events.extend(records(db, "fm_closed", key))
    report = get(db, row["parent"], "fm_diagnosis")
    return dict(
        id=key,
        author=row["author"],
        created=row["created"],
        **row["data"],
        diagnosis=report["data"],
        related=records(db, "fm_follow", key),
        changes=records(db, "fm_change", key),
        events=events,
        status=events[-1]["data"]["status"] if events else "待维修",
    )


def open_ticket(db: DB, path: Path, key: int) -> Data:
    """同一报告只创建一次，同一资产已存在任务时返回原任务并追加证据。"""
    report = get(db, key, "fm_diagnosis")["data"]
    if report["status"] != "异常":
        raise ChangeError("仅有连续异常依据时可生成维修草稿", 409)
    code = report["code"]
    for row in records(db, "fm_ticket"):
        if row["parent"] == key:
            return detail(db, row["id"])
    if asset_record(db, code)["id"] != report["asset_id"]:
        raise ChangeError("设备配置已更新，请重新诊断", 409)
    last = db.execute("SELECT max(at) FROM equipment_history WHERE code=?", (code,)).fetchone()[
        0
    ]
    if manual(db, path, report["asset"], report["business_date"]) != report["citations"]:
        raise ChangeError("手册发生变化，请重新诊断", 409)
    if datetime.fromisoformat(report["end"]) > datetime.now(timezone.utc):
        raise ChangeError("未来模拟读数只用于复盘", 409)
    actual = [
        dict(time=t, batch=i, **json.loads(raw))
        for t, i, raw in db.execute(
            "SELECT at,origin,payload FROM equipment_history WHERE code=? AND at>? AND at<=? ORDER BY at",
            (code, report["start"], report["end"]),
        )
    ]
    if actual != report["rows"] or last != report["end"]:
        raise ChangeError("仅最新采样窗口可新建工单", 409)
    for item in records(db, "fm_ticket"):
        if item["data"]["code"] == code and not records(db, "fm_closed", item["id"]):
            save(db, "fm_follow", code, dict(diagnosis=key), item["id"], f"fm-follow:{key}")
            return detail(db, item["id"])
    return detail(
        db,
        save(
            db,
            "fm_ticket",
            code,
            dict(
                code=code,
                region=report["asset"]["region"],
                instruction=report["hypothesis"],
                dispatch="内部记录，未派发",
            ),
            key,
            "fm-ticket:" + str(key),
        ),
    )


def advance(db: DB, path: Path, key: int, op: str, repair: Repair | None = None) -> Data:
    """维修后须有完整采样，复测结果或依据发生变化时重新核查。"""
    row = detail(db, key)
    state = row["status"]
    last = row["events"][-1]["data"] if row["events"] else {}
    if op == "close" and state == "已关闭":
        return row
    if state == "已关闭":
        raise ChangeError("已关闭记录不可变更", 409)
    event: Data = {}
    kind = "fm_event"
    if op == "repairs" and repair:
        if state not in {"待维修", "复测未通过", "复测通过"}:
            raise ChangeError("请先登记复测结果", 409)
        stamp = repair.time.isoformat()
        if stamp <= last.get("end", row["diagnosis"]["end"]) or repair.time > datetime.now(
            timezone.utc
        ):
            raise ChangeError("维修须晚于前次证据且不能在未来", 409)
        event = dict(status="待复测", time=stamp, note=repair.note)
    elif op == "recheck" and state in {"待复测", "复测通过", "复测未通过"}:
        since = next(x["data"]["time"] for x in reversed(row["events"]) if "time" in x["data"])
        report = diagnose(db, path, Query(asset=row["code"]), since)
        if report["id"] == last.get("report"):
            return row
        event = dict(
            status="复测通过" if report["status"] == "正常" else "复测未通过",
            report=report["id"],
            end=report["end"],
            signals=report["signals"],
            metrics=report["metrics"],
        )
    elif op == "close" and state == "复测通过":
        newest = db.execute(
            "SELECT max(at) FROM equipment_history WHERE code=?", (row["code"],)
        ).fetchone()[0]
        source = get(db, last["report"], "fm_diagnosis")["data"]
        current = [
            dict(time=t, batch=i, **json.loads(raw))
            for t, i, raw in db.execute(
                "SELECT at,origin,payload FROM equipment_history WHERE code=? AND at>? AND at<=? ORDER BY at",
                (row["code"], source["start"], source["end"]),
            )
        ]
        if newest != last["end"] or current != source["rows"]:
            raise ChangeError("出现新读数，请复测后再关闭", 409)
        kind = "fm_closed"
        event = dict(status="已关闭", report=last["report"], end=last["end"])
    else:
        raise ChangeError("请按维修、复测通过、关闭顺序办理", 409)
    save(db, kind, row["code"], event, key)
    return detail(db, key)


def reference(db: DB, path: Path, key: int | None, zone: str) -> list[str]:
    """仅向运维专业提供冻结摘要，保留原始诊断和关联的修订号。"""
    if not key:
        return []
    item = detail(db, key)
    if item["region"] != zone:
        raise ChangeError("维修区域与变更不一致")
    report = item["diagnosis"]
    current = asset_record(db, item["code"])
    sources = report["citations"]
    notes = [
        f"维修 #{key} · {item['code']} · {item['status']} · 事件 {len(item['events'])} · {report['hypothesis']}",
        "、".join(report["signals"]),
        "保修：" + report["warranty"] + " · " + (report["asset"]["terms"] or "条件待查"),
    ]
    notes.extend(report["missing"])
    for event in item["events"]:
        info = event["data"]
        if info.get("note"):
            notes.append("维修 #" + str(event["id"]) + " · " + info["note"])
        if info.get("report"):
            notes.append(f"复测 #{info['report']} · {info['status']}")
    if (
        current["id"] != report["asset_id"]
        or manual(db, path, report["asset"], report.get("business_date", report["end"][:10]))
        != sources
    ):
        notes.append("依据已修订，请重新核对")
    for follow in item["related"]:
        notes.append("追加诊断 #" + str(follow["data"]["diagnosis"]))
    for ref in sources:
        notes.append(
            f"{ref['code']} · {ref['revision']} · 页 {ref['page']} · 片段 #{ref['chunk_id']}"
        )
    return notes


def proposal(db: DB, key: int) -> int:
    """一次创建并绑定变更，历史草稿可直接重开。"""
    item = detail(db, key)
    old = db.execute(
        "SELECT id FROM change_requests WHERE json_extract(payload,'$.maintenance_id')=?",
        (key,),
    ).fetchone()
    if old:
        return old[0]
    if item["status"] == "已关闭":
        raise ChangeError("该维修单已关闭", 409)
    change = Change(
        maintenance_id=key,
        title="设备检修及更换条件 · " + item["code"],
        zone=item["region"],
        requested_by=user(),
        option_a="保留现状",
        option_b="核对检修及设备替换空间",
        reason=item["instruction"],
        inputs=Inputs(operations_note=f"检修单 #{key} · " + item["instruction"]),
    )
    row = db.execute(
        "INSERT INTO change_requests(revision,payload,updated_at) VALUES(1,?,?)",
        (change.model_dump_json(), now()),
    )
    assert row.lastrowid
    save(db, "fm_change", item["code"], dict(change_id=row.lastrowid), key)
    return row.lastrowid
