"""材料替换的证据链。严格使用版本编号，在单独的台账中保存个人复盘。"""

import json

from fastapi import APIRouter
from pydantic import Field, PositiveInt

from app.agents.registry import SPECIALISTS
from app.changes.repository import application, read_run
from app.changes.schemas import ChangeError, Context
from app.checks.service import current
from app.design.history import newer, outdated
from app.estimates.repository import fetch
from app.evaluation.jobs import VERSION
from app.evaluation.replay import PASS, calculate, differences, version_diff
from app.evaluation.store import Input, dumps, entry, trace
from app.governance.gate import levels
from app.knowledge.repository import now
from app.progress.store import DB, Data, user
from app.repository import Repository
from app.workflows.review import compare

ORDER = ("planning", "design", "bim", "cost", "carbon", "procurement")


class Scenario(Input):
    """用工作台已标定的版本绑定变更；省略的专业显式列为缺证。"""

    name: str = Field(min_length=1, max_length=100)
    change: PositiveInt
    run: str = Field(min_length=1, max_length=128)
    samples: list[PositiveInt] = Field(min_length=1, max_length=6)
    note: str = Field(min_length=1, max_length=600)


def initialize(db: DB) -> None:
    """输入、结果和每个环节分别固化，不复制原件。"""
    for query in (
        """CREATE TABLE IF NOT EXISTS evaluation_scenarios(
        id INTEGER PRIMARY KEY,title TEXT,created TEXT,actor TEXT,change_id INTEGER,job TEXT,
        snapshot TEXT,trace INTEGER REFERENCES trace_links(id))""",
        """CREATE TABLE IF NOT EXISTS scenario_steps(
        scenario INTEGER REFERENCES evaluation_scenarios(id),workflow TEXT,sample INTEGER REFERENCES evaluation_cases(id),
        digest TEXT,PRIMARY KEY(scenario,workflow))""",
        """CREATE TABLE IF NOT EXISTS scenario_results(
        id INTEGER PRIMARY KEY,scenario INTEGER REFERENCES evaluation_scenarios(id),created TEXT,
        actor TEXT,rule TEXT,payload TEXT,trace INTEGER REFERENCES trace_links(id))""",
    ):
        db.execute(query)


def freeze_context(db: DB, q: Scenario) -> Data:
    """申报号、审查批次和专业版本同时匹配；回放不代为签署。"""
    ticket = application(db, q.change)
    job = read_run(db, q.run)
    if (
        ticket.current != job.id
        or job.change_id != q.change
        or job.context.revision != ticket.revision
        or not job.assessment
    ):
        raise ChangeError("请选择该申请当前且已完成专业计算的审查记录", 409)
    cases = [entry(db, k) for k in q.samples]
    chosen = {c["workflow"]: c for c in cases}
    if len(chosen) != len(cases) or not set(chosen) <= set(ORDER):
        raise ChangeError("每个环节仅能登记同一项目的一条依据")
    linked = ticket.change.analysis_ids
    for c in cases:
        if c["workflow"] in {"cost", "carbon", "procurement"}:
            if c["source"] not in linked or c["snapshot"]["change"] not in (None, q.change):
                raise ChangeError("专业版本未被本次申请采用", 409)
    return dict(
        inputs=q.model_dump(),
        context=job.context.model_dump(mode="json"),
        findings={k: v.model_dump(mode="json") for k, v in job.findings.items()},
        assessment=job.assessment.model_dump(mode="json"),
        status=job.status,
        revision=ticket.revision,
        audit=[a.model_dump(mode="json") for a in job.audit],
        versions=[d.version_id for d in job.context.documents],
    )


