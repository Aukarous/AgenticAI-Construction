"""将业务累计值和固定样本实测值分开，首页和云端数值共用同一份汇总。"""

import os
from pathlib import Path

from app.telemetry import metrics_path, model_metrics
from scripts.agent_benchmark import benchmark_tasks
from scripts.retrieval_benchmark import benchmark_retrieval
from scripts.workflow_metrics import workflow_metrics

Numbers = dict[str, int | float]


def metrics(project: Path, telemetry: Path | None) -> Numbers:
    """按专业记录、签署记录和模型响应分别计算，缺少分母时跳过对应比率。

    Args:
        project: 工作台使用的项目库。只读，不自动建库。
        telemetry: 启用采集时单独指定的模型调用库。

    Returns:
        仅包含稳定指标名和聚合数字的映射。业务比率以百分数表示。
    """
    if telemetry and project.resolve() == telemetry.resolve():
        raise ValueError("请为模型用量选择独立的采集文件")
    result: Numbers = {}
    for name, value in workflow_metrics(project).items():
        group = "Agent任务" if "任务" in name else "人工复核"
        result[f"{group}/{name}"] = value

    if telemetry:
        for name, value in model_metrics(telemetry).items():
            group = (
                "模型响应"
                if name in {"调用数", "响应数", "P50毫秒", "P95毫秒"}
                else "用量与成本"
            )
            result[f"{group}/{name}"] = value

    # 本地固定标注集与用户运行记录独立；不用检索引擎自身的相似度当正确率。
    for name, value in benchmark_retrieval().items():
        result[f"知识检索/{name}"] = value
    return result


def snapshot(root: Path, passed: int, total: int) -> Numbers:
    """采集业务库和脱敏计量库的累计快照，单列固定评测集的通过率。"""
    db = Path(os.getenv("COORDINATION_DB") or root / "data/demo.sqlite3")
    if os.getenv("COORDINATION_DB") and not db.is_file():
        raise FileNotFoundError("找不到指定项目库，请检查 COORDINATION_DB")
    data = metrics(db, metrics_path(root))
    for name, value in benchmark_tasks().items():
        data[f"Agent任务/{name}"] = value
    data["专业评测/固定用例数"] = total
    data["专业评测/固定用例通过率"] = round(100 * passed / total, 2)
    return data
