"""验证不同工作流状态的统计边界，使用隔离的临时数据库。"""

import sqlite3
from contextlib import closing
from pathlib import Path

from app.changes.repository import SCHEMA as CHANGE_SCHEMA
from app.repository import SCHEMA
from scripts.workflow_metrics import workflow_metrics


def test_workflow_metrics(tmp_path: Path) -> None:
    """核验缺样本、部分失败、待复核与人工退回的统计口径。"""
    path = tmp_path / "project.sqlite3"
    assert workflow_metrics(path) == {} and not path.exists()
    with closing(sqlite3.connect(path)) as db:
        for statement in (*SCHEMA, *CHANGE_SCHEMA):
            db.execute(statement)
        empty = workflow_metrics(path)
        assert empty["计划任务数"] == empty["已复核数"] == 0
        assert "任务成功率" not in empty and "驳回率" not in empty

        # 尚在执行的分析批次、未计划的额外输出均不计入。
        db.executemany(
            """INSERT INTO workflow_runs(id,change_id,created_at,status,snapshot)
               VALUES (?1,unicode(?1),'2026-12-01',?,'{"agents":["cost","bim"]}')""",
            [("a", "running"), ("b", "pending"), ("c", "failed"), ("d", "reviewing")],
        )
        db.executemany(
            "INSERT INTO agent_findings VALUES (?,?,'{}')",
            [
                ("a", "cost"),
                ("b", "cost"),
                ("b", "bim"),
                ("c", "extra"),
                ("c", "cost"),
                ("d", "cost"),
                ("d", "bim"),
            ],
        )
        # 已登记人工决定但仍在恢复流程中，决定只统计一次。
        db.execute("""INSERT INTO change_reviews VALUES ('d','{"decision":"rejected"}')""")
        db.execute(
            """INSERT INTO reports(as_of,created_at,status,result,review) VALUES
            ('2026-12-01','2026-12-01','pending','{}',NULL),
            ('2026-12-01','2026-12-01','approved','{}','{"decision":"approved"}')"""
        )
        db.commit()

    before = path.read_bytes()
    result = workflow_metrics(path)
    assert path.read_bytes() == before
    assert (result["计划任务数"], result["成功任务数"], result["任务成功率"]) == (6, 5, 83.33)
    assert (result["已复核数"], result["驳回数"], result["驳回率"]) == (2, 1, 50)
    assert result["周报驳回数"] == 0 and result["变更驳回数"] == 1