def recompute(db: DB, repo: Repository, key: int, old: Data) -> Data:
    """按已登记的模型和条款分别复算，再把清单结论放入副本作专业复核。"""
    context = Context.model_validate(old["context"])
    latest = application(db, context.change_id)
    problems = []
    if latest.revision != old["revision"] or latest.current != old["inputs"]["run"]:
        problems.append("申请修订或审查批次已变更")
    samples = {
        r[0]: entry(db, r[1])
        for r in db.execute(
            "SELECT workflow,sample FROM scenario_steps WHERE scenario=?", (key,)
        )
    }
    stages = []
    versions = set(old["versions"])
    estimates = set()
    for flow in ORDER:
        if flow not in samples:
            problems.append(flow + " 缺少独立样本")
            continue
        case = samples[flow]
        snap = case["snapshot"]
        source = case["source"]
        marks = []
        if flow == "bim":
            row = db.execute("SELECT * FROM check_runs WHERE id=?", (source,)).fetchone()
            if not row or not current(db, repo, row):
                marks.append("审查资料换版或原件不可用")
            versions.update(snap["versions"])
            # 业务关系按台账外键核对，不依赖摘要中的数字串。
            if not db.execute(
                """SELECT 1 FROM check_history h JOIN check_findings f
                ON f.id=h.finding_id WHERE f.run_id=? AND h.change_id=?""",
                (source, context.change_id),
            ).fetchone():
                marks.append("模型审查尚未定位到变更依据")
        elif flow == "planning":
            versions.add(snap["version"])
        elif flow == "design":
            design_id = context.change.design_id
            target = snap["subject"]
            if design_id:
                direction = fetch(db, design_id, "direction")
                selection = fetch(db, direction["parent_id"], "selection")
                comparison = fetch(db, selection["parent_id"], "comparison")
                if (
                    comparison["parent_id"] != snap["batch_id"]
                    or target != direction["data"]["names"][-1]
                    or (snap.get("choice") and comparison["id"] != source)
                ):
                    marks.append("选定方向或批次与申请不一致")
            else:
                marks.append("未核实申请所选方向")
            batch = fetch(db, snap["batch_id"], "batch")
            dependencies = [v for v in batch["data"]["rows"] if v["name"] == target]
            marks.extend(outdated(db, repo, snap["run"], dependencies).get(target, []))
            rules = snap["run"]["constraints"]["rules"]
            versions.update(x["version"] for x in rules if x.get("version"))
            if "planning" in samples:
                clause = samples["planning"]["snapshot"]
                if not any(
                    r.get("chunk") == clause["chunk"]
                    and r.get("version") == clause["version"]
                    and r.get("excerpt") == clause["text"]
                    for r in rules
                ):
                    marks.append("资料原句与当前方案条款不匹配")
        else:
            evidence = snap["inputs"]
            if evidence.get("estimate_id"):
                estimates.add(evidence["estimate_id"])
                if newer(db, evidence["estimate_id"], "estimate"):
                    marks.append("清单、价格或排放因子已修订")
            else:
                marks.append("无法定位对应清单")
            if flow in ("cost", "carbon") and not evidence.get("baseline"):
                marks.append("缺少对比基准")
            if flow == "procurement" and any(
                r[0] > evidence["bids"]["id"]
                for r in db.execute(
                    "SELECT id FROM ledger_versions WHERE kind='bids' AND parent_id=?",
                    (evidence["package"]["id"],),
                )
            ):
                marks.append("同一采购包已有新报价")
        try:
            outcome = json.loads(dumps(calculate(flow, snap)))
            verdict = differences(
                case["expected"], outcome, case["tolerance"], limits=case["limits"]
            )
            if (
                outcome["status"] not in PASS
                or verdict
                or outcome.get("missing")
                or outcome.get("risks")
            ):
                marks.append("存在专业风险、缺证或判据偏差")
            if flow in ("cost", "carbon", "procurement"):
                ref = next((v for v in context.analyses.values() if v.id == source), None)
                if ref:
                    summary = outcome.get("total", outcome.get("shortlist"))
                    ref.summary = f"依据 #{source} · {summary} {outcome.get('unit', '')}"
                    ref.missing = list(outcome.get("missing", []))
                    ref.risks = list(outcome.get("risks", []))
                    ref.favorable = bool(
                        outcome.get("delta") is not None and float(outcome["delta"]) < 0
                    )
                else:
                    marks.append("专业快照未绑定所选报告")
        except Exception as exc:
            outcome = {}
            verdict = []
            marks.append("复算中断 · " + type(exc).__name__)
        problems.extend(flow + " · " + m for m in marks)
        stages.append(
            dict(
                workflow=flow,
                source=source,
                sample=case["id"],
                digest=case["digest"],
                trace=case["trace"],
                rule=snap.get("rule"),
                actual=outcome,
                expected=case["expected"],
                original=snap.get("original"),
                issues=marks,
                delta=verdict,
            )
        )
    if "design" in samples and estimates:
        selected = samples["design"]["snapshot"]
        linked_ids = {selected.get("estimate_id")}
        for flow in ("cost", "carbon"):
            field = selected.get("option", {}).get(flow + "_id")
            if flow in samples and field != samples[flow]["source"]:
                problems.append(flow + " · 所选方向与专业测算版本不符")
        if not estimates.issubset(linked_ids):
            problems.append("清单版本未在冻结方案中定位")
    if len(estimates) > 1:
        problems.append("采购、造价和碳核算的清单版本不一致")
    # 所有调用在本机确定性执行；源资料的最新状态只用于判断是否可沿用。
    from app.knowledge.schemas import LibraryError

    try:
        policies = levels(db, list(versions))
    except LibraryError:
        policies = []
        problems.append("有资料无法定位，请核实资料及访问级别")
    for p in policies:
        if p["id"] != p["current"] or not p["classified"]:
            problems.append("资料版本或资料分级需更新 #" + str(p["id"]))
    findings = [SPECIALISTS[name]().run(context) for name in context.agents]
    review = compare(findings, context.change.high_risk)
    return dict(
        stages=stages,
        problems=problems,
        documents=policies,
        review=review.model_dump(mode="json"),
        specialists=[x.model_dump(mode="json") for x in findings],
        conclusion="需核查"
        if problems or review.conflicts or review.missing_evidence
        else "供本人复核",
        mode="隔离复算 · 无模型调用 · 不登记业务决定",
    )


