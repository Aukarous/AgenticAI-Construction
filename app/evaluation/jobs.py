"""后台逐样本提交；中断后从缺少结果的编号续跑。"""

import json
import logging
from time import perf_counter

from app.changes.schemas import ChangeError
from app.evaluation.replay import PASS, calculate, differences
from app.evaluation.store import Launch, dumps, entry, trace
from app.governance.gate import call_ids, origin
from app.knowledge.repository import now
from app.progress.store import DB, Data, user
from app.repository import Repository


def rule_version() -> str:
    """对复算涉及的实现文件取内容指纹，部署后旧报告仍保留原版本号。"""
    import hashlib
    from pathlib import Path

    from app.checks import engine
    from app.design import service
    from app.evaluation import professional, replay, store
    from app.fabrication import monitor as manufacturing
    from app.feasibility import evidence
    from app.operations import monitor
    from app.tools import bids, ledger, massing, site

    digest = hashlib.sha256()
    for module in (
        service,
        evidence,
        monitor,
        manufacturing,
        massing,
        site,
        replay,
        store,
        professional,
        bids,
        ledger,
        engine,
    ):
        if module.__file__:
            digest.update(Path(module.__file__).read_bytes().replace(b"\r\n", b"\n"))
    return "本地规则 · " + digest.hexdigest()[:12]


VERSION = rule_version()
LOG = logging.getLogger(__name__)


def enqueue(db: DB, item: Launch) -> int:
    """同一证据的多个预期版本不能重复加权。"""
    from app.evaluation.replay import TITLES

    seen = set()
    for key in item.cases:
        row = db.execute("SELECT digest FROM evaluation_cases WHERE id=?", (key,)).fetchone()
        if not row or row[0] in seen:
            raise ChangeError("样本不存在或输入重复")
        seen.add(row[0])
    for flow in TITLES:
        db.execute(
            "INSERT OR IGNORE INTO workflow_versions(workflow,revision,created) VALUES(?,?,?)",
            (flow, VERSION, now()),
        )
    tid = trace(db, "发起回放", dict(ids=item.cases, rule=VERSION, explain=item.explain))
    cursor = db.execute(
        """INSERT INTO evaluation_runs(created,author,ids,status,trace,version,explain)
               VALUES(?,?,?,'queued',?,?,?)""",
        (now(), user(), dumps(item.cases), tid, VERSION, item.explain),
    )
    assert cursor.lastrowid
    return cursor.lastrowid


def explain(repo: Repository, case: Data, actual: Data, tid: int) -> str:
    """远程整理只接收受控标签和计数；资料引用走原模型分级策略。"""
    from app.governance.gate import bind
    from app.knowledge.models import chat

    source = case["snapshot"]
    versions = []
    if case["workflow"] == "planning":
        versions = [source["version"]]
    elif case["workflow"] == "equipment":
        versions = [c["version_id"] for c in source["refs"]]
    elif case["workflow"] == "design":
        versions = [
            r["version"] for r in source["run"]["constraints"]["rules"] if r.get("version")
        ]
    elif case["workflow"] == "bim":
        versions = source["versions"]
    bind("工程建议", versions, str(tid))
    return chat(
        repo.settings,
        "请仅概括标签是否一致及待补项数，不能改动结论。",
        dumps(
            dict(
                expected=case["expected"]["status"],
                status=actual["status"],
                missing=len(actual["missing"]),
            )
        ),
    )


def execute(repo: Repository, key: int) -> None:
    """持久记录未捕获异常，避免任务在列表中始终显示运行中。"""
    try:
        process(repo, key)
    except Exception as exc:
        LOG.error("回放 %s 中断 %s", key, type(exc).__name__)
        with repo.transaction(write=True) as db:
            db.execute(
                "UPDATE evaluation_runs SET status='failed',problem=? WHERE id=? AND status='running'",
                ("回放中断 · " + type(exc).__name__, key),
            )


