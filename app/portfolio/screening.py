"""本人登记应用候选，按测量准备情况识别试用缺口。"""

import json

from fastapi import APIRouter, Response
from pydantic import Field

from app.changes.schemas import ChangeError
from app.evaluation.store import Input, dumps, trace
from app.knowledge.repository import now
from app.portfolio.service import cards, history
from app.progress.store import DB, Data, user
from app.repository import Repository

DDL = """CREATE TABLE IF NOT EXISTS personal_trials(
 id INTEGER PRIMARY KEY,parent INTEGER UNIQUE REFERENCES personal_trials(id),workflow TEXT,
 created TEXT,actor TEXT,payload TEXT,trace INTEGER REFERENCES trace_links(id))"""
SKILLS = ("定义任务", "组织资料", "检索", "评测", "梳理流程", "治理", "验证", "沟通")


class Candidate(Input):
    """自评等级按一到五级保存，不增加第二个批准身份。"""

    workflow: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    monthly: int = Field(ge=0, le=100000)
    risk: int = Field(ge=1, le=5)
    effort: int = Field(ge=1, le=5)
    inputs: str = Field(default="", max_length=300)
    purpose: str = Field(default="", max_length=300)
    measure: str = Field(default="", max_length=300)
    manual: float | None = Field(default=None, gt=0, le=100000)
    review: bool = True
    skills: dict[str, int] = Field(default_factory=dict)
    target: int = Field(default=3, ge=1, le=5)
    parent: int | None = Field(default=None, gt=0)


def matrix(db: DB) -> Data:
    """各项准备度以实有记录为依据，没有样本时不给出已验证结论。"""
    flows = cards(db)
    saved = history(db)
    candidates = [
        dict(**dict(row), **json.loads(row["payload"]))
        for row in db.execute("SELECT * FROM personal_trials ORDER BY id DESC")
    ]
    replaced = {v["parent"] for v in candidates}
    latest = [v for v in candidates if v["id"] not in replaced]
    cover = []
    for c in flows:
        flow = c["key"]
        rows = [r for r in latest if r["workflow"] == flow]
        pilot = next((r for r in saved if r["workflow"] == flow), None)
        actual = c["last"]
        rule = db.execute(
            "SELECT revision FROM workflow_versions WHERE workflow=? ORDER BY id DESC LIMIT 1",
            (flow,),
        ).fetchone()
        has_source = db.execute(
            "SELECT 1 FROM evaluation_cases WHERE workflow=? AND source>0 AND trace IS NOT NULL LIMIT 1",
            (flow,),
        ).fetchone()
        tests = db.execute(
            """SELECT count(DISTINCT r.sample) FROM evaluation_results r
                   JOIN evaluation_cases c ON c.id=r.sample WHERE c.workflow=? AND r.problem=''""",
            (flow,),
        ).fetchone()[0]
        # 覆盖率衡量项目内是否真的跑过；不把业务注册当作已通过验证。
        evidence = dict(
            边界说明=bool(c["boundary"]),
            核对责任=bool(c["role"]),
            可回放=bool(c["labels"]),
            业务依据=bool(has_source),
            已标注=c["cases"] > 0,
            已实测=bool(tests),
            已追踪=bool(actual.get("trace")),
            人工基准=any(r["inputs"]["manual"] for r in rows)
            or bool(pilot and pilot["inputs"]["manual"]),
            关键判据=bool(actual.get("should_block")),
            个人试点=bool(pilot),
        )
        gaps = [k for k, ok in evidence.items() if not ok]
        cover.append(
            dict(
                workflow=flow,
                name=c["name"],
                tests=tests,
                rule=rule[0] if rule else None,
                criteria=evidence,
                coverage=round(100 * (1 - len(gaps) / len(evidence)), 1),
                gaps=gaps,
                latest=actual,
                role=c["role"],
                pilot=pilot["id"] if pilot else None,
            )
        )
    ordered = sorted(
        latest, key=lambda x: (-x["initial"], -x["eligible"], -x["priority"], -x["id"])
    )
    for row in cover:
        recent = next((x for x in ordered if x["workflow"] == row["workflow"]), None)
        proof = row["latest"]
        if not recent or not recent["initial"] or recent["baseline"] is None:
            row["phase"] = "准备"
        elif not row["pilot"]:
            row["phase"] = "受控试用"
        else:
            last = next(x for x in saved if x["id"] == row["pilot"])
            row["phase"] = (
                "持续使用"
                if last["decision"] == "继续使用" and last["run"] == proof.get("run")
                else "复验与调整"
            )
    return dict(
        items=cover,
        skills=SKILLS,
        backlog=ordered,
        history=candidates,
        coverage={k: sum(int(r["criteria"][k]) for r in cover) for k in cover[0]["criteria"]}
        if cover
        else {},
    )


