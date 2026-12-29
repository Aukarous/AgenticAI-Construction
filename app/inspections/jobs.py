"""持久化几何队列。服务只读原件，在子进程中构建几何索引，完成后原子写入结论。"""

import asyncio
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from app.changes.schemas import ChangeError
from app.inspections.schemas import Launch
from app.knowledge.repository import get_version, now
from app.knowledge.service import KnowledgeService
from app.progress.store import DB, Data, get, save
from app.repository import Repository


def depot(repo: Repository) -> Path:
    """扫描文件按项目数据库隔离，目录名完全由服务端决定。"""
    db = repo.settings.database
    return db.parent / "captures" / db.name


def original(db: DB, repo: Repository, mapping: Data) -> Path:
    """同版 IFC 须仍在用并且原件和登记版本一致。"""
    from app.knowledge.schemas import LibraryError

    try:
        version = get_version(db, mapping["version_id"])
    except LibraryError as exc:
        raise ChangeError("原模型版本不存在", 409) from exc
    if (
        not version.current
        or not version.ready
        or version.kind != "ifc"
        or version.sha256 != mapping["model_hash"]
        or version.updated_at.isoformat() != mapping["updated"]
    ):
        raise ChangeError("楼板模型已换版或依据已失效，请重新关联", 409)
    path = KnowledgeService(repo).root / version.sha256
    if not path.is_file():
        raise ChangeError("模型原件已丢失，请恢复版本", 409)
    return path


def event(db: DB, key: int, detail: str) -> None:
    """记录持久时间线，可在刷新后继续查询。"""
    db.execute(
        "INSERT INTO scan_events(job,created,detail) VALUES(?,?,?)", (key, now(), detail)
    )


def launch(db: DB, repo: Repository, request: Launch) -> int:
    """锁定映射、规则和证据摘要，双击或重复上传同一证据不会重复建单。"""
    metadata = request.model_dump(mode="json")
    mapping = get(db, request.mapping_id, "mapping")["data"]
    capture = get(db, request.capture_id, "capture")["data"]
    rules = metadata["rules"]
    original(db, repo, mapping)
    if not capture["aligned"] or capture["rms"] > rules["max_rms"] or capture["tier"] != 1:
        raise ChangeError("仅支持一级已配准实测，配准误差须满足项目限值")
    if any(capture[k] != rules[k] for k in ("system", "unit")):
        raise ChangeError("点云单位或坐标系与核算要求不符")
    if request.parent:
        previous = db.execute(
            "SELECT 1 FROM scan_jobs WHERE id=? AND status='done'", (request.parent,)
        ).fetchone()
        if not previous:
            raise ChangeError("原实测任务尚未完成", 409)
        prior = get(db, request.parent, "run")["data"]
        if prior["mapping_id"] != request.mapping_id or prior["rules"] != rules:
            raise ChangeError("复测必须保持原映射和规则")
        if prior["parent"]:
            raise ChangeError("请从最初的实测任务关联复测")
        reused = db.execute(
            """SELECT 1 FROM field_records WHERE (id=? OR parent=?)
            AND json_extract(payload,'$.capture.digest')=? AND kind='run'""",
            (request.parent, request.parent, capture["digest"]),
        ).fetchone()
        if (
            capture["digest"] == prior["capture"]["digest"]
            or capture["collected"] < prior["capture"]["collected"]
        ):
            raise ChangeError("请提供较新的独立扫描依据")
    guids = sorted({link["guid"] for link in mapping["links"]})
    # 上传流水号和采集别名不改变实测事实。
    identity = [
        mapping["version_id"],
        mapping["updated"],
        mapping["model_hash"],
        mapping["links"],
        capture["digest"],
        capture["unit"],
        rules,
        request.parent,
        "1.0",
    ]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    old = db.execute("SELECT id,status FROM scan_jobs WHERE digest=?", (digest,)).fetchone()
    if request.parent and reused and not old:
        raise ChangeError("复测依据已经使用，请上传独立点云", 409)
    if old:
        if old["status"] == "failed":
            db.execute(
                "UPDATE scan_jobs SET status='queued',message='重新排队' WHERE id=?",
                (old["id"],),
            )
            event(db, old["id"], "重新排队")
        return old["id"]
    job = dict(
        **metadata,
        mapping=mapping,
        capture=capture,
        guids=guids,
        unit=capture["unit"],
        rule_version="1.0",
    )
    key = save(db, "run", capture["name"], job, request.parent)
    db.execute(
        "INSERT INTO scan_jobs(id,digest,status,message) VALUES(?,?,'queued','等待计算')",
        (key, digest),
    )
    event(db, key, "已冻结模型、扫描和规则")
    return key


