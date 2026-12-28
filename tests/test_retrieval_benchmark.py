"""验证混合检索离线样本的分母、排名和未命中处理。"""

import pytest

from scripts import retrieval_benchmark as bench


def test_rank_scores() -> None:
    """漏检和第二、三名命中各按固定权重计分，不因检索算法升级改变预期。"""
    result = bench._scores([1, 2, 3, 0])
    assert result["样本数"] == 4
    assert result["Hit@1"] == 0.25
    assert result["Hit@3"] == 0.75
    assert result["MRR@3"] == pytest.approx((1 + 1 / 2 + 1 / 3) / 4)


def test_retrieval_benchmark(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用真实同义检索和库外查询覆盖入库、核验和未命中计分。"""
    monkeypatch.setattr(bench, "QUERIES", (("东侧退线", 4), ("ZXQUNMATCHED", 11)))
    result = bench.benchmark_retrieval()
    assert result == {"样本数": 2, "Hit@1": 0.5, "Hit@3": 0.5, "MRR@3": 0.5}
