"""现场问题的事件流与复测条件。历史状态按业务发生日和登记流水同时截取。"""

import json
from datetime import date

from app.changes.schemas import ChangeError
from app.inspections.jobs import original
from app.inspections.schemas import Decision, Repair, Retest
from app.progress.store import DB, Data, get, save
from app.repository import Repository


def verify(db: DB, repo: Repository, job: Data) -> None:
    """推进结论前重验模型和本机原始扫描。"""
    from app.inspections.jobs import depot
    from app.inspections.worker import digest

    path = original(db, repo, job["mapping"])
    code = job["capture"]["digest"]
    scan = depot(repo) / code
    if (
        not path.is_file()
        or not scan.is_file()
        or digest(path) != job["mapping"]["model_hash"]
        or digest(scan) != code
    ):
        raise ChangeError("原件缺失或内容已变动", 409)


def timeline(db: DB, key: int) -> list[Data]:
    """一次读取该问题的所有操作，同日按事件编号排序。"""
    from app.progress.store import unpack

    return [
        unpack(row)
        for row in db.execute("SELECT * FROM field_records WHERE parent=? ORDER BY id", (key,))
    ]


def ticket(db: DB, key: int, cutoff: str = "9999-12-31") -> Data:
    """问题和工单共用一个编号。驳回的草稿不会产生工单。"""
    source = get(db, key, "issue")
    events = [e for e in timeline(db, key) if e["data"]["effective"] <= cutoff]
    row = dict(
        source["data"],
        measurement=source["data"]["status"],
        id=key,
        events=events,
        note="",
        status="draft",
        created=source["created"],
        author=source["author"],
    )
    for ev in events:
        data = ev["data"]
        row.update(
            status=ev["kind"],
            note=data.get("note", data.get("action", "")),
            author=ev["author"],
        )
        if ev["kind"] == "confirm":
            row.update(
                ticket=f"QC-{key:06}",
                confirmed=data["effective"],
                owner=data["owner"],
                instruction="核对实测依据并拟定整改措施",
                dispatch="草稿 · 未下发",
            )
        if ev["kind"] == "repair":
            row.update(owner=data["owner"], date_done=data["date_done"])
    return row


