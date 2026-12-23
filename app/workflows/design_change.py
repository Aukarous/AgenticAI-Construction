"""编排一次变更审查。持久化内容仅含序列化结果，运行时重建只读上下文。"""

import operator
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Annotated, Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from typing_extensions import TypedDict

from app.agents.base import Specialist
from app.agents.registry import SPECIALISTS, Registry
from app.changes.schemas import Assessment, Context, Decision, Finding
from app.workflows.review import compare


class State(TypedDict, total=False):
    """每个并行节点只写自己的键，防止同一步的更新彼此覆盖。"""

    revision: int
    findings: Annotated[dict[str, dict[str, Any]], operator.or_]
    assessment: dict[str, Any]
    decision: dict[str, Any]


def build_graph(
    context: Context,
    saver: SqliteSaver,
    summarize: Callable[[Assessment], Assessment],
    registry: Registry = SPECIALISTS,
) -> CompiledStateGraph:
    """按申请选定的专业动态构图，汇合后分流到两种人工签署路径。"""
    graph = StateGraph(State)

    def specialist(agent: Specialist) -> Callable[[State], State]:
        """为节点绑定独立的专业实例。"""

        def run(state: State) -> State:
            """仅返回增量，由编排器合并。"""
            result = agent.run(context)
            return {"findings": {agent.key: result.model_dump(mode="json")}}

        return run

    def evaluate(state: State) -> State:
        """按注册顺序生成可重现的权衡摘要。"""
        ordered = [Finding.model_validate(state["findings"][k]) for k in context.agents]
        result = summarize(compare(ordered, context.change.high_risk))
        return {"assessment": result.model_dump(mode="json")}

    def sign(state: State) -> State:
        """暂停操作放在写入前，恢复时不重复执行专业分析。"""
        decision = Decision.model_validate(interrupt({"route": state["assessment"]["route"]}))
        return {"decision": decision.model_dump(mode="json")}

    graph.add_node("compare", evaluate)
    graph.add_node("human_review", sign)
    graph.add_node("prepare_summary", sign)
    previous = START
    for key in context.agents:
        graph.add_node(key, specialist(registry[key]()))
        graph.add_edge(START if context.parallel else previous, key)
        previous = key
    graph.add_edge(context.agents if context.parallel else previous, "compare")
    graph.add_conditional_edges(
        "compare",
        lambda state: state["assessment"]["route"],
        {"human_review": "human_review", "prepare_summary": "prepare_summary"},
    )
    for key in ("human_review", "prepare_summary"):
        graph.add_edge(key, END)
    return graph.compile(checkpointer=saver)


def execute(
    path: Path,
    run_id: str,
    context: Context,
    progress: Callable[[str, Finding], None],
    summarize: Callable[[Assessment], Assessment],
    decision: Decision | None = None,
    registry: Registry = SPECIALISTS,
) -> State:
    """在独立检查点库执行或恢复指定批次，拒绝在缺少检查点时直接签署。"""
    config = {"configurable": {"thread_id": run_id}}
    # 关闭外部链路追踪，避免环境中已有的跟踪配置上传项目快照。
    with (
        tracing_context(enabled=False),
        closing(sqlite3.connect(path, timeout=20, check_same_thread=False)) as db,
    ):
        graph = build_graph(context, SqliteSaver(db), summarize, registry)
        saved = graph.get_state(config)
        if decision is not None:
            if saved.values.get("decision") == decision.model_dump(mode="json"):
                return saved.values
            if saved.next not in (("human_review",), ("prepare_summary",)):
                raise RuntimeError("缺少待签署的工作流检查点")
            return graph.invoke(Command(resume=decision.model_dump(mode="json")), config)
        # 重启后若已在签署节点，只需将之前的结果补写到业务库。
        if saved.next not in (("human_review",), ("prepare_summary",)):
            initial = None if saved.values else {"revision": context.revision}
            for update in graph.stream(
                initial, config, stream_mode="updates", durability="sync"
            ):
                for key, delta in update.items():
                    if key in context.agents and delta:
                        progress(key, Finding.model_validate(delta["findings"][key]))
        state = graph.get_state(config)
        if state.next not in (("human_review",), ("prepare_summary",)):
            raise RuntimeError("工作流未进入签署节点")
        return state.values
