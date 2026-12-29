"""本机实测路由，分块登记、构件核对与工单操作共享项目会话。"""

import json
import os
from datetime import date
from typing import Annotated
from uuid import NAMESPACE_URL, uuid4, uuid5

from fastapi import APIRouter, Body, Response

from app.changes.schemas import ChangeError
from app.estimates.repository import fetch
from app.inspections.jobs import depot, launch, original
from app.inspections.schemas import Capture, Decision, Launch, Mapping, Repair, Retest, Upload
from app.inspections.service import entry, ticket
from app.inspections.worker import digest
from app.knowledge.repository import now
from app.knowledge.service import KnowledgeService
from app.progress.store import DB, Data, get, save, user
from app.repository import Repository


def slab_list(repo: Repository, version: int) -> Data:
    """读取可用的原件楼板编号，拒绝文本清单或空模型。"""
    item, path = KnowledgeService(repo).original(version)
    if item.kind != "ifc" or not item.current or not item.ready:
        raise ChangeError("请使用项目资料中已发布且可用的 IFC 版本", 409)
    try:
        import ifcopenshell
        import ifcopenshell.util.unit

        model = ifcopenshell.file.from_string(path.read_text(encoding="utf-8-sig"))
        rows = [
            dict(guid=v.GlobalId, name=v.Name or v.GlobalId) for v in model.by_type("IfcSlab")
        ]
        scale = ifcopenshell.util.unit.calculate_unit_scale(model)
    except ImportError as exc:
        raise ChangeError("未安装 IFC 几何解析器", 503) from exc
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        raise ChangeError("无法解析楼板或模型单位") from exc
    if not rows or len({v["guid"] for v in rows}) != len(rows):
        raise ChangeError("无可用楼板或楼板编号重复")
    return dict(
        version_id=version,
        model_hash=item.sha256,
        updated=item.updated_at.isoformat(),
        revision=item.revision,
        slabs=rows,
        scale=scale,
    )


def upload_row(db: DB, token: str) -> Data:
    """块序号和本人身份均由数据库核对。"""
    row = db.execute(
        "SELECT * FROM scan_uploads WHERE token=? AND author=?", (token, user())
    ).fetchone()
    if not row:
        raise ChangeError("上传会话不存在", 404)
    return dict(row)


def report(db: DB, repo: Repository, key: int) -> Data:
    """还原当时的实测记录，单独标明当前有效性。"""
    row = get(db, key, "run")
    task = dict(db.execute("SELECT * FROM scan_jobs WHERE id=?", (key,)).fetchone())
    output = task.pop("output")
    try:
        original(db, repo, row["data"]["mapping"])
        valid = (depot(repo) / row["data"]["capture"]["digest"]).is_file()
    except ChangeError:
        valid = False
    return dict(
        **row,
        **{k: v for k, v in task.items() if k != "id"},
        valid=valid,
        result=json.loads(output) if output else None,
    )


