"""复用项目台账的父子版本链，从结论反查固定依据和修订影响。"""

import sqlite3
from typing import Any

from app.changes.schemas import AnalysisReference, ChangeError
from app.checks.service import snapshot
from app.estimates.repository import fetch, save
from app.knowledge.schemas import LibraryError
from app.repository import Repository

KINDS = (
    "brief",
    "constraints",
    "site",
    "feasibility",
    "batch",
    "comparison",
    "selection",
    "direction",
    "benchmark",
)
Data = dict[str, Any]


def lineage(db: sqlite3.Connection, key: int) -> dict[str, Data]:
    """无需在每个比选结果重复存储原始地块和资料。"""
    records = {}
    while key:
        item = fetch(db, key, *KINDS)
        records[item["kind"]] = item
        key = item["parent_id"]
    return records


def outdated(
    db: sqlite3.Connection, repo: Repository, run: Data, rows: list[Data]
) -> dict[str, list[str]]:
    """同名版本更新或原件失效仅影响引用该版的方案。"""
    reasons = []
    for kind, key in (("brief", "brief_id"), ("constraints", "rules_id"), ("site", "site_id")):
        if newer(db, run[key], kind):
            reasons.append(
                {"brief": "任务书", "constraints": "条款集", "site": "场地"}[kind] + " 已修订"
            )
    try:
        if (
            snapshot(
                db, repo, [r["version"] for r in run["constraints"]["rules"] if r["version"]]
            )
            != run["sources"]
        ):
            reasons.append("条款原文变化")
    except LibraryError:
        reasons.append("条款原件失效")
    result = {}
    for row in rows:
        notes = reasons.copy()
        # 同清单补录新版测算时，仅通知已绑定该专业的方向。
        for field in ("cost", "carbon"):
            if (
                row[field]
                and db.execute(
                    "SELECT 1 FROM ledger_versions WHERE kind=? AND parent_id=? AND id>? LIMIT 1",
                    (field, row["estimate_id"], row[field]["id"]),
                ).fetchone()
            ):
                notes.append(("造价" if field == "cost" else "隐含碳") + "测算已修订")
        if row["estimate_id"] and newer(db, row["estimate_id"], "estimate"):
            notes.append("清单、价格或因子已更新")
        if notes:
            result[row["name"]] = notes
    return result


def newer(db: sqlite3.Connection, key: int, kind: str) -> bool:
    """按同项目同名称的最新提交识别修订。"""
    return (
        db.execute(
            "SELECT 1 FROM ledger_versions a JOIN ledger_versions b ON a.name=b.name AND a.kind=b.kind WHERE a.id=? AND a.kind=? AND b.id>a.id LIMIT 1",
            (key, kind),
        ).fetchone()
        is not None
    )


def planning(
    db: sqlite3.Connection, repo: Repository, key: int | None, agents: list[str] | None
) -> dict[str, AnalysisReference]:
    """每次发起重新校验版本，已生成的分析保存当时的摘要。"""
    if key is None:
        return {}
    row = fetch(db, key, "direction")
    data = row["data"]
    pair = data["pair"]
    if agents is not None and "planning_risk" not in agents:
        return {}
    run = lineage(db, key)["feasibility"]["data"]
    missing = []
    risks = []
    for item in pair:
        for specialty in ("cost", "carbon"):
            if item[specialty]:
                missing.extend(
                    item["name"] + " · " + message for message in item[specialty]["missing"]
                )
                risks.extend(
                    item["name"] + " · " + message for message in item[specialty]["risks"]
                )
        missing.extend(item["name"] + " · " + x for x in item["gaps"])
        risks.extend(item["name"] + " · " + x for x in item["warnings"])
        for check in item["checks"]:
            if check["status"] in ("冲突", "待论证"):
                risks.append(
                    f"{item['name']} · {check['metric']} {check['status']} · {check['source']}"
                )
    for risk in run["risks"]:
        # 地块级定位提示已由方案专项距离和筛查结论代替。
        if "distance" in risk:
            continue
        message = risk["topic"] + " · " + risk["advice"]
        if risk["status"] == "缺证":
            missing.append(message)
        if risk["status"] in ("冲突", "待论证"):
            risks.append(message)
    for name, notes in outdated(db, repo, run, pair).items():
        missing.append(name + " 需复算：" + "/".join(notes))
    return {
        "planning_risk": AnalysisReference(
            id=key,
            name=row["name"],
            version="1.0",
            summary=data["summary"],
            missing=missing,
            risks=risks,
            favorable=False,
        )
    }


def draft(db: sqlite3.Connection, repo: Repository, key: int, before: str, after: str) -> int:
    """同一选择及有向方案对只创建一次草稿，比较结果与草稿同事务保存。"""
    from app.changes.schemas import Change, Inputs
    from app.governance.access import actor
    from app.knowledge.repository import now

    records = lineage(db, key)
    if next(iter(records)) != "selection":
        raise ChangeError("请选择已记录的取舍")
    selection = records["selection"]["data"]
    if before == after or not {before, after} <= set(selection["names"]):
        raise ChangeError("请从保留方案中选择两个不同方向")
    for row in db.execute(
        "SELECT change_id,payload FROM ledger_versions WHERE kind='direction' AND parent_id=?",
        (key,),
    ):
        import json

        if json.loads(row[1])["names"] == [before, after]:
            return row[0]
    run = records["feasibility"]["data"]
    by_name = {r["name"]: r for r in records["comparison"]["data"]["rows"]}
    pair = [by_name[before], by_name[after]]
    if outdated(db, repo, run, pair):
        raise ChangeError("关联版本已变化，请先复算", 409)
    title = f"{before} → {after}"
    summary = (
        title
        + "；"
        + "、".join(
            f"{k} {x} → {pair[1]['metrics'][k]}"
            for k, x in pair[0]["metrics"].items()
            if x != pair[1]["metrics"][k]
        )
    )
    sources = list(
        dict.fromkeys(
            c["source"] for item in pair for c in item["checks"] if c["status"] != "不适用"
        )
    )
    change = Change(
        title=title,
        zone=run["brief"]["zone"],
        requested_by=actor.get() or "本机",
        option_a=before,
        option_b=after,
        reason=selection["reason"][:500],
        high_risk=any(x["group"] == "冲突" for x in pair),
        inputs=Inputs(
            planning_note=summary[:500],
            planning_ref=(f"比选 #{selection['comparison_id']} · " + "、".join(sources))[:500],
        ),
    )
    cursor = db.execute(
        "INSERT INTO change_requests(revision,payload,updated_at) VALUES(1,?,?)",
        (change.model_dump_json(), now()),
    )
    assert cursor.lastrowid
    change.design_id = save(
        db,
        "direction",
        title[:80],
        dict(pair=pair, names=[before, after], summary=summary, sources=sources),
        cursor.lastrowid,
        key,
    )
    db.execute(
        "UPDATE change_requests SET payload=? WHERE id=?",
        (change.model_dump_json(), cursor.lastrowid),
    )
    return cursor.lastrowid
