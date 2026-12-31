"""进度对比及有时间边界的工程联合快照。"""

from datetime import date
from decimal import Decimal

from app.agents.progress import ProgressAnalyst
from app.changes.schemas import ChangeError
from app.inspections.service import open_items
from app.knowledge.repository import get_version
from app.knowledge.service import intact
from app.progress.schemas import Comparison, Report
from app.progress.store import DB, Data, get, records
from app.repository import Repository


def compare(db: DB, repo: Repository, request: Comparison) -> Data:
    """取指定计划、实测两版，记录截至统计日的原始证据版本。"""
    plan = get(db, request.plan_id, "snapshot")
    logs = get(db, request.actual_id, "snapshot")
    cutoff = request.cutoff.isoformat()
    if not plan["data"]["plans"] or not logs["data"]["actuals"] and logs["id"] != plan["id"]:
        raise ChangeError("请选择包含目标记录的版本")
    rows = ProgressAnalyst.compare(plan["data"]["plans"], logs["data"]["actuals"])
    output = []
    for r in rows:
        if r["data_date"] > cutoff:
            continue
        if r.get("document_id"):
            v = get_version(db, r["document_id"])
            r["document"] = dict(
                id=v.id, revision=v.revision, sha256=v.sha256, updated=v.updated_at.isoformat()
            )
            if not (
                v.current
                and v.ready
                and v.date <= request.cutoff
                and intact(repo.settings.database, v.sha256)
            ):
                r["state"] = "待核实"
                r["variance_pp"] = None
                r["gaps"].append("资料版本失效或超出统计日")
        output.append(r)
    if not output:
        raise ChangeError("统计日内没有活动")
    return dict(
        **request.model_dump(mode="json"),
        plan_name=plan["title"],
        actual_name=logs["title"],
        rows=output,
    )


def join(db: DB, options: Report) -> Data:
    """冻结依据并将工单按活动、区域、统计时点关联，保留未匹配的工单。"""
    source = get(db, options.comparison_id, "comparison")["data"]
    day = options.as_of.isoformat()
    if day < source["cutoff"] or options.as_of > date.today():
        raise ChangeError("报告日期应在统计日和今天之间")
    opened = open_items(db, day)
    prior = {}
    attached = set()
    for row in source["rows"]:
        k = (row["activity_id"], row["zone_id"])
        previous = prior.get(k)
        row["period_change"] = (
            str(Decimal(row["observed_pct"]) - Decimal(previous))
            if row["variance_pp"] is not None and previous is not None
            else None
        )
        if row["variance_pp"] is not None:
            prior[k] = row["observed_pct"]
        quality = []
        for item in opened:
            matches = [
                link for link in item["links"] if (link["activity_id"], link["zone_id"]) == k
            ]
            if matches:
                attached.add(item["id"])
                quality.append(
                    dict(
                        id=item["id"],
                        ticket=item["ticket"],
                        component=item["component"],
                        status=item["status"],
                        captured=item["captured"],
                        links=matches,
                        run_id=item["run_id"],
                    )
                )
        row["quality"] = quality
    from app.fabrication.issues import outstanding

    fabrication = outstanding(db, day)
    for row in source["rows"]:
        row["fabrication"] = [
            i["id"]
            for i in fabrication
            if (i["activity_id"], i["zone_id"]) == (row["activity_id"], row["zone_id"])
        ]
    return dict(
        fabrication=fabrication,
        **source,
        **options.model_dump(mode="json"),
        issues=opened,
        unmatched=[v["id"] for v in opened if v["id"] not in attached],
        scenarios=[
            s
            for s in records(db, "scenario", options.comparison_id)
            if s["created"][:10] <= day
        ],
    )
