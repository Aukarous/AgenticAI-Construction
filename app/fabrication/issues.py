"""制造复核记录及按施工活动归档的现场问题。"""

from datetime import datetime, timezone
from typing import Literal

from pydantic import AwareDatetime

from app.changes.schemas import ChangeError
from app.operations.schemas import Key, Link
from app.progress.store import DB, Data, get, records, save
from app.schemas import Record, Text


class Follow(Record):
    """纠正动作与复核依据。"""

    action: Literal["repair", "recheck", "close"]
    note: Text
    run_id: Key | None = None
    repaired_at: AwareDatetime | None = None


def decision(db: DB, key: int, item: Link) -> int:
    """保存个人取舍。拦截结果只允许弃用，采纳只用于草稿。"""
    row = get(db, key, "fab_proposal")
    data = row["data"]
    if item.decision not in ("采纳为草稿", "放弃", "退回补证"):
        raise ChangeError("取舍值无效")
    old = records(db, "fab_note", key)
    if old:
        if old[0]["data"] == item.model_dump():
            return old[0]["id"]
        raise ChangeError("该建议已登记取舍", 409)
    if item.decision == "采纳为草稿":
        from app.fabrication.monitor import Proposal, check

        if any(
            records(db, "fab_note", x["id"])
            and records(db, "fab_note", x["id"])[0]["data"]["decision"] == "采纳为草稿"
            for x in records(db, "fab_proposal", row["parent"])
        ):
            raise ChangeError("同一分析只能保留一项调整草稿", 409)
        if (
            data["blocked"]
            or check(db, Proposal.model_validate({k: data[k] for k in Proposal.model_fields}))[
                "blocked"
            ]
        ):
            raise ChangeError("参数已失效或校验未通过", 409)
    return save(db, "fab_note", row["title"], item.model_dump(), key)


def create(db: DB, key: int) -> int:
    """同一分析只转一条现场问题，保留构件和进度位置。"""
    run = get(db, key, "fab_run")["data"]
    if run["status"] == "未触发":
        raise ChangeError("无风险和缺项的记录无需转入整改", 409)
    b = run["batch"]
    data = dict(
        run_id=key,
        component=b["component"],
        activity_id=b["activity"],
        zone_id=b["zone"],
        status="待整改",
        record=b["code"],
        until=run["until"],
        flags=run["flags"],
        missing=run["missing"],
        advice=run["advice"],
    )
    return save(db, "fab_issue", b["code"], data, key, "fab-issue:" + str(key))


def issue(db: DB, key: int, day: str = "9999-12-31") -> Data:
    """按登记日回看，旧报告不随最新处理状态变化。"""
    original = get(db, key, "fab_issue")
    events = [x for x in records(db, "fab_follow", key) if x["created"][:10] <= day]
    return dict(
        id=key,
        created=original["created"],
        **{**original["data"], "status": events[-1]["data"]["status"] if events else "待整改"},
        events=events,
    )


def current(db: DB, data: Data) -> bool:
    """关闭和复核共用最新批次、最新日志判断。"""
    return records(db, "fab_log", data["batch_id"])[-1]["id"] == data["log_id"] and not any(
        r["title"] == data["batch"]["code"] and r["id"] > data["batch_id"]
        for r in records(db, "fab_batch")
    )


def follow(db: DB, key: int, request: Follow) -> Data:
    """复核使用新的同构件日志，换版时保留两组限值供回看。"""
    item = issue(db, key)
    last = item["events"][-1]["data"] if item["events"] else {}
    state = item["status"]
    run = get(db, item["run_id"], "fab_run")
    b = run["data"]["batch"]
    if request.action != "repair" and request.repaired_at:
        raise ChangeError("只有登记整改可填写完成时间")
    if request.action != "recheck" and request.run_id:
        raise ChangeError("只有复核事件能引用复算版本")
    if request.action == "repair" and state in {"待整改", "复核未过", "复核通过"}:
        stamp = request.repaired_at or datetime.now(timezone.utc)
        if stamp > datetime.now(timezone.utc):
            raise ChangeError("整改时间不能在未来", 409)
        request = request.model_copy(update={"repaired_at": stamp.astimezone(timezone.utc)})
        status = "待复核"
    elif request.action == "recheck" and request.run_id and state in {"待复核", "复核通过"}:
        if state == "复核通过" and current(db, get(db, last["run_id"], "fab_run")["data"]):
            raise ChangeError("依据未发生变化", 409)
        updated = get(db, request.run_id, "fab_run")
        repair = next(ev for ev in reversed(item["events"]) if ev["data"]["action"] == "repair")
        stamp = datetime.fromisoformat(repair["data"].get("repaired_at") or repair["created"])
        fresh = get(db, updated["parent"], "fab_log")
        v = updated["data"]
        scope = ("code", "component", "activity", "zone", "mix", "device")
        if (
            any(v["batch"][k] != b[k] for k in scope)
            or fresh["id"] <= repair["id"]
            or not current(db, v)
            or datetime.fromisoformat(v["window"][0]["time"]) <= stamp
            or datetime.fromisoformat(v["window"][-1]["time"]) > datetime.now(timezone.utc)
            or any(ev["data"].get("run_id") == request.run_id for ev in item["events"])
        ):
            raise ChangeError("请使用同一对象、整改后实测、当前版的新日志复核", 409)
        reference = next(
            (
                get(db, r["data"]["run_id"], "fab_run")["data"]
                for r in reversed(item["events"])
                if r["data"].get("run_id")
            ),
            run["data"],
        )

        if (
            datetime.fromisoformat(v["window"][-1]["time"])
            <= datetime.fromisoformat(reference["window"][-1]["time"])
            or v["until"] != fresh["data"]["rows"][-1]["layer"]
        ):
            raise ChangeError("须使用更晚的末层实测依据", 409)
        status = "复核通过" if v["status"] == "未触发" else "复核未过"
    elif request.action == "close" and state == "复核通过":
        check = get(db, last["run_id"], "fab_run")["data"]
        if not current(db, check):
            raise ChangeError("日志发生变化，请补录复核", 409)
        status = "已关闭"
    else:
        raise ChangeError("请按整改、复核通过、关闭顺序登记", 409)
    save(db, "fab_follow", item["record"], dict(**request.model_dump(), status=status), key)
    return issue(db, key)


def outstanding(db: DB, day: str) -> list[Data]:
    """按现场报告截止日冻结未结异常。"""
    return [
        item
        for r in records(db, "fab_issue")
        if r["created"][:10] <= day and (item := issue(db, r["id"], day))["status"] != "已关闭"
    ]