def screen(db: DB, q: Candidate) -> Data:
    """按本人设定的输入、用途、风险和基线保留选择过程。"""
    cards_by_id = {r["key"]: r for r in cards(db)}
    if (
        q.workflow not in cards_by_id
        or set(q.skills) - set(SKILLS)
        or any(not 1 <= v <= 5 for v in q.skills.values())
    ):
        raise ChangeError("请核对能力和技能等级")
    if (
        q.parent
        and not db.execute(
            """SELECT 1 FROM personal_trials t WHERE id=? AND workflow=?
            AND NOT EXISTS (SELECT 1 FROM personal_trials WHERE parent=t.id)""",
            (q.parent, q.workflow),
        ).fetchone()
    ):
        raise ChangeError("请以当前候选的最新版本为准", 409)
    reasons = [
        k
        for k, v in {
            "每月至少两次": q.monthly >= 2,
            "明确输入": q.inputs,
            "使用目的": q.purpose,
            "本人复核": q.review,
            "测量口径": q.measure,
        }.items()
        if not v
    ]
    gaps = [
        dict(
            skill=k,
            level=q.skills.get(k),
            target=q.target,
            gap=max(0, q.target - q.skills[k]) if k in q.skills else None,
            task="补录自测" if k not in q.skills else "练习并复验",
        )
        for k in SKILLS
        if q.skills.get(k, 0) < q.target
    ]
    initial = not reasons and q.risk <= 3 and bool(cards_by_id[q.workflow]["labels"])
    if q.risk > 3:
        reasons.append("风险较高，优先核验边界")
    if not cards_by_id[q.workflow]["labels"]:
        reasons.append("先完成专项回放适配")
    output = dict(
        inputs=q.model_dump(),
        eligible=not reasons,
        initial=initial,
        priority=round(min(10, q.monthly) * 0.3 + 12 - q.risk - q.effort, 1),
        missing=reasons,
        gaps=gaps,
        baseline=q.manual,
        stage="准备" if reasons or q.manual is None else "试用",
        task="、".join(reasons)
        if reasons
        else "补登记人工耗时"
        if not q.manual
        else "采集本人判据并启动回放",
    )
    tid = trace(
        db,
        "筛选应用",
        dict(workflow=q.workflow, parent=q.parent, initial=initial, missing=reasons),
    )
    cid = db.execute(
        "INSERT INTO personal_trials(parent,workflow,created,actor,payload,trace) VALUES(?,?,?,?,?,?)",
        (q.parent, q.workflow, now(), user(), dumps(output), tid),
    ).lastrowid
    return dict(id=cid, trace=tid, **output)


def portfolio_router(repo: Repository) -> APIRouter:
    """清单、个人建议和导出共享同一套覆盖指标。"""
    import csv
    from io import StringIO

    router = APIRouter()

    @router.post("/pilots/screen")
    def select_case(item: Candidate) -> Data:
        """冻结候选筛选和个人改进建议。"""
        with repo.transaction(write=True) as db:
            return screen(db, item)

    @router.get("/workflows/coverage")
    def coverage() -> Data:
        """卡片明细和总覆盖数。"""
        with repo.transaction() as db:
            return matrix(db)

    @router.get("/roadmap/export")
    def export() -> Response:
        """导出中文表头与本机实测记录；预防表格软件将文本解释为公式。"""
        with repo.transaction() as db:
            data = matrix(db)
            pilots = history(db)
        output = StringIO()
        writer = csv.writer(output)

        def emit(*cells: object) -> None:
            """单元格按文本转义，避免改进计划变成可执行内容。"""
            writer.writerow(
                [
                    "'" + x
                    if isinstance(x, str) and x.lstrip().startswith(("=", "+", "-", "@"))
                    else x
                    for x in cells
                ]
            )

        emit(
            "流程",
            "阶段",
            "优先分",
            "依据编号",
            "原因或待办",
            "节约分钟/月",
            "技能缺口",
            "覆盖缺口",
        )
        for row in data["items"]:
            flow = row["workflow"]
            pilot = next((p for p in pilots if p["workflow"] == flow), {})
            trials = [r for r in data["backlog"] if r["workflow"] == flow] or [{}]
            for trial in trials:
                emit(
                    row["name"],
                    pilot.get("decision", trial.get("stage", "准备")),
                    trial.get("priority", pilot.get("priority")),
                    pilot.get("run"),
                    pilot.get("task", trial.get("task", "登记样本")),
                    pilot.get("minutes_month"),
                    "、".join(g["skill"] for g in trial.get("gaps", [])),
                    "、".join(row["gaps"]),
                )
        return Response(
            output.getvalue().encode("utf-8-sig"),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=roadmap.csv"},
        )

    return router
