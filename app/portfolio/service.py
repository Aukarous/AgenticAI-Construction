"""将实际样本、人工投入和使用边界关联到同一工作流。"""

import json

from pydantic import Field, PositiveInt

from app.agents.registry import SPECIALISTS
from app.changes.schemas import ChangeError
from app.evaluation.replay import LABELS, TITLES
from app.evaluation.store import Input, detail, dumps, summary, trace
from app.knowledge.repository import now
from app.progress.store import DB, Data, user

SOURCES = {
    "planning": (
        "规划风险",
        "资料版本、页码、原文",
        "核对指标、方向和单位",
        "不能发布未经核实的条款",
    ),
    "design": (
        "规划风险",
        "任务书、场地、约束、候选方向",
        "按依据筛选、复算面积与清单",
        "不代选最终方案",
    ),
    "equipment": ("设施运维", "设备版本、采样窗口、手册", "核对运行信号与缺项", "不实际派工"),
    "manufacturing": (
        "进度与质量",
        "批次、分层实测、温度记录",
        "检查趋势、冲突与成熟度",
        "不下发设备指令",
    ),
}


SOURCES.update(
    dict(
        bim=(
            "工程审查",
            "已完成的模型及规则快照",
            "逐构件核对规则和缺失依据",
            "不替代正式签认",
        ),
        carbon=(
            "材料碳核算",
            "材料量、因子及基准边界",
            "比较排放、单位和因子依据",
            "边界不一致不比较",
        ),
        cost=("工程造价", "清单、单价和基准", "复核清单行、暂列及量价差", "缺项不报完整总额"),
        procurement=(
            "采购评估",
            "采购包、基准和同批报价",
            "重算准入、评分和并列名次",
            "只供比选，不授标",
        ),
    )
)


class Pilot(Input):
    """同一组样本按每件耗时比较，阈值由个人调整。"""

    workflow: str
    run: PositiveInt
    monthly: int = Field(ge=1, le=100000)
    manual: float | None = Field(default=None, gt=0, le=100000)
    review: float = Field(gt=0, le=100000)
    risk_ok: bool
    minimum: int = Field(default=20, ge=1, le=100)
    pass_rate: float = Field(default=90, gt=0, le=100)
    savings: float = Field(default=20, ge=0, le=100)
    effort: int = Field(default=3, ge=1, le=5)
    risk: int = Field(default=3, ge=1, le=5)
    note: str = Field(default="", max_length=400)


def cards(db: DB) -> list[Data]:
    """合并现有专业声明与可直接复算的独立计算服务。"""
    rows = []
    for kind, title in TITLES.items():
        path, inputs, action, boundary = SOURCES[kind]
        latest = db.execute(
            """SELECT run FROM evaluation_results r JOIN evaluation_cases c
            ON c.id=r.sample JOIN evaluation_runs j ON j.id=r.run
            WHERE c.workflow=? AND j.status='done' ORDER BY run DESC LIMIT 1""",
            (kind,),
        ).fetchone()
        last = {}
        if latest:
            job = detail(db, latest[0])
            selected = [v for v in job["results"] if v["workflow"] == kind]
            last = dict(
                run=latest[0],
                trace=job["trace"],
                **summary(selected),
                failures=[r["sample"] for r in selected if r["problem"] or r["delta"]],
            )
        count = db.execute(
            "SELECT count(DISTINCT digest) FROM evaluation_cases WHERE workflow=?", (kind,)
        ).fetchone()[0]
        rows.append(
            dict(
                key=kind,
                name=title,
                entry=path,
                inputs=inputs,
                action=action,
                boundary=boundary,
                evidence="业务编号、冻结输入、人工预期与计算差异",
                labels=LABELS[kind],
                cases=count,
                last=last,
                check="复算和个人标注对照",
                role="本人",
            )
        )
    for key, agent in SPECIALISTS.items():
        rows.append(
            dict(
                key="agent-" + key,
                name=agent.name,
                entry="设计变更",
                inputs="申请快照及专业资料",
                action=agent.capability,
                boundary="仅返回专业意见，不能写入项目决定",
                evidence=agent.tool,
                labels=[],
                cases=0,
                last={},
                check="依据与风险记录",
                role=agent.role,
            )
        )
    return rows


def assess(db: DB, p: Pilot) -> Data:
    """样本不足、无基准或关键误放均保留理由，不能被平均成绩掩盖。"""
    run = detail(db, p.run)
    cases = [x for x in run["results"] if x["workflow"] == p.workflow]
    if not cases or run["status"] != "done":
        raise ChangeError("请选择该流程已完成的评测")
    stats = summary(cases)
    benefit = round(100 * (1 - p.review / p.manual), 3) if p.manual else None
    if (
        not p.risk_ok
        or stats["critical"]
        or any(
            d["field"].startswith(
                (
                    "sources",
                    "terms",
                    "checks",
                    "shortlist",
                    "ranking",
                    "objects",
                    "suppliers",
                    "findings",
                )
            )
            for row in cases
            for d in row["delta"]
        )
    ):
        choice, why, task = "停用", "风险不可接受或存在关键误放", "排查误放样本并重新验证边界"
    elif benefit is None:
        choice, why, task = "补测", "缺少基线", "补录人工单件用时"
    elif stats["errors"] or len(cases) < p.minimum:
        choice, why, task = "补测", "发生执行失败或样本量不足", "补足独立样本并重新回放"
    elif benefit <= 0:
        choice, why, task = "停用", "复核未节省时间", "复查人工基线和操作步骤"
    elif stats["rate"] * 100 < p.pass_rate or benefit < p.savings:
        choice, why, task = "调整", "通过率或节时比例未达目标", "定位差异并调整流程"
    else:
        choice, why, task = "继续使用", "样本、风险、通过率及节时达标", "保留抽检并持续观察"
    return dict(
        decision=choice,
        reason=why,
        task=task,
        summary=stats,
        reduction=benefit,
        minutes_month=round((p.manual - p.review) * p.monthly, 2) if p.manual else None,
        priority=round(min(10, p.monthly) * 0.3 + 12 - p.risk - p.effort, 1),
        trace_run=run["trace"],
        failures=[x["sample"] for x in cases if x["delta"] or x["problem"]],
    )


def history(db: DB) -> list[Data]:
    """历史评估永久可读，路线图只选每个试点的最新建议。"""
    return [
        dict(**dict(r), **json.loads(r["payload"]))
        for r in db.execute("SELECT * FROM pilot_reviews ORDER BY id DESC")
    ]


def record(db: DB, p: Pilot, parent: int | None = None) -> Data:
    """再次测量采用新版本，并绑定对应评测报告。"""
    if p.workflow not in TITLES:
        raise ChangeError("尚无该流程的回放适配器")
    if (
        parent
        and not db.execute(
            """SELECT 1 FROM pilot_reviews WHERE id=? AND workflow=?
        AND NOT EXISTS(SELECT 1 FROM pilot_reviews WHERE parent=?)""",
            (parent, p.workflow, parent),
        ).fetchone()
    ):
        raise ChangeError("请从同一工作流最新试点修订", 409)
    output = assess(db, p)
    tid = trace(
        db,
        "个人试点",
        dict(run=p.run, workflow=p.workflow, decision=output["decision"], parent=parent),
    )
    data = dict(inputs=p.model_dump(), **output)
    cur = db.execute(
        """INSERT INTO pilot_reviews(workflow,run,parent,created,author,payload,trace)
                     VALUES(?,?,?,?,?,?,?)""",
        (p.workflow, p.run, parent, now(), user(), dumps(data), tid),
    )
    return dict(id=cur.lastrowid, trace=tid, **data)