def claim(repo: Repository) -> Data | None:
    """无工作时只读。有任务时通过条件写入抢占，过期结果按执行轮次丢弃。"""
    with repo.transaction() as db:
        row = db.execute(
            "SELECT id FROM scan_jobs WHERE status='queued' ORDER BY id LIMIT 1"
        ).fetchone()
    if not row:
        return None
    key = row[0]
    with repo.transaction(write=True) as db:
        if not db.execute(
            """UPDATE scan_jobs SET status='running',attempt=attempt+1,message='构建几何索引'
             WHERE id=? AND status='queued'""",
            (key,),
        ).rowcount:
            return None
        event(db, key, "校验原件及提取楼板")
        item = get(db, key, "run")
        item["attempt"] = db.execute(
            "SELECT attempt FROM scan_jobs WHERE id=?", (key,)
        ).fetchone()[0]
        return item


def finish(repo: Repository, task: Data, result: Data | None, note: str) -> None:
    """草稿与计算结果同事务提交，复测只记录结果，不重复生成同一问题。"""
    key = task["id"]
    job = task["data"]
    with repo.transaction(write=True) as db:
        if result:
            try:
                original(db, repo, job["mapping"])
            except ChangeError:
                result = None
                note = "依据在计算期间已换版"
        if not db.execute(
            """UPDATE scan_jobs SET status=?,message=?,output=?
             WHERE id=? AND attempt=? AND status='running'""",
            (
                "done" if result else "failed",
                note,
                json.dumps(result, ensure_ascii=False, allow_nan=False) if result else None,
                key,
                task["attempt"],
            ),
        ).rowcount:
            return
        event(db, key, note)
        if not result:
            return
        for row in result["elements"]:
            if row["status"] == "within":
                continue
            guid = row["guid"]
            links = [v for v in job["mapping"]["links"] if v["guid"] == guid]
            if job["parent"]:
                prior = db.execute(
                    "SELECT id FROM field_records WHERE token=?",
                    (f"issue:{job['parent']}:{guid}",),
                ).fetchone()
                if prior:
                    from app.inspections.service import ticket

                    existing = ticket(db, prior[0])
                    # 整改工单复测只追加证据。驳回或补扫后的新超限另建待核问题。
                    if "ticket" in existing and existing["status"] != "close":
                        continue
            data = dict(
                **{k: v for k, v in row.items() if k != "cells"},
                links=links,
                run_id=key,
                captured=job["capture"]["collected"],
                limit=job["rules"]["limit"],
                viewpoint=row["view"],
            )
            save(db, "issue", row["component"], data, key, f"issue:{key}:{guid}")


async def compute(repo: Repository, task: Data) -> None:
    """用独立解释器限制本机原生库故障范围，关闭时停止子任务，由下次启动恢复。"""
    job = task["data"]
    try:
        with repo.transaction() as db:
            model = original(db, repo, job["mapping"])
        digest = job["capture"]["digest"]
        command = [sys.executable, "-B", "-X", "utf8", "-m", "app.inspections.worker"]
        # Windows 的部分事件循环不支持异步管道，在线程里等待可中止的原生进程。
        proc = subprocess.Popen(
            command,
            cwd=Path(__file__).resolve().parents[2],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            arg = dict(model=str(model), cloud=str(depot(repo) / digest), job=job)
            output, _ = await asyncio.wait_for(
                asyncio.to_thread(proc.communicate, json.dumps(arg).encode()), timeout=1200
            )
        finally:
            if proc.poll() is None:
                proc.kill()
                await asyncio.to_thread(proc.wait)
        if proc.returncode:
            raise ValueError("几何进程异常退出，请核对文件、依赖及可用内存")
        data = json.loads(output)
        await asyncio.to_thread(
            finish, repo, task, data.get("result"), data.get("error", "已完成构件核算")
        )
    except (
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
        OSError,
        ChangeError,
        asyncio.TimeoutError,
    ) as exc:
        finish(
            repo,
            task,
            None,
            str(exc)
            if isinstance(exc, ChangeError)
            else "计算异常或超时，请检查依赖、范围及文件",
        )


async def dispatch(repo: Repository) -> None:
    """单项目本机进程串行消费，启动时回收未提交的任务。"""
    with repo.transaction(write=True) as db:
        for row in db.execute("SELECT id FROM scan_jobs WHERE status='running'"):
            event(db, row[0], "服务重启，恢复任务")
        db.execute(
            "UPDATE scan_jobs SET status='queued',message='等待恢复' WHERE status='running'"
        )
    while True:
        try:
            task = await asyncio.to_thread(claim, repo)
            if task:
                await compute(repo, task)
                continue
        except sqlite3.OperationalError:
            # 写锁释放后继续；超时的未完任务可由重启恢复。
            await asyncio.sleep(1)
        await asyncio.sleep(0.45)
