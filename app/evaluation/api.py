"""在工作台身份与资料分级边界内管理计算版本、回放、导出与试点。"""

import json

from fastapi import APIRouter, BackgroundTasks, Response

from app.changes.schemas import ChangeError
from app.evaluation import professional
from app.evaluation.jobs import enqueue, execute
from app.evaluation.replay import TITLES, version_diff
from app.evaluation.store import Case, Launch, create, detail, entry, trace
from app.portfolio.service import Pilot, cards, history, record
from app.progress.store import Data
from app.repository import Repository


def router_for(repo: Repository) -> APIRouter:
    """各业务入口沿用本机权限；导出和回看可定位同一轮依据。"""
    from app.evaluation.local import local_router
    from app.evaluation.scenarios import scenario_router
    from app.portfolio.screening import portfolio_router

    router = APIRouter(tags=["工作流与评测"])
    router.include_router(local_router(repo))
    router.include_router(scenario_router(repo))
    router.include_router(portfolio_router(repo))

    @router.get("/workflows")
    def workflows() -> list[Data]:
        """专业与业务目录。"""
        with repo.transaction() as db:
            return cards(db)

    @router.get("/workflows/{kind}")
    def card(kind: str) -> Data:
        """查看单项边界、历史依据和可用预期。"""
        found = next((c for c in workflows() if c["key"] == kind), None)
        if not found:
            raise ChangeError("工作流未登记", 404)
        return found

    @router.get("/evaluation/sources")
    def sources() -> list[Data]:
        """仅提供可定位的原始结果索引，避免复制全文到选项。"""
        with repo.transaction() as db:
            result = professional.sources(db)
            for row in db.execute("""SELECT id,title,kind FROM field_records WHERE kind IN
                                     ('fm_diagnosis','fab_run') ORDER BY id DESC"""):
                result.append(
                    dict(
                        id=row[0],
                        title=row[1],
                        workflow="equipment" if row[2] == "fm_diagnosis" else "manufacturing",
                    )
                )
            for key, category, payload in db.execute(
                "SELECT id,kind,payload FROM ledger_versions WHERE kind IN ('batch','comparison') ORDER BY id DESC"
            ):
                result.extend(
                    dict(
                        id=key,
                        title=("比选 · " if category == "comparison" else "批次 · ")
                        + r["name"],
                        workflow="design",
                        subject=r["name"],
                    )
                    for r in json.loads(payload)["rows"]
                )
            for key, version, raw in db.execute(
                "SELECT id,version_id,payload FROM usable_chunks WHERE id IN (SELECT id FROM usable_chunks ORDER BY id DESC LIMIT 500) ORDER BY id DESC"
            ):
                part = json.loads(raw)
                result.append(
                    dict(
                        id=key,
                        workflow="planning",
                        title=f"资料 #{version} 第 {part.get('page', '?')} 页",
                        subject=part.get("text", "")[:1000],
                    )
                )
            return result

    @router.get("/evaluation/sources/{kind}/{key}")
    def provenance(kind: str, key: int) -> Data:
        """只查当前专业、编号和证据版本，不执行新测算。"""
        if kind not in professional.SPECIAL:
            raise ChangeError("请选择模型、造价、材料碳或采购版本")
        with repo.transaction() as db:
            return professional.capture(db, kind, key, repo)

    @router.post("/evaluation/cases")
    def capture(item: Case) -> Data:
        """冻结业务输入或登记预期修订。"""
        with repo.transaction(write=True) as db:
            return create(db, item, repo)

    @router.get("/evaluation/cases")
    def cases() -> list[Data]:
        """列表省略大型快照。"""
        with repo.transaction() as db:
            return [
                dict(**dict(r), expected=json.loads(r["label"]))
                for r in db.execute(
                    """SELECT id,workflow,source,subject,expected AS label,parent,trace,tolerance,created,digest,
                NOT EXISTS(SELECT 1 FROM evaluation_cases n WHERE n.parent=c.id) AS latest
                FROM evaluation_cases c ORDER BY id DESC"""
                )
            ]

    @router.get("/evaluation/cases/{key}")
    def inspect(key: int) -> Data:
        """原始证据链和冻结输入。"""
        with repo.transaction() as db:
            return entry(db, key)

    @router.post("/evaluation/runs", status_code=202)
    def launch(job: Launch, tasks: BackgroundTasks) -> Data:
        """先提交任务再启动后台计算，默认无模型调用。"""
        if job.explain and not repo.settings.model_available:
            raise ChangeError("请先配置并启用文本模型", 409)
        with repo.transaction(write=True) as db:
            key = enqueue(db, job)
        tasks.add_task(execute, repo, key)
        return dict(id=key, status="queued")

    @router.get("/evaluation/runs")
    def runs() -> list[Data]:
        """刷新或重启后仍可找到每次任务。"""
        with repo.transaction() as db:
            return [
                dict(r)
                for r in db.execute("""SELECT j.*,count(r.sample) AS completed
                FROM evaluation_runs j LEFT JOIN evaluation_results r ON r.run=j.id
                GROUP BY j.id ORDER BY j.id DESC""")
            ]

    @router.get("/evaluation/runs/{key}")
    def report(key: int) -> Data:
        """运行进度、通过率、缺证及每件用时。"""
        with repo.transaction() as db:
            return detail(db, key)

    @router.get("/evaluation/runs/{key}/diff")
    def diff(key: int, previous: int | None = None) -> Data:
        """按输入摘要跨标注版本配对，分列新增、缺失及实际变化。"""
        with repo.transaction() as db:
            current = detail(db, key)
            other = detail(db, previous) if previous is not None else None
            if other and (other["status"] != "done" or previous == key):
                raise ChangeError("请选另一轮已完成的报告")
            base = {r["digest"]: r for r in other["results"]} if other else {}
            changes = []
            for r in current["results"]:
                case = entry(db, r["sample"])
                before = base.pop(r["digest"], None)
                old = before["actual"] if before else case["baseline"]
                changes.append(
                    dict(
                        sample=r["sample"],
                        trace=r["trace"],
                        workflow=r["workflow"],
                        added=bool(other and not before),
                        old=old,
                        actual=r["actual"],
                        expected=r["expected"],
                        previous_expected=before["expected"] if before else None,
                        changes=version_diff(old, r["actual"]),
                        delta=r["delta"],
                        problem=r["problem"],
                        critical=r["critical"],
                        source=r["source"],
                        original=case["snapshot"].get("original"),
                    )
                )
            return dict(
                run=key,
                previous=previous,
                previous_rule=other["version"] if other else None,
                rule=current["version"],
                rows=changes,
                removed=[x["sample"] for x in base.values()],
            )

    @router.get("/evaluation/runs/{key}/export")
    def export(key: int, previous: int | None = None) -> Response:
        """下载纯数据包，文件正文不含业务附件或服务凭据。"""
        job = report(key)
        if job["status"] != "done":
            raise ChangeError("请等待回放完成", 409)
        comparison = diff(key, previous)
        with repo.transaction(write=True) as db:
            tid = trace(db, "导出评测", dict(run=key, origin=job["trace"], previous=previous))
        return Response(
            json.dumps(dict(report=job, diff=comparison, trace=tid), ensure_ascii=False),
            media_type="application/json",
            headers={"Content-Disposition": f"attachment; filename=evaluation-{key}.json"},
        )

    @router.get("/traces")
    def recent(workflow: str | None = None) -> list[Data]:
        """由本机审计页按业务流程反查，不向索引投影原文。"""
        with repo.transaction() as db:
            return [
                dict(r)
                for r in db.execute(
                    """SELECT id,created,actor,action,
                json_extract(details,'$.workflow') AS workflow, json_extract(details,'$.run') AS run
                FROM trace_links WHERE ? IS NULL OR json_extract(details,'$.workflow')=?
                ORDER BY id DESC LIMIT 300""",
                    (workflow, workflow),
                )
            ]

    @router.get("/traces/{key}")
    def timeline(key: int) -> Data:
        """回放线索按项目身份读取，仅提取模型去向、结果和资料编号。"""
        with repo.transaction() as db:
            point = db.execute("SELECT * FROM trace_links WHERE id=?", (key,)).fetchone()
            if not point:
                raise ChangeError("未找到追踪编号", 404)
            info = json.loads(point["details"])
            job = db.execute("SELECT id FROM evaluation_runs WHERE trace=?", (key,)).fetchone()
            rid = job[0] if job else info.get("run")
            sample = db.execute(
                "SELECT id FROM evaluation_cases WHERE trace=?", (key,)
            ).fetchone()
            if sample and not rid:
                rid = db.execute(
                    "SELECT max(run) FROM evaluation_results WHERE sample=?", (sample[0],)
                ).fetchone()[0]
            events = [dict(point)]
            if not rid and sample:
                events.extend(
                    dict(
                        action="样本依据",
                        workflow=c["workflow"],
                        source=c["source"],
                        version=c["snapshot"].get("version"),
                        digest=c["digest"],
                    )
                    for c in [entry(db, sample[0])]
                )
            if rid:
                data = detail(db, rid)
                events = [
                    dict(t)
                    for t in db.execute(
                        """SELECT DISTINCT * FROM trace_links WHERE id=?
                           OR id IN (SELECT trace FROM evaluation_cases WHERE id IN (SELECT value FROM json_each(?)))
                           OR json_extract(details,'$.run')=? ORDER BY id""",
                        (data["trace"], data["ids"], rid),
                    )
                ]
                for r in data["results"]:
                    frozen = entry(db, r["sample"])["snapshot"]
                    events.append(
                        dict(
                            action="业务依据",
                            sample=r["sample"],
                            source=r["source"],
                            workflow=r["workflow"],
                            versions={
                                k: frozen[k]
                                for k in (
                                    "page",
                                    "version",
                                    "chunk",
                                    "log",
                                    "parent",
                                    "rule",
                                    "refs",
                                )
                                if k in frozen
                            },
                            sources=r["actual"].get("sources", []),
                        )
                    )
                    for call in json.loads(r["commentary"] or "{}").get("calls", []):
                        for ev in db.execute(
                            "SELECT created,action,detail FROM governance_events WHERE task=? ORDER BY id",
                            (call,),
                        ):
                            data_fields = json.loads(ev["detail"])
                            events.append(
                                dict(
                                    action=ev["action"],
                                    created=ev["created"],
                                    call=call,
                                    **{
                                        k: data_fields[k]
                                        for k in (
                                            "target",
                                            "level",
                                            "model",
                                            "reason",
                                            "sources",
                                        )
                                        if k in data_fields
                                    },
                                )
                            )
                events.extend(
                    dict(
                        action="计算结果",
                        sample=r["sample"],
                        result=r["actual"].get("status"),
                        problem=r["problem"],
                        elapsed=r["elapsed"],
                        commentary=r["commentary"],
                    )
                    for r in data["results"]
                )
            for event in events:
                if isinstance(event.get("details"), str):
                    event["details"] = json.loads(event["details"])
            return dict(id=key, run=rid, events=events, source=sample[0] if sample else None)

    @router.get("/pilots")
    def list_pilots() -> list[Data]:
        """查看测量记录及其修订沿革。"""
        with repo.transaction() as db:
            return history(db)

    @router.post("/pilots")
    def pilot(item: Pilot) -> Data:
        """根据本人的测量数据创建试点。"""
        with repo.transaction(write=True) as db:
            return record(db, item)

    @router.post("/pilots/{key}/assess")
    def assess(key: int, item: Pilot) -> Data:
        """沿用原来的工作流记录一轮实测。"""
        with repo.transaction(write=True) as db:
            return record(db, item, key)

    @router.get("/roadmap")
    def roadmap() -> Data:
        """在评测、试用、持续观察与退场之间给出下一步。"""
        with repo.transaction() as db:
            rows = history(db)
            latest = {}
            for row in rows:
                latest.setdefault(row["workflow"], row)
            plan = [
                latest.get(
                    k, dict(workflow=k, decision="准备", task="登记依据和人工耗时", priority=0)
                )
                for k in TITLES
            ]
            return dict(history=rows, actions=sorted(plan, key=lambda r: -r["priority"]))

    return router