def scenario_router(repo: Repository) -> APIRouter:
    """同一事务提交场景与依据，成功后方可下载审计包。"""
    router = APIRouter(prefix="/evaluation/scenarios")

    @router.get("/sources")
    def candidates() -> Data:
        """按选择器提供已登记的版本号，避免从外部拼接原始输入。"""
        with repo.transaction() as db:
            return dict(
                rules=[
                    dict(r)
                    for r in db.execute(
                        "SELECT id,name FROM ledger_versions WHERE kind='constraints' ORDER BY id DESC"
                    )
                ],
                costs=[
                    dict(r)
                    for r in db.execute(
                        "SELECT id,name FROM ledger_versions WHERE kind='cost' AND json_extract(payload,'$.baseline_id') IS NOT NULL ORDER BY id DESC"
                    )
                ],
            )

    @router.get("")
    def index() -> Data:
        """返回可用变更批次及历史记录。"""
        with repo.transaction() as db:
            return dict(
                choices=[
                    dict(r)
                    for r in db.execute("""SELECT w.id,w.change_id,c.revision,
                json_extract(c.payload,'$.title') title FROM workflow_runs w JOIN change_requests c
                ON w.id=c.current_run WHERE w.assessment IS NOT NULL ORDER BY w.created_at DESC""")
                ],
                items=[
                    dict(r)
                    for r in db.execute(
                        "SELECT id,title,created,actor,change_id,trace FROM evaluation_scenarios ORDER BY id DESC"
                    )
                ],
            )

    @router.post("")
    def register(item: Scenario) -> Data:
        """只向推演区追加关联，不修改申请与采购台账。"""
        with repo.transaction(write=True) as db:
            snap = freeze_context(db, item)
            tid = trace(
                db, "登记变更推演", dict(change=item.change, job=item.run, samples=item.samples)
            )
            cur = db.execute(
                "INSERT INTO evaluation_scenarios(title,created,actor,change_id,job,snapshot,trace) VALUES(?,?,?,?,?,?,?)",
                (item.name, now(), user(), item.change, item.run, dumps(snap), tid),
            )
            assert cur.lastrowid
            for sid in item.samples:
                c = entry(db, sid)
                db.execute(
                    "INSERT INTO scenario_steps VALUES(?,?,?,?)",
                    (cur.lastrowid, c["workflow"], sid, c["digest"]),
                )
            return dict(id=cur.lastrowid, trace=tid)

    @router.post("/{key}/runs")
    def launch(key: int) -> Data:
        """固定专业输出、证据和变更差异。"""
        with repo.transaction(write=True) as db:
            row = db.execute(
                "SELECT snapshot FROM evaluation_scenarios WHERE id=?", (key,)
            ).fetchone()
            if not row:
                raise ChangeError("场景不存在", 404)
            snap = json.loads(row[0])
            result = recompute(db, repo, key, snap)
            tid = trace(
                db,
                "变更隔离复算",
                dict(
                    scenario=key,
                    change=snap["inputs"]["change"],
                    rule=VERSION,
                    outcome=result["conclusion"],
                    issues=result["problems"],
                ),
            )
            cur = db.execute(
                "INSERT INTO scenario_results(scenario,created,actor,rule,payload,trace) VALUES(?,?,?,?,?,?)",
                (key, now(), user(), VERSION, dumps(result), tid),
            )
            return dict(id=cur.lastrowid, trace=tid, **result)

    @router.get("/{key}/evidence")
    def evidence(key: int, run: int | None = None, previous: int | None = None) -> Data:
        """只能在相同场景内配对历史。最新状态单列，不覆盖冻结的专业判断。"""
        with repo.transaction() as db:
            info = db.execute(
                "SELECT * FROM evaluation_scenarios WHERE id=?", (key,)
            ).fetchone()
            if not info:
                raise ChangeError("场景不存在", 404)
            frozen = json.loads(info["snapshot"])
            history = [
                dict(r)
                for r in db.execute(
                    "SELECT id,created,rule,trace FROM scenario_results WHERE scenario=? ORDER BY id DESC",
                    (key,),
                )
            ]

            def load(rid: int) -> Data:
                """校验所属场景，不允许跨项目拼接。"""
                r = db.execute(
                    "SELECT payload FROM scenario_results WHERE scenario=? AND id=?", (key, rid)
                ).fetchone()
                if not r:
                    raise ChangeError("场景报告不存在", 404)
                return json.loads(r[0])

            top = run or (history[0]["id"] if history else None)
            result = load(top) if top else {}
            if previous and previous == top:
                raise ChangeError("请选择不同的报告")
            before = load(previous) if previous else {}
            return dict(
                id=key,
                trace=info["trace"],
                history=history,
                run=top,
                previous=previous,
                inputs=frozen["inputs"],
                revision=frozen["revision"],
                original=frozen["assessment"],
                audit=frozen["audit"],
                result=result,
                changes=version_diff(before, result) if previous else [],
                latest_revision=application(db, info["change_id"]).revision,
            )

    return router
