"""方案入围和比选的反例。"""

import json
import sqlite3
from typing import Any

import pytest
from test_design import BRIEF, RULES, SEED, SITE

from app.design.schemas import Batch, Comparison
from app.design.service import compare, evaluate
from app.feasibility import evidence
from app.feasibility.schemas import Brief, Extract, Rules, Site
from app.tools.site import feasibility

Data = dict[str, Any]


def screen(options: list[Data], site: Data = SITE, rules: Data = RULES) -> list[Data]:
    """用全地块高度规则替代自动生成的高度缺证占位。"""
    run = feasibility(Brief(**BRIEF), Site(**site))
    run["risks"] = [r for r in run["risks"] if r["topic"] != "高度与体量"]
    with sqlite3.connect(":memory:") as db:
        return evaluate(
            db,
            Batch(run_id=1, options=options),
            dict(brief=BRIEF, site=site, constraints=rules, **run),
        )


def test_region() -> None:
    """异地调查不能替本区补齐依据。"""
    other = [{**r, "region": "外地块"} for r in SITE["surveys"]]
    assert screen([SEED], {**SITE, "surveys": other})[0]["group"] == "待补证"


def test_use() -> None:
    """零分配的业态不能凭总量满分压过接近任务书的方向。"""
    goal = next(iter(BRIEF["targets"]))
    rows = screen(
        [
            {**SEED, "name": "甲", "uses": {goal: 0}},
            {**SEED, "name": "乙", "floors": 4, "uses": {goal: 1600}},
        ]
    )
    assert compare(rows, Comparison(batch_id=1))["ranking"] == ["乙", "甲"]


def test_dual() -> None:
    """缺证与需论证分别记录。"""
    result = screen([{**SEED, "public": None, "transfer": True}])[0]
    assert result["needs_evidence"] and result["needs_review"]
    assert result["group"] == "待补证"


def test_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    """一句中的上下限分开定位，改反方向也无法通过保存核验。"""
    with sqlite3.connect(":memory:") as conn:

        class Project:
            """测试专用数据库。"""

            def transaction(self) -> sqlite3.Connection:
                """按真实片段结构读取。"""
                return conn

        doc = "高度不得超过16米且退界不得小于5米。公共空间应大于等于100平方米。道路宽度不小于6米。"
        conn.execute("CREATE TABLE usable_chunks(id int,payload text,version_id int)")
        conn.execute(
            "INSERT INTO usable_chunks VALUES(1,?,1)", [json.dumps(dict(page=1, text=doc))]
        )
        monkeypatch.setattr(evidence, "snapshot", lambda *args: [])
        items = evidence.extract(Project(), Extract(version=1))
        pending = items.pop()
        assert (
            pending["pending"] and "道路宽度" in pending["excerpt"] and "metric" not in pending
        )
        for line in items:
            line.pop("page")
        assert [i["op"] for i in items] == ["max", "min", "min"]
        rules = Rules(name="条件", rules=items)
        evidence.verify(conn, Project(), rules)
        for n, status in [(3, "冲突"), (6, "满足")]:
            row = screen([{**SEED, "setback": n}], rules=rules.model_dump())[0]
            assert row["checks"][1]["status"] == status
        rules.rules[1].op = "max"
        with pytest.raises(evidence.ChangeError):
            evidence.verify(conn, Project(), rules)
