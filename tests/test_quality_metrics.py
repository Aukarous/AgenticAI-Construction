"""核对首页的空值、真实零值、统计边界和离线工作流。"""

from pathlib import Path

import pytest

from app.telemetry import measure, metrics_path
from scripts import quality_metrics as quality
from scripts.agent_benchmark import benchmark_tasks


def test_empty_business_and_cost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """空库不计算比率，单价显式为零时仍计入计价覆盖。"""
    monkeypatch.delenv("SWANLAB_METRICS_DB", raising=False)
    assert metrics_path(tmp_path) is None
    data = tmp_path / "data"
    data.mkdir()
    (data / "swanlab.enabled").touch()
    target = metrics_path(tmp_path)
    assert target is not None
    monkeypatch.setattr(quality, "benchmark_retrieval", lambda: {"样本数": 1, "Hit@1": 0.0})
    empty = quality.metrics(data / "absent.sqlite3", target)
    assert empty["模型响应/调用数"] == 0
    assert "人工复核/驳回率" not in empty and "Agent任务/任务成功率" not in empty
    assert "用量与成本/估算成本美元" not in empty
    assert "模型响应/P50毫秒" not in empty
    assert empty["知识检索/Hit@1"] == 0
    assert not target.exists()
    monkeypatch.setenv("SWANLAB_METRICS_DB", str(target))
    monkeypatch.setenv("SWANLAB_PRICES_USD", '{"free":[0,0]}')
    with measure("free") as capture:
        capture({"prompt_tokens": 1, "completion_tokens": 2})
    with measure("unknown") as capture:
        capture({"prompt_tokens": 3, "completion_tokens": 4})
    sample = quality.metrics(data / "absent.sqlite3", target)
    assert sample["用量与成本/估算成本美元"] == 0
    assert sample["用量与成本/已计价次数"] == 1
    assert sample["用量与成本/输入Token"] == 4 and sample["用量与成本/输出Token"] == 6
    assert sample["模型响应/P95毫秒"] >= sample["模型响应/P50毫秒"]
    with pytest.raises(ValueError):
        quality.metrics(target, target)


def test_specialist_execution() -> None:
    """串行和并行分别使用两种输入，按已交付的专业意见计数。"""
    data = benchmark_tasks()
    assert data["离线完成数"] == data["离线计划数"] == 24
    assert data["离线成功率"] == 100