def process(repo: Repository, key: int) -> None:
    """占有任务后逐项重算。崩溃重启时只重试未落盘的本地计算。"""
    with repo.transaction(write=True) as db:
        if not db.execute(
            "UPDATE evaluation_runs SET status='running' WHERE id=? AND status='queued'", (key,)
        ).rowcount:
            return
        job = db.execute("SELECT * FROM evaluation_runs WHERE id=?", (key,)).fetchone()
        done = {
            r[0]
            for r in db.execute("SELECT sample FROM evaluation_results WHERE run=?", (key,))
        }
    for sample in json.loads(job["ids"]):
        if sample in done:
            continue
        with repo.transaction() as db:
            case = entry(db, sample)
        start = perf_counter()
        problem = commentary = ""
        actual: Data = {}
        delta = []
        critical = False
        try:
            actual = json.loads(dumps(calculate(case["workflow"], case["snapshot"])))
            delta = differences(
                case["expected"], actual, case["tolerance"], limits=case["limits"]
            )
            critical = actual["status"] in PASS and case["expected"]["status"] not in PASS
        except Exception as exc:
            # 不把资料片段或外部服务异常原文回显给客户端。
            problem = "计算失败 · " + type(exc).__name__
            LOG.warning("样本 %s 复算异常 %s", sample, type(exc).__name__)
        elapsed = (perf_counter() - start) * 1000
        if job["explain"] and not problem:
            before = perf_counter()
            calls: list[str] = []
            token = call_ids.set(calls)
            previous = origin.get()
            try:
                commentary = explain(repo, case, actual, job["trace"])
            except Exception as exc:
                commentary = "整理失败 · " + type(exc).__name__
            finally:
                call_ids.reset(token)
                origin.set(previous)
            commentary = dumps(
                dict(
                    text=commentary,
                    model=repo.settings.text_model,
                    calls=calls,
                    elapsed_ms=round((perf_counter() - before) * 1000, 3),
                )
            )
        with repo.transaction(write=True) as db:
            trace(
                db,
                "复算完成",
                dict(
                    run=key,
                    sample=sample,
                    workflow=case["workflow"],
                    origin=case["trace"],
                    rule=job["version"],
                    calls=json.loads(commentary)["calls"] if commentary else [],
                    problem=problem,
                    status=actual.get("status"),
                    differences=len(delta),
                ),
            )
            db.execute(
                "INSERT INTO evaluation_results VALUES(?,?,?,?,?,?,?,?)",
                (
                    key,
                    sample,
                    dumps(actual),
                    dumps(delta),
                    int(critical),
                    round(elapsed, 3),
                    problem,
                    commentary,
                ),
            )
    with repo.transaction(write=True) as db:
        db.execute("UPDATE evaluation_runs SET status='done' WHERE id=?", (key,))


def resume(repo: Repository) -> None:
    """本机启动恢复中断任务。外部整理有计费可能，中断时留给本人重新发起。"""
    from app.evaluation.scenarios import initialize
    from app.evaluation.store import SCHEMA
    from app.portfolio.screening import DDL

    with repo.transaction(write=True) as db:
        for sql in SCHEMA:
            db.execute(sql)
        initialize(db)
        db.execute(DDL)
        db.execute("""UPDATE evaluation_runs SET status='failed',problem='模型评测中断，请手动重跑'
                      WHERE status IN ('queued','running') AND explain=1""")
        db.execute(
            """UPDATE evaluation_runs SET status='failed',problem='本地规则已换版，请另开一轮'
                     WHERE status IN ('running','queued') AND version<>?""",
            (VERSION,),
        )
        db.execute("UPDATE evaluation_runs SET status='queued' WHERE status='running'")
        keys = [
            r[0] for r in db.execute("SELECT id FROM evaluation_runs WHERE status='queued'")
        ]
    for key in keys:
        execute(repo, key)
