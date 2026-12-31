"""变更审查的短事务。申请可修订，每次执行独立保存事实、分析和决定。"""

import json
import sqlite3
from datetime import date
from uuid import uuid4

from app.agents.registry import SPECIALISTS, select
from app.changes.evidence import resolve
from app.changes.schemas import (
    Assessment,
    Change,
    ChangeError,
    Context,
    Decision,
    Detail,
    Entry,
    Finding,
    Launch,
    Run,
    RunHeader,
)
from app.design.history import planning
from app.estimates.repository import SCHEMA as LEDGER_SCHEMA
from app.estimates.repository import freeze
from app.inspections.service import evidence
from app.knowledge.repository import now
from app.operations.tickets import reference as maintenance
from app.repository import Repository
from app.schemas import Issue

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS change_requests(
        id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL,
        updated_at TEXT NOT NULL, current_run TEXT)""",
    """CREATE TABLE IF NOT EXISTS workflow_runs(
        id TEXT PRIMARY KEY, change_id INTEGER NOT NULL REFERENCES change_requests(id),
        created_at TEXT NOT NULL, status TEXT NOT NULL, snapshot TEXT NOT NULL,
        assessment TEXT, error TEXT)""",
    "CREATE INDEX IF NOT EXISTS runs_by_change ON workflow_runs(change_id,created_at)",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_open_run ON workflow_runs(change_id)
       WHERE status IN ('running','pending','ready','reviewing')""",
    """CREATE TABLE IF NOT EXISTS agent_findings(
        run_id TEXT NOT NULL REFERENCES workflow_runs(id), agent TEXT NOT NULL,
        result TEXT NOT NULL, PRIMARY KEY(run_id,agent))""",
    """CREATE TABLE IF NOT EXISTS change_reviews(
        run_id TEXT PRIMARY KEY REFERENCES workflow_runs(id), decision TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS change_audit(
        id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES workflow_runs(id),
        action TEXT NOT NULL, actor TEXT NOT NULL, message TEXT NOT NULL, occurred_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS change_events ON change_audit(run_id,id)",
)
OPEN = {"running", "pending", "ready", "reviewing"}
LIST = """SELECT c.id,c.revision,c.updated_at,c.current_run AS current,
        coalesce(r.status,'draft') AS status,c.payload,json_extract(r.snapshot,'$.agents') AS agents
        FROM change_requests c LEFT JOIN workflow_runs r ON r.id=c.current_run"""


def log(db: sqlite3.Connection, run_id: str, action: str, actor: str, message: str) -> None:
    """事件与对应的状态变动在同一事务中提交。"""
    db.execute(
        "INSERT INTO change_audit(run_id,action,actor,message,occurred_at) VALUES(?,?,?,?,?)",
        (run_id, action, actor, message, now()),
    )


def application(db: sqlite3.Connection, change_id: int) -> Detail:
    """读取申请及其全部批次的索引。"""
    row = db.execute(LIST + " WHERE c.id=?", (change_id,)).fetchone()
    if not row:
        raise ChangeError("设计变更申请不存在", 404)
    rows = db.execute(
        "SELECT id,change_id,status,created_at FROM workflow_runs WHERE change_id=? ORDER BY created_at DESC",
        (change_id,),
    )
    return Detail(
        id=change_id,
        revision=row["revision"],
        updated_at=row["updated_at"],
        status=row["status"],
        current=row["current"],
        change=Change.model_validate_json(row["payload"]),
        runs=[RunHeader(**dict(r)) for r in rows],
    )


def unlocked(item: Detail, revision: int | None) -> None:
    """审查中的申请冻结，拒绝另一个标签页覆盖新版。"""
    if item.status in OPEN:
        raise ChangeError("该申请正在分析或等待复核，请先完成当前批次", 409)
    if revision is not None and revision != item.revision:
        raise ChangeError("申请已更新，请刷新页面", 409)


def events(db: sqlite3.Connection, run_id: str, after: int = 0) -> list[Entry]:
    """按数据库提交顺序返回可回放的事件。"""
    rows = db.execute(
        "SELECT id,action,actor,message,occurred_at FROM change_audit WHERE run_id=? AND id>? ORDER BY id",
        (run_id, after),
    )
    return [Entry(**dict(r)) for r in rows]


def read_run(db: sqlite3.Connection, run_id: str) -> Run:
    """单个读快照内装配结果，避免出现报告和审批状态不一致。"""
    row = db.execute(
        """SELECT r.*,v.decision FROM workflow_runs r
       LEFT JOIN change_reviews v ON r.id=v.run_id WHERE r.id=?""",
        (run_id,),
    ).fetchone()
    if not row:
        raise ChangeError("审查批次不存在", 404)
    context = Context.model_validate_json(row["snapshot"])
    results = {
        s["agent"]: Finding.model_validate_json(s["result"])
        for s in db.execute("SELECT agent,result FROM agent_findings WHERE run_id=?", (run_id,))
    }
    return Run(
        id=run_id,
        change_id=row["change_id"],
        created_at=row["created_at"],
        status=row["status"],
        context=context,
        findings={k: results[k] for k in context.agents if k in results},
        assessment=Assessment.model_validate_json(row["assessment"])
        if row["assessment"]
        else None,
        decision=Decision.model_validate_json(row["decision"]) if row["decision"] else None,
        audit=events(db, run_id),
        error=row["error"],
    )


class ChangeStore:
    """复用同一项目的 SQLite 连接管理，所有工作流写操作都经这里。"""

    def __init__(self, project: Repository) -> None:
        """按项目数据库隔离检查点。"""
        self.project = project
        self.database = project.settings.database
        self.checkpoints = self.database.with_name(self.database.name + ".workflow.sqlite3")

    def initialize(self) -> list[str]:
        """只追加业务表，返回需要恢复的进行中批次。"""
        with self.project.transaction(write=True) as db:
            for sql in (*SCHEMA, *LEDGER_SCHEMA):
                db.execute(sql)
            return [
                r[0]
                for r in db.execute(
                    "SELECT id FROM workflow_runs WHERE status IN ('running','reviewing')"
                )
            ]

    def get(self, change_id: int) -> Detail:
        """读取一份变更申请。"""
        with self.project.transaction() as db:
            return application(db, change_id)

    def list_changes(self) -> list[dict[str, object]]:
        """工作台只取展示所需字段，报价及原文留在详情中。"""
        with self.project.transaction() as db:
            rows = db.execute(LIST + " ORDER BY c.updated_at DESC,c.id DESC")
            result = []
            for row in rows:
                data = dict(row)
                change = Change.model_validate_json(data.pop("payload"))
                data.update(
                    title=change.title, zone=change.zone, requested_by=change.requested_by
                )
                data["agents"] = (
                    json.loads(data["agents"]) if data["agents"] else select(change.specialists)
                )
                result.append(data)
            return result

    def save(
        self, change: Change, change_id: int | None = None, revision: int | None = None
    ) -> Detail:
        """保存草稿或生成新版。只断开当前指针，保留旧批次。"""
        select(change.specialists)
        with self.project.transaction(write=True) as db:
            if change_id is not None:
                existing = application(db, change_id)
                unlocked(existing, revision)
                if existing.change.maintenance_id != change.maintenance_id:
                    raise ChangeError("请保留关联维修工单")
                if existing.change.design_id != change.design_id:
                    raise ChangeError("请保留原始比选依据")
                if change.design_id and (
                    existing.change.option_a,
                    existing.change.option_b,
                    existing.change.zone,
                ) != (change.option_a, change.option_b, change.zone):
                    raise ChangeError("请从方案比选重新创建对应方向的草稿")
            if (
                change.design_id
                and change.specialists is not None
                and "planning_risk" not in change.specialists
            ):
                raise ChangeError("体量变更请保留规划风险专业")
            if change.maintenance_id:
                if (
                    not change_id
                    or not db.execute(
                        "SELECT 1 FROM field_records WHERE kind='fm_change' AND parent=? AND json_extract(payload,'$.change_id')=?",
                        (change.maintenance_id, change_id),
                    ).fetchone()
                ):
                    raise ChangeError("请从维修工单建立对应草稿")
                if change.specialists is not None and "operations" not in change.specialists:
                    raise ChangeError("维修变更须保留设施运维专业")
                maintenance(db, self.database, change.maintenance_id, change.zone)
            if change.design_id is not None:
                from app.estimates.repository import fetch

                if fetch(db, change.design_id, "direction")["change_id"] != change_id:
                    raise ChangeError("比选记录不属于本申请")
            freeze(db, change.analysis_ids, change_id, change.specialists)
            evidence(db, change.report_refs, change.issue_refs, change.zone, date.today())
            resolve(db, self.database, change.documents, date.today())
            if change_id is None:
                change_id = db.execute(
                    "INSERT INTO change_requests(revision,payload,updated_at) VALUES(1,?,?)",
                    (change.model_dump_json(), now()),
                ).lastrowid
                assert change_id is not None
            else:
                db.execute(
                    "UPDATE change_requests SET payload=?,revision=revision+1,current_run=NULL,updated_at=? WHERE id=?",
                    (change.model_dump_json(), now(), change_id),
                )
            return application(db, change_id)

    def start(self, change_id: int, launch: Launch) -> Run:
        """同时固定输入、区域台账、审批有效的证据和专业集合。"""
        if launch.use_model and not self.project.settings.model_available:
            raise ChangeError("未启用文字模型，仍可使用本地分析", 409)
        with self.project.transaction(write=True) as db:
            detail = application(db, change_id)
            unlocked(detail, launch.revision)
            today = date.today()
            change = detail.change
            agents = select(launch.agents if launch.agents is not None else change.specialists)
            parallel = change.parallel if launch.parallel is None else launch.parallel
            issues = [
                Issue.model_validate_json(row[0])
                for row in db.execute(
                    """SELECT payload FROM issues WHERE json_extract(payload,'$.zone')=?
                   AND json_extract(payload,'$.raised_date')<=? ORDER BY id""",
                    (change.zone, today.isoformat()),
                )
            ]
            docs = resolve(db, self.database, change.documents, today)
            if change.design_id and "planning_risk" not in agents:
                raise ChangeError("体量变更需核对已绑定的规划依据")
            if any(d.agent and d.agent not in agents for d in docs):
                raise ChangeError("所选资料包含未参与审查的专业，请调整专业或资料")
            from app.checks.service import issues_for_change

            if change.maintenance_id and "operations" not in agents:
                raise ChangeError("维修变更须核对运维依据")
            ctx = Context(
                maintenance=maintenance(db, self.database, change.maintenance_id, change.zone),
                site_evidence=evidence(
                    db, change.report_refs, change.issue_refs, change.zone, today
                ),
                analyses=freeze(db, change.analysis_ids, change_id, agents)
                | planning(db, self.project, change.design_id, agents),
                checks=issues_for_change(db, self.project, change_id),
                change_id=change_id,
                revision=detail.revision,
                as_of=today,
                change=change,
                agents=agents,
                parallel=parallel,
                use_model=launch.use_model,
                issues=issues,
                documents=docs,
            )
            run_id = uuid4().hex
            db.execute(
                "INSERT INTO workflow_runs(id,change_id,created_at,status,snapshot) VALUES(?,?,?,'running',?)",
                (run_id, change_id, now(), ctx.model_dump_json()),
            )
            db.execute(
                "UPDATE change_requests SET current_run=?,updated_at=? WHERE id=?",
                (run_id, now(), change_id),
            )
            log(
                db,
                run_id,
                "started",
                change.requested_by,
                f"冻结第 {detail.revision} 版申请和 {len(docs)} 份引用，{'并行' if parallel else '串行'}分析 {len(agents)} 个专业",
            )
            return read_run(db, run_id)

    def run(self, run_id: str) -> Run:
        """读取批次及历史依据。"""
        with self.project.transaction() as db:
            return read_run(db, run_id)

    def progress(self, run_id: str, key: str, result: Finding) -> None:
        """节点结果只登记一次，重放检查点不会追加重复记录。"""
        with self.project.transaction(write=True) as db:
            if db.execute(
                "INSERT OR IGNORE INTO agent_findings VALUES(?,?,?)",
                (run_id, key, result.model_dump_json()),
            ).rowcount:
                log(
                    db,
                    run_id,
                    "finding",
                    result.agent,
                    SPECIALISTS[key].tool + " · " + result.confidence,
                )

    def pause(self, run_id: str, assessment: Assessment) -> None:
        """保留不同复核路径，普通摘要也不能自动通过。"""
        status = "pending" if assessment.route == "human_review" else "ready"
        with self.project.transaction(write=True) as db:
            if db.execute(
                "UPDATE workflow_runs SET assessment=?,status=? WHERE id=? AND status='running'",
                (assessment.model_dump_json(), status, run_id),
            ).rowcount:
                log(
                    db,
                    run_id,
                    status,
                    "审查流程",
                    "、".join(assessment.reasons) or "摘要就绪，等待常规审批",
                )

    def claim(self, run_id: str, review: Decision) -> None:
        """单次领取签署权，再恢复图。若中途重启可从已登记的唯一决定继续。"""
        with self.project.transaction(write=True) as db:
            run = read_run(db, run_id)
            if run.status not in {"ready", "pending"}:
                raise ChangeError("批次尚未就绪或已复核", 409)
            if review.decision == "approved":
                if run.status == "pending" and not review.comment:
                    raise ChangeError("有风险的审查通过时须填写复核意见")
                from app.checks.service import issues_for_change

                if (
                    issues_for_change(db, self.project, run.context.change_id)
                    != run.context.checks
                ):
                    raise ChangeError("关联的工程发现已变化，请重新审查", 409)
                if run.context.change.maintenance_id and run.context.maintenance != maintenance(
                    db,
                    self.database,
                    run.context.change.maintenance_id,
                    run.context.change.zone,
                ):
                    raise ChangeError("维修依据发生改变，请更新审查快照", 409)
                if run.context.change.design_id:
                    frozen = run.context.analyses.get("planning_risk")
                    latest_plan = planning(
                        db, self.project, run.context.change.design_id, None
                    )["planning_risk"]
                    if frozen is None or frozen != latest_plan:
                        raise ChangeError("方案比选依据已变化或缺少规划结论，请复算后再审", 409)
                latest = resolve(db, self.database, run.context.change.documents, date.today())
                if latest != run.context.documents:
                    raise ChangeError("依据发生变化，请退回并重新分析", 409)
            db.execute(
                "INSERT INTO change_reviews VALUES(?,?)", (run_id, review.model_dump_json())
            )
            db.execute("UPDATE workflow_runs SET status='reviewing' WHERE id=?", (run_id,))
            log(
                db,
                run_id,
                "reviewing",
                review.reviewer,
                "登记复核决定 · " + review.reviewer_role,
            )

    def finish(self, run_id: str, decision: Decision) -> None:
        """只接受与人工登记完全一致的图返回值。"""
        with self.project.transaction(write=True) as db:
            row = read_run(db, run_id)
            if row.decision != decision:
                raise ChangeError("签署结果与登记不一致", 409)
            if db.execute(
                "UPDATE workflow_runs SET status=? WHERE id=? AND status='reviewing'",
                (decision.decision, run_id),
            ).rowcount:
                db.execute(
                    "UPDATE change_requests SET updated_at=? WHERE current_run=?",
                    (now(), run_id),
                )
                log(
                    db,
                    run_id,
                    decision.decision,
                    decision.reviewer,
                    decision.comment or "已通过",
                )

    def fail(self, run_id: str) -> None:
        """保留失败现场，不能伪造部分结论或绕过工作流检查点。"""
        with self.project.transaction(write=True) as db:
            msg = "审查未完成，请核对检查点和输入后重新分析。"
            if db.execute(
                "UPDATE workflow_runs SET status='failed',error=? WHERE id=? AND status IN ('running','reviewing')",
                (msg, run_id),
            ).rowcount:
                log(db, run_id, "failed", "审查流程", msg)
