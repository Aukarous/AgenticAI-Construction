"""按需读取工作流与复核的累计计数，业务材料、签署人和批注留在本地。"""

import sqlite3
from contextlib import closing
from pathlib import Path


def workflow_metrics(path: Path) -> dict[str, int | float]:
    """统计已结束分析的专业任务和已签署的复核决定。

    Args:
        path: 项目数据库文件。不存在时返回空映射，避免创建空库。

    Returns:
        累计数量及百分数。仅在有样本时返回对应比率。
    """
    if not path.is_file():
        return {}

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        # 绑定同一个读快照，防止两次统计之间刚好有人完成签署。
        db.execute("BEGIN")
        # 每个批次按冻结的专业清单计数，失败批次未产出的任务仍在分母内。
        # 签署与分析结果相互独立，待复核或遭退回的完整意见同样算执行成功。
        planned, completed = db.execute(
            """
            SELECT count(*), count(f.agent)
            FROM workflow_runs AS r
            JOIN json_each(r.snapshot, '$.agents') AS a
            LEFT JOIN agent_findings AS f ON f.run_id = r.id AND f.agent = a.value
            WHERE r.status IN ('pending', 'ready', 'reviewing', 'approved', 'rejected', 'failed')
            """
        ).fetchone()
        # 人工签署落库后才加入分母，避免把等待人工处理的事项算作通过。
        changes, rejected_changes, reports, rejected_reports = db.execute(
            """
            WITH signed AS (
                SELECT 'change' AS kind, json_extract(decision, '$.decision') AS result
                FROM change_reviews
                UNION ALL
                SELECT 'report', json_extract(review, '$.decision')
                FROM reports WHERE review IS NOT NULL
            )
            SELECT count(*) FILTER (WHERE kind='change'),
                   count(*) FILTER (WHERE kind='change' AND result='rejected'),
                   count(*) FILTER (WHERE kind='report'),
                   count(*) FILTER (WHERE kind='report' AND result='rejected')
            FROM signed WHERE result IN ('approved','rejected')
            """
        ).fetchone()

    reviewed = changes + reports
    rejected = rejected_changes + rejected_reports
    metrics: dict[str, int | float] = {
        "计划任务数": planned,
        "成功任务数": completed,
        "变更已复核数": changes,
        "变更驳回数": rejected_changes,
        "周报已复核数": reports,
        "周报驳回数": rejected_reports,
        "已复核数": reviewed,
        "驳回数": rejected,
    }
    if planned:
        metrics["任务成功率"] = round(100 * completed / planned, 2)
    if reviewed:
        metrics["驳回率"] = round(100 * rejected / reviewed, 2)
    return metrics
