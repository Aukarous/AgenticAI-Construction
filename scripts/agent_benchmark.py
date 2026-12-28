"""六专业离线基准 v1，测量预热后单次专业调用耗时和固定案例通过数。"""

from datetime import date
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from app.agents.registry import SPECIALISTS
from app.changes.schemas import Change, Context, Finding, Inputs, Supplier
from app.schemas import Issue
from app.workflows.design_change import execute
from app.workflows.review import compare


def _sample(complete: bool) -> Context:
    """构造完整和缺证两组虚构申请，避免访问项目库或远程模型。"""
    day = date(2026, 12, 20)
    inputs = Inputs(
        area=200,
        price_a=300,
        price_b=315,
        rate_confirmed=True,
        cost_source="清单 A",
        carbon_a=20,
        carbon_b=12,
        carbon_scope="原料与生产",
        epd_confirmed=True,
        life_a=30,
        life_b=40,
        base_weeks=8,
        suppliers=[Supplier(name="供方甲", weeks=9, confirmed=True)],
        planning_ref="P-01",
        planning_note="颜色变化",
        planning_confirmed=True,
        operations_note="保留检修口",
        requires_fm_review=False,
    )
    issue = Issue(
        issue_id="I-01",
        description="净空冲突",
        discipline="建筑",
        zone="入口",
        raised_date=day,
        due_date=day,
        status="Open",
    )
    change = Change(
        title="入口换材",
        zone="入口",
        requested_by="评测员",
        option_a="铝板",
        option_b="复合板",
        inputs=inputs if complete else Inputs(),
    )
    return Context(
        change_id=1,
        revision=1,
        as_of=day,
        change=change,
        agents=list(SPECIALISTS),
        parallel=False,
        use_model=False,
        issues=[issue] if complete else [],
        documents=[],
    )


def _check(key: str, result: Finding) -> bool:
    """按固定预期核验各专业的独立计算结果或依据。"""
    match key:
        case "bim":
            return result.metrics.get("open") == 1 and "问题 I-01" in result.sources
        case "cost":
            return (
                result.metrics.get("delta") == "3000.00"
                and result.metrics.get("percent") == "5.0"
            )
        case "sustainability":
            return result.metrics.get("total_kg") == "-1600" and result.position == "support"
        case "procurement":
            return result.metrics.get("count") == 1 and "供方甲 交期长于基准" in result.risks
        case "planning_risk":
            return "P-01" in result.sources and "颜色变化" in result.finding
        case "operations":
            return result.finding == "保留检修口" and result.confidence == "High"
        case _:
            raise ValueError(f"缺少专业评测样本：{key}")


def benchmark() -> list[dict[str, str | int | float]]:
    """每专业核验两例，交替计时 200 次，仅统计本地 run 的毫秒耗时。"""
    cases = (_sample(True), _sample(False))
    rows: list[dict[str, str | int | float]] = []
    for key, cls in SPECIALISTS.items():
        agent = cls()
        full, empty = (agent.run(case) for case in cases)
        # 独立核对复核路由，防止缺证场景仅调整文本而漏掉人工复核。
        assessment = compare([empty], high_risk=False)
        checks = (
            not full.missing and full.confidence != "Low" and _check(key, full),
            bool(empty.missing)
            and empty.confidence == "Low"
            and assessment.route == "human_review",
        )
        timings: list[float] = []
        for _ in range(100):
            for case in cases:
                start = perf_counter_ns()
                agent.run(case)
                timings.append((perf_counter_ns() - start) / 1_000_000)
        rows.append(
            {
                "name": agent.name,
                "passed": sum(checks),
                "total": len(checks),
                "p50_ms": round(median(timings), 6),
                "p95_ms": round(quantiles(timings, n=100, method="inclusive")[94], 6),
            }
        )
    return rows


def benchmark_tasks() -> dict[str, int | float]:
    """实跑四批冻结输入，在进入人工签署前核对六个节点的结果。

    同一专业在不同批次分别计数。某个批次提前失败时，尚未交付的专业仍计入分母。
    """
    planned = completed = 0
    with TemporaryDirectory() as temp:
        for complete in (True, False):
            for parallel in (True, False):
                context = _sample(complete).model_copy(update={"parallel": parallel})
                planned += len(context.agents)
                seen: set[str] = set()

                def record(key: str, finding: Finding) -> None:
                    """仅在专业名与计划一致时计入成功数，重复回调去重。"""
                    if key in context.agents and finding.agent == SPECIALISTS[key].name:
                        seen.add(key)

                execute(
                    Path(temp) / "runs.db",
                    f"case-{complete}-{parallel}",
                    context,
                    record,
                    lambda assessment: assessment,
                )
                completed += len(seen)
    return {
        "离线计划数": planned,
        "离线完成数": completed,
        "离线成功率": round(100 * completed / planned, 2),
    }
