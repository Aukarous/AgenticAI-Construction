"""变更协作接口与可回放的服务器事件。"""

import time
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Header, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from app.agents.registry import SPECIALISTS
from app.changes.repository import events
from app.changes.schemas import (
    Assessment,
    Change,
    ChangeError,
    Decision,
    Detail,
    Entry,
    Finding,
    Inputs,
    Launch,
    Parameters,
    Reference,
    Run,
    Supplier,
)
from app.changes.service import ChangeService
from app.tools.workbook import MAX_BYTES, read_tables


def change_router(service: ChangeService) -> APIRouter:
    """把协作入口挂载到同源 API，专业列表来自后端白名单。"""
    store = service.store
    router = APIRouter(tags=["设计变更协同审查"])

    @router.get("/agents")
    def agents() -> list[dict[str, str | bool]]:
        """公开范围说明，工作台用相同的注册表生成卡片和选择框。"""
        return [
            {
                "key": k,
                "name": a.name,
                "role": a.role,
                "capability": a.capability,
                "tool": a.tool,
                "available": True,
            }
            for k, a in SPECIALISTS.items()
        ]

    @router.get("/changes")
    def listing() -> list[dict[str, object]]:
        """列出全部真实协作任务。"""
        return store.list_changes()

    @router.post("/changes", status_code=201)
    def create(change: Change) -> Detail:
        """创建可反复编辑的申请。"""
        return store.save(change)

    @router.get("/changes/{change_id}")
    def detail(change_id: int) -> Detail:
        """查询输入、当前批次和历史索引。"""
        return store.get(change_id)

    @router.patch("/changes/{change_id}")
    def edit(change_id: int, fields: dict[str, object], revision: int | None = None) -> Detail:
        """合并后校验完整对象，避免通过部分更新覆盖只读状态。"""
        item = store.get(change_id)
        try:
            value = Change.model_validate({**item.change.model_dump(), **fields})
        except ValidationError as exc:
            raise ChangeError("请核对变更方案、字段及专业参数") from exc
        return store.save(value, change_id, revision if revision is not None else item.revision)

    @router.post("/changes/{change_id}/inputs")
    def inputs(change_id: int, data: Inputs, revision: int | None = None) -> Detail:
        """以校验完成的专业数据替换草稿参数。"""
        return edit(change_id, {"inputs": data.model_dump()}, revision)

    @router.post("/changes/parse-inputs")
    def parse_inputs(file: Annotated[UploadFile, File()]) -> Inputs:
        """解析专业参数供用户预览，确认保存前不修改业务记录。"""
        data = file.file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ChangeError("专业参数文件不能超过 2 MiB", 413)
        try:
            if (file.filename or "").lower().endswith(".json"):
                return Inputs.model_validate_json(data)
            tables = read_tables(data, {"inputs": Parameters, "suppliers": Supplier})
            if len(tables.get("inputs", [])) != 1:
                raise ChangeError("inputs 表必须包含一行专业参数")
            return Inputs.model_validate(
                {**tables["inputs"][0], "suppliers": tables.get("suppliers", [])}
            )
        except ValidationError as exc:
            raise ChangeError("专业参数格式错误，请核对字段名、数据类型和范围") from exc

    @router.post("/changes/{change_id}/documents")
    def attach(change_id: int, refs: list[Reference], revision: int | None = None) -> Detail:
        """以人工选定的完整清单替换资料关联。"""
        return edit(change_id, {"documents": [r.model_dump() for r in refs]}, revision)

    @router.post("/changes/{change_id}/runs", status_code=202)
    def launch(change_id: int, options: Launch, tasks: BackgroundTasks) -> Run:
        """先提交批次与快照，再调度后台执行。"""
        run = store.start(change_id, options)
        tasks.add_task(service.process, run.id)
        return run

    @router.post("/runs/{run_id}/summary")
    def resume_summary(run_id: str) -> Assessment:
        """按未签署的分析快照重试摘要，不能改变风险计算和复核分流。"""
        from app.changes.repository import log
        from app.governance.gate import bind

        run = store.run(run_id)
        if (
            not run.assessment
            or run.status not in {"ready", "pending"}
            or not run.context.use_model
        ):
            raise ChangeError("仅可继续待复核批次的模型整理", 409)
        bind(
            "设计变更",
            [doc.version_id for doc in run.context.documents],
            run.context.model_dump_json(exclude={"as_of"}),
        )
        updated = service.summarize(run.assessment)
        with store.project.transaction(write=True) as db:
            if not db.execute(
                "UPDATE workflow_runs SET assessment=? WHERE id=? AND status=?",
                (updated.model_dump_json(), run_id, run.status),
            ).rowcount:
                raise ChangeError("申请已被处理", 409)
            log(db, run_id, "summary", "模型整理", updated.wording)
        return updated

    @router.get("/runs/{run_id}")
    @router.get("/runs/{run_id}/report")
    def report(run_id: str) -> Run:
        """同一响应中返回快照、报告及签署结果。"""
        return store.run(run_id)

    @router.get("/runs/{run_id}/findings")
    def findings(run_id: str) -> dict[str, Finding]:
        """实时查看已完成专业。"""
        return store.run(run_id).findings

    @router.get("/runs/{run_id}/conflicts")
    def conflicts(run_id: str) -> dict[str, list[str]]:
        """独立查询分歧、缺证和转审原因。"""
        result = store.run(run_id).assessment
        if not result:
            raise ChangeError("审查尚未完成", 409)
        return {
            "conflicts": result.conflicts,
            "missing_evidence": result.missing_evidence,
            "reasons": result.reasons,
        }

    @router.get("/runs/{run_id}/audit")
    def audit(run_id: str) -> list[Entry]:
        """查看整个执行轨迹。"""
        return store.run(run_id).audit

    @router.post("/runs/{run_id}/review")
    def review(run_id: str, decision: Decision) -> Run:
        """仅签署当前批次，不执行工程变更、采购或关闭问题。"""
        service.review(run_id, decision)
        return store.run(run_id)

    @router.get("/runs/{run_id}/events")
    def stream(
        run_id: str,
        after: Annotated[int, Query(ge=0)] = 0,
        last_event_id: Annotated[int | None, Header(ge=0)] = None,
    ) -> StreamingResponse:
        """断线按事件编号补发，暂停、失败或完成时主动结束连接。"""
        store.run(run_id)

        def generate() -> Iterator[str]:
            """每次读取后立即释放事务，允许分析结果持续写入。"""
            cursor = max(after, last_event_id or 0)
            while True:
                with store.project.transaction() as db:
                    batch = events(db, run_id, cursor)
                    status = db.execute(
                        "SELECT status FROM workflow_runs WHERE id=?", (run_id,)
                    ).fetchone()[0]
                for entry in batch:
                    cursor = entry.id
                    yield f"id: {cursor}\ndata: {entry.model_dump_json()}\n\n"
                if status not in ("running", "reviewing"):
                    yield f"event: settled\ndata: {status}\n\n"
                    return
                time.sleep(0.35)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