def field_router(repo: Repository) -> APIRouter:
    """大文件只在项目目录中暂存，上传完成后以内容摘要命名。"""
    router = APIRouter(prefix="/field", tags=["楼板实测与整改"])

    @router.get("/slabs/{version}")
    def slabs(version: int) -> Data:
        """浏览可用于映射的构件。"""
        return slab_list(repo, version)

    @router.post("/mappings", status_code=201)
    def mappings(request: Mapping) -> Data:
        """允许多对多映射，无关联的楼板列入待匹配范围。"""
        details = slab_list(repo, request.version_id)
        available = {r["guid"] for r in details.pop("slabs")}
        bound = {item.guid for item in request.links}
        if not bound <= available or len({x.model_dump_json() for x in request.links}) != len(
            request.links
        ):
            raise ChangeError("存在未知构件或重复关联")
        with repo.transaction(write=True) as db:
            original(db, repo, details)
            for row in request.links:
                if row.package_id:
                    fetch(db, row.package_id, "package")
                if (
                    row.change_id
                    and not db.execute(
                        "SELECT 1 FROM change_requests WHERE id=?", (row.change_id,)
                    ).fetchone()
                ):
                    raise ChangeError("设计变更不存在")
            info = dict(
                **details,
                links=request.model_dump()["links"],
                unmatched=sorted(available - bound),
            )
            return dict(
                id=save(db, "mapping", f"模型 #{request.version_id} · {len(bound)} 块", info),
                **info,
            )

    @router.post("/captures/uploads", status_code=201)
    def begin(request: Upload) -> Data:
        """初始化独立上传记录。"""
        key = uuid4().hex
        depot(repo).mkdir(exist_ok=True, parents=True)
        with repo.transaction(write=True) as db:
            db.execute(
                "INSERT INTO scan_uploads VALUES(?,?,?,0,?,NULL)",
                (key, user(), now(), request.total),
            )
        return dict(token=key, offset=0)

    @router.get("/captures/uploads/{token}")
    def offset(token: str) -> Data:
        """返回已经提交的偏移量。"""
        with repo.transaction() as db:
            row = upload_row(db, token)
            return {"offset": row["bytes"], "total": row["total"], "digest": row["digest"]}

    @router.put("/captures/uploads/{token}")
    def upload(
        token: str,
        offset: int,
        block: Annotated[
            bytes,
            Body(
                media_type="application/octet-stream", min_length=1, max_length=4 * 1024 * 1024
            ),
        ],
    ) -> Data:
        """串行校验偏移；中断后从已提交位置重写未入库的最后一块。"""
        with repo.transaction(write=True) as db:
            row = upload_row(db, token)
            end = offset + len(block)
            if row["bytes"] != offset or end > row["total"] or row["digest"]:
                raise ChangeError(f"请从已保存位置 {row['bytes']} 字节续传", 409)
            path = depot(repo) / (token + ".part")
            with path.open("r+b" if path.exists() else "w+b") as f:
                if f.seek(0, 2) < offset:
                    raise ChangeError("暂存内容缺失，请重新上传")
                f.seek(offset)
                f.write(block)
                f.truncate()
                f.flush()
                os.fsync(f.fileno())
            code = None
            if end == row["total"]:
                with path.open("rb") as stream:
                    if stream.readline(16).strip() != b"ply":
                        raise ChangeError("请上传有效 PLY")
                code = digest(path)
                final = depot(repo) / code
                if not final.exists():
                    os.link(path, final)
            db.execute(
                "UPDATE scan_uploads SET bytes=?,digest=? WHERE token=?", (end, code, token)
            )
        if code:
            path.unlink(missing_ok=True)
        return dict(offset=end, digest=code)

    @router.post("/captures", status_code=201)
    def register(meta: Capture) -> Data:
        """固定采集元数据，校验采集时点。"""
        if meta.collected > date.today():
            raise ChangeError("采集日期不能晚于今天")
        with repo.transaction(write=True) as db:
            row = upload_row(db, meta.token)
            if not row["digest"]:
                raise ChangeError("点云尚未上传完成", 409)
            data = dict(
                **meta.model_dump(mode="json", exclude={"token"}),
                digest=row["digest"],
                size=row["total"],
            )
            previous = db.execute(
                "SELECT id FROM field_records WHERE token=?", ("upload:" + meta.token,)
            ).fetchone()
            if previous and get(db, previous[0], "capture")["data"] != data:
                raise ChangeError("采集信息已冻结，不可覆盖", 409)
            return dict(
                id=save(db, "capture", meta.name, data, token="upload:" + meta.token),
                digest=row["digest"],
            )

    @router.post("/runs", status_code=202)
    def start(request: Launch) -> Data:
        """入队后立即返回任务编号。"""
        with repo.transaction(write=True) as db:
            return {"id": launch(db, repo, request)}

    @router.get("/runs")
    def runs() -> list[Data]:
        """任务历史按编号倒序。"""
        with repo.transaction() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,status,message,attempt FROM scan_jobs ORDER BY id DESC"
                )
            ]

    @router.get("/runs/{key}")
    def result(key: int, summary: bool = False) -> Data:
        """回读冻结证据和几何结果。"""
        with repo.transaction() as db:
            record = report(db, repo, key)
            if summary and record["result"]:
                items = record["result"].pop("elements")
                record["result"]["counts"] = {
                    state: sum(r["status"] == state for r in items)
                    for state in ("within", "insufficient", "breach")
                }
            return record

    @router.get("/runs/{key}/events")
    def events(key: int, after: int = 0) -> list[Data]:
        """增量读取事件记录。"""
        with repo.transaction() as db:
            get(db, key, "run")
            return [
                dict(e)
                for e in db.execute(
                    "SELECT * FROM scan_events WHERE job=? AND id>? ORDER BY id", (key, after)
                )
            ]

    @router.get("/runs/{key}/elements")
    def elements(
        key: int,
        offset: int = 0,
        limit: int = 50,
        zone: str = "",
        guid: str = "",
        status: str = "",
    ) -> Data:
        """按区域和结果过滤后再分页。"""
        if offset < 0 or not 1 <= limit <= 200:
            raise ChangeError("请核对起点和分页大小")
        with repo.transaction() as db:
            run = report(db, repo, key)
            links = run["data"]["mapping"]["links"]
            ids = {v["guid"] for v in links if not zone or v["zone_id"] == zone}
            rows = [
                row
                for row in (run["result"] or {}).get("elements", [])
                if row["guid"] in ids
                and (not status or row["status"] == status)
                and (not guid or row["guid"] == guid)
            ]
            return dict(total=len(rows), items=rows[offset : offset + limit])

    @router.get("/issues")
    def issues() -> list[Data]:
        """列出草稿及已生成的本地工单，编号稳定。"""
        with repo.transaction() as db:
            return [
                ticket(db, r[0])
                for r in db.execute(
                    "SELECT id FROM field_records WHERE kind='issue' ORDER BY id DESC"
                )
            ]

    @router.get("/issues/{key}")
    def detail(key: int) -> Data:
        """回看问题的实测证据及复查轨迹。"""
        with repo.transaction() as db:
            return ticket(db, key)

    @router.post("/issues/{key}/review")
    def review(key: int, decision: Decision) -> Data:
        """本人确认、驳回或要求补扫。"""
        with repo.transaction(write=True) as db:
            return entry(db, repo, key, decision, decision.action)

    @router.post("/tickets/{key}/repairs")
    def repair(key: int, request: Repair) -> Data:
        """登记措施及完成依据。"""
        with repo.transaction(write=True) as db:
            return entry(db, repo, key, request, "repair")

    @router.post("/tickets/{key}/recheck")
    def recheck(key: int, request: Retest) -> Data:
        """引用同范围的后续实测。"""
        with repo.transaction(write=True) as db:
            return entry(db, repo, key, request, "recheck")

    @router.post("/tickets/{key}/close")
    def close(key: int, request: Retest) -> Data:
        """关闭在数据库写锁内重新核对证据。"""
        with repo.transaction(write=True) as db:
            return entry(db, repo, key, request, "close")

    @router.get("/issues/{key}/export")
    def export(key: int) -> Response:
        """导出具有构件定位、相机和偏差依据的协同问题，不向外部平台下发。"""
        with repo.transaction() as db:
            item = ticket(db, key)
            job = get(db, item["run_id"], "run")
            data = {
                "topic_guid": str(
                    uuid5(
                        NAMESPACE_URL,
                        job["data"]["capture"]["digest"] + item["guid"] + str(key),
                    )
                ),
                "type": "楼板偏差",
                "topic": item,
                "components": [item["guid"]],
                "view": item["view"],
                "capture": job["data"]["capture"],
                "rules": job["data"]["rules"],
                "model": job["data"]["mapping"],
            }
        return Response(
            json.dumps(data, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="topic-{key}.json"'},
        )

    return router