def entry(
    db: DB, repo: Repository, key: int, request: Decision | Repair | Retest, action: str
) -> Data:
    """重复操作在写锁内去重，仅按状态流转，关闭须引用最新一次通过的同范围复测。"""
    issue = ticket(db, key)
    info = request.model_dump(mode="json")
    record = get(db, issue["run_id"], "run")["data"]
    suggested = issue["status"]
    identity = f"{action}:{key}"
    today = date.today().isoformat()
    info["effective"] = today
    if action in ("confirm", "dismiss", "rescan"):
        if suggested == action or (action == "confirm" and "ticket" in issue):
            return issue
        if suggested not in ("draft", "rescan"):
            raise ChangeError("现场结论已有记录", 409)
        if action == "confirm" and issue["status"] == "rescan":
            raise ChangeError("已要求补扫，请使用新扫描复核", 409)
        if action == "confirm" and (
            issue["raw_p98"] is None or issue["coverage"] < record["rules"]["coverage"]
        ):
            raise ChangeError("覆盖不足，只能补扫或驳回")
        if action == "confirm" and not info["owner"]:
            raise ChangeError("请登记责任单位")
        if action == "confirm":
            verify(db, repo, record)
    elif action == "repair":
        if suggested == "repair" and all(
            issue["events"][-1]["data"].get(k) == v for k, v in info.items() if k != "effective"
        ):
            return issue
        if suggested not in ("confirm", "recheck"):
            raise ChangeError("请从已确认或复测未通过的工单登记整改", 409)
        if not issue.get("date_done", issue["confirmed"]) <= info["date_done"] <= today:
            raise ChangeError("整改日期须在确认日和今天之间")
        identity += f":{issue['events'][-1]['id']}"
    else:
        if suggested == "close" and issue["events"][-1]["data"]["run_id"] == info["run_id"]:
            return issue
        if suggested not in ("repair", "recheck"):
            raise ChangeError("请先登记整改", 409)
        follow = get(db, info["run_id"], "run")
        fresh = follow["data"]
        if (
            fresh["parent"] != issue["run_id"]
            or fresh["capture"]["collected"] < issue["date_done"]
        ):
            raise ChangeError("须用原任务关联且整改后采集的复测", 409)
        if (
            suggested == "recheck"
            and issue["events"][-1]["data"]["run_id"] == follow["id"]
            and action == "recheck"
        ):
            return issue
        if action == "recheck" and any(
            ev["kind"] == "recheck" and ev["data"]["run_id"] >= follow["id"]
            for ev in issue["events"]
        ):
            raise ChangeError("这次复测已用于上一次整改，请重新采集", 409)
        verify(db, repo, fresh)
        output = db.execute(
            "SELECT output FROM scan_jobs WHERE id=? AND status='done'", (follow["id"],)
        ).fetchone()
        row = (
            next(
                (r for r in json.loads(output[0])["elements"] if r["guid"] == issue["guid"]),
                None,
            )
            if output
            else None
        )
        if not row:
            raise ChangeError("复测未覆盖原构件", 409)
        info.update(result=row["status"], p98=row["p98"], coverage=row["coverage"])
        if action == "close":
            last = issue["events"][-1]
            if (
                suggested != "recheck"
                or last["data"]["run_id"] != follow["id"]
                or row["status"] != "within"
            ):
                raise ChangeError("请先登记本构件通过的复测结果", 409)
            # 不允许在新复测已经出现后再用过去的结果关闭。
            if db.execute(
                """SELECT 1 FROM scan_jobs j JOIN field_records f ON f.id=j.id
              WHERE f.parent=? AND j.id>? AND j.status!='failed'""",
                (issue["run_id"], follow["id"]),
            ).fetchone():
                raise ChangeError("已有更新的复测，请核实最新结果", 409)
        else:
            identity += f":{follow['id']}"
    save(db, action, issue["component"], info, key, identity)
    return ticket(db, key)


def open_items(db: DB, as_of: str) -> list[Data]:
    """采集、确认均已发生的有效记录才进入现场摘要。"""
    rows = []
    for item in db.execute("SELECT id FROM field_records WHERE kind='issue' ORDER BY id"):
        t = ticket(db, item[0], as_of)
        if "ticket" in t and t["status"] != "close" and t["captured"] <= as_of:
            rows.append(t)
    return rows


def evidence(
    db: DB, reports: list[int], issues: list[int], zone: str, as_of: date
) -> list[str]:
    """按区域和日期冻结已确认问题、统计依据及未关闭风险。"""
    from app.agents.progress import SiteInspector

    statements = []
    for key in reports:
        data = get(db, key, "report")["data"]
        if data["as_of"] > as_of.isoformat():
            raise ChangeError("引用的进度报告晚于统计日")
        lines = [r for r in data["rows"] if not zone or r["zone_id"] == zone]
        if not lines:
            raise ChangeError("现场报告未覆盖申报区域")
        late = sum(r["state"] == "落后" for r in lines)
        pending = sum(r["variance_pp"] is None for r in lines)
        statements.append(
            f"联合报告 #{key} · {data['as_of']} · 落后 {late} 条，待核实 {pending} 条，未关闭问题 {len({v['id'] for r in lines for v in r['quality']})} 项"
        )
    for key in issues:
        t = ticket(db, key, as_of.isoformat())
        if (
            "ticket" not in t
            or t["captured"] > as_of.isoformat()
            or (zone and not any(link["zone_id"] == zone for link in t["links"]))
        ):
            raise ChangeError("请选择已确认且覆盖申报区域的实测问题")
        statements.append(SiteInspector.describe(t))
    return statements
