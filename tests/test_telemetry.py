"""在临时数据库验证按需采集、失败计数和未定价处理。"""

import sqlite3
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from app.core import Settings
from app.knowledge.models import chat, embed
from app.llm import draft_summary
from app.telemetry import measure, model_metrics


def test_disabled_and_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭时不写入；未知用量、缺价和未收到响应分别计数。"""
    db = tmp_path / "events.db"
    monkeypatch.delenv("SWANLAB_METRICS_DB", raising=False)
    monkeypatch.delenv("SWANLAB_PRICES_USD", raising=False)
    with measure("demo") as capture:
        capture(None)
    assert not db.exists()
    monkeypatch.setenv("SWANLAB_METRICS_DB", str(db))
    with pytest.raises(TimeoutError), measure("demo"):
        raise TimeoutError
    with measure("demo") as capture:
        capture({"prompt_tokens": 12})
    with measure("demo") as capture:
        capture({"input_tokens": 20, "output_tokens": 3})
    data = model_metrics(db)
    assert data["调用数"] == 3 and data["响应数"] == 2
    assert data["用量样本数"] == 1 and data["已计价次数"] == 0
    assert data["输入Token"] == 20 and data["输出Token"] == 3
    assert "估算成本美元" not in data
    assert data["P95毫秒"] >= data["P50毫秒"] >= 0


def test_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟上游返回，核验文字、视觉及向量的分开计价和只记数值约束。"""
    db = tmp_path / "events.db"
    monkeypatch.setenv("SWANLAB_METRICS_DB", str(db))
    monkeypatch.setenv("SWANLAB_PRICES_USD", '{"t":[1,2],"v":[10,20],"e":[0.1,0]}')
    settings = Settings(
        tmp_path / "site.db",
        model_key="test",
        model_url="https://example.invalid",
        text_model="t",
        vision_model="v",
        knowledge_ai=True,
        embedding_key="test",
        embedding_model="e",
        embedding_url="https://example.invalid",
    )
    with patch("httpx.post") as post:
        post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", settings.model_url),
            json={
                "usage": {"prompt_tokens": 100, "completion_tokens": 10},
                "choices": [{"message": {"content": "专业内容"}}],
            },
        )
        draft_summary("专业内容", settings)
        chat(settings, "任务", "正文")
        chat(settings, "任务", [])
        post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", settings.embedding_url),
            json={"usage": {"prompt_tokens": 80}, "data": [{"index": 0, "embedding": [1]}]},
        )
        embed(settings, ["专业内容"])
    data = model_metrics(db)
    assert data["已计价次数"] == 4 and data["估算成本美元"] == pytest.approx(0.001448)
    assert data["输入Token"] == 380 and data["输出Token"] == 30
    with sqlite3.connect(db) as conn:
        assert all(
            isinstance(value, (float, int)) or str(value).replace(".", "").isdigit()
            for row in conn.execute("SELECT * FROM model_calls")
            for value in row
        )
