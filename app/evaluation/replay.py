"""只读采集业务依据，使用与在线业务相同的计算函数复算。"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime

from app.changes.schemas import ChangeError
from app.design.schemas import Batch
from app.design.service import evaluate
from app.estimates.repository import fetch
from app.fabrication import monitor
from app.feasibility.evidence import parse_clause
from app.operations.monitor import assess
from app.progress.store import DB, Data, get

# 通过标签独立判定误放行，避免把缺失证据计作通过。
LABELS = {
    "planning": ["已识别", "待核"],
    "design": ["入围", "冲突", "待论证", "待补证"],
    "equipment": ["正常", "异常", "缺证"],
    "manufacturing": ["未触发", "异常", "待补证"],
}
PASS = {v[0] for v in LABELS.values()}
TITLES = dict(
    planning="规划条件提取",
    design="方案筛查与比选",
    equipment="设备运行诊断",
    manufacturing="制造风险分析",
)


def freeze(db: DB, kind: str, key: int, subject: str) -> Data:
    """从只读版本取证，保存计算所需的原始量及关联资料编号。"""
    if kind == "planning":
        row = db.execute(
            "SELECT version_id,payload FROM usable_chunks WHERE id=?", (key,)
        ).fetchone()
        if not row or not subject.strip() or subject not in json.loads(row[1])["text"]:
            raise ChangeError("请选取资料中可定位的原句")
        raw = json.loads(row[1])
        return dict(text=subject, version=row[0], chunk=key, page=raw.get("page"))
    if kind == "design":
        record = fetch(db, key, "batch")
        row = next((x for x in record["data"]["rows"] if x["name"] == subject), None)
        if not row:
            raise ChangeError("方向不属于该批次")
        run = fetch(db, record["parent_id"], "feasibility")["data"]
        links = []
        for attr, category in (("cost_id", "cost"), ("carbon_id", "carbon")):
            if row["input"].get(attr):
                report = fetch(db, row["input"][attr], category)
                links.extend([report, fetch(db, report["data"]["estimate_id"], "estimate")])
        return dict(
            run=run,
            batch=record["data"]["request"],
            subject=subject,
            links=links,
            parent=record["parent_id"],
            original=row["group"],
        )
    if kind == "equipment":
        d = get(db, key, "fm_diagnosis")["data"]
        return dict(
            asset=d["asset"],
            version=d["asset_id"],
            start=d["start"],
            rows=d["rows"],
            refs=d["citations"],
            original=d["status"],
            rule=d["rule"],
        )
    d = get(db, key, "fab_run")["data"]
    return dict(
        config=d["batch"],
        version=d["batch_id"],
        log=d["log_id"],
        layer=d["layer"],
        until=d["until"],
        rows=get(db, d["log_id"], "fab_log")["data"]["rows"],
        original=d["status"],
        rule=d["rule"],
    )


def design_result(data: Data) -> Data:
    """在内存中重建只含冻结清单的查询环境，禁止向项目写入派生成果。"""
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE ledger_versions(id INTEGER PRIMARY KEY,kind TEXT,payload TEXT)"
        )
        db.executemany(
            "INSERT OR IGNORE INTO ledger_versions VALUES(?,?,?)",
            [(r["id"], r["kind"], json.dumps(r["data"])) for r in data["links"]],
        )
        model = Batch.model_validate(data["batch"])
        # 仅核算标注方向，避免引入同批其他方案的台账。
        from app.tools.massing import expand

        options = [x for x in expand(model) if x.name == data["subject"]]
        rows = evaluate(
            db, model.model_copy(update={"options": options, "grid": {}}), data["run"]
        )
        return next(r for r in rows if r["name"] == data["subject"])


def calculate(kind: str, data: Data) -> Data:
    """返回可逐字段比对的判定、数值、依据及风险项。"""
    if kind == "planning":
        terms = parse_clause(data["text"])
        pending = [v["value"] for v in terms if v.get("pending")]
        return dict(
            status="待核" if pending or not terms else "已识别",
            terms=terms,
            missing=pending or ([] if terms else ["无可核实的条件"]),
            sources=[data["chunk"]],
        )
    if kind == "design":
        row = design_result(data)
        return dict(
            status=row["group"],
            metrics=row["metrics"],
            missing=row["gaps"],
            checks=row["checks"],
            sources=[x["source"] for x in row["checks"] if x.get("source")],
            cost=row["cost"],
            carbon=row["carbon"],
        )
    if kind == "equipment":
        metrics, signals, missing, status = assess(
            data["asset"], data["rows"], datetime.fromisoformat(data["start"])
        )
        return dict(
            status=status,
            metrics=metrics,
            risks=signals,
            missing=missing,
            sources=[c["chunk_id"] for c in data["refs"]],
        )
    query = monitor.Run(log_id=data["log"], layer=data["layer"], until=data["until"])
    row = monitor.assess(query, data["config"], data["rows"], data["version"])
    return dict(
        status=row["status"],
        metrics=row["metrics"],
        risks=row["flags"],
        missing=row["missing"],
        maturity=row["maturity"],
        sources=[data["log"], data["config"]["source"]],
    )


def differences(
    expected: object, actual: object, tolerance: float = 0, prefix: str = ""
) -> list[Data]:
    """人工预期支持部分字段；基线与运行输出比较时由调用方补上新增字段。"""
    if isinstance(expected, dict) and isinstance(actual, dict):
        return [
            d
            for k, v in expected.items()
            for d in differences(
                v, actual.get(k), tolerance, (prefix + "." if prefix else "") + k
            )
        ]
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        return [
            d
            for i, v in enumerate(expected)
            for d in differences(v, actual[i], tolerance, f"{prefix}[{i}]")
        ]
    if type(expected) in (int, float) and type(actual) in (int, float):
        if abs(expected - actual) <= tolerance:
            return []
    elif expected == actual and type(expected) is type(actual):
        return []
    return [dict(field=prefix, expected=expected, actual=actual)]


def version_diff(before: Data, after: Data) -> list[Data]:
    """版本差异同时包含新增和删除的字段，人工判据仍支持子集匹配。"""
    changed = differences(before, after)
    paths = {item["field"] for item in changed}
    for item in differences(after, before):
        if item["field"] not in paths:
            changed.append(
                dict(field=item["field"], expected=item["actual"], actual=item["expected"])
            )
    return changed
