"""按需记录模型接口的整次请求，只保留耗时、用量和按调用时费率估算的金额。"""

import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter_ns

_SCHEMA = """CREATE TABLE IF NOT EXISTS model_calls (
    elapsed_ns INTEGER NOT NULL, responded INTEGER NOT NULL,
    prompt INTEGER, completion INTEGER, usd TEXT
)"""


def metrics_path(root: Path) -> Path | None:
    """环境变量优先，启用标记只影响这一份本地工作台。"""
    configured = os.getenv("SWANLAB_METRICS_DB")
    if configured is not None:
        return Path(configured).resolve() if configured else None
    data = root / "data"
    return data / "model_usage.sqlite3" if (data / "swanlab.enabled").is_file() else None


def _cost(model: str, prompt: int, completion: int) -> str | None:
    """使用每百万 Token 的输入、输出美元单价，缺价时保留空值。"""
    try:
        rates = json.loads(os.getenv("SWANLAB_PRICES_USD", "{}"))
        if not isinstance(rates, dict) or not isinstance(rates.get(model), list):
            return None
        a, b = (Decimal(str(value)) for value in rates[model])
        if not all(rate.is_finite() and 0 <= rate <= 1_000_000 for rate in (a, b)):
            return None
        return str((a * prompt + b * completion) / 1_000_000)
    except (ValueError, InvalidOperation):
        return None


def _usage(usage: object, embedding: bool) -> tuple[int, int] | None:
    """兼容两种计数命名，仅向量调用允许省略输出数。"""
    if not isinstance(usage, dict):
        return None
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get(
        "completion_tokens", usage.get("output_tokens", 0 if embedding else None)
    )
    # 显式拒绝布尔值、负数以及与总数不一致的用量。
    if any(type(n) is not int or not 0 <= n < 2**62 for n in (prompt, completion)):
        return None
    if usage.get("total_tokens", prompt + completion) != prompt + completion:
        return None
    return prompt, completion


@contextmanager
def measure(model: str, *, embedding: bool = False) -> Iterator[Callable[[object], None]]:
    """计时至收到可解析响应，超时只计调用次数。

    Args:
        model: 用于本地查价的模型标识。
        embedding: 是否为仅输入计费的向量请求。

    Yields:
        收到有效响应后传入供应商返回的 usage，不传正文。
    """
    target = os.getenv("SWANLAB_METRICS_DB")
    if not target:
        yield lambda _: None
        return
    responded = False
    counts: tuple[int, int] | None = None

    def capture(usage: object) -> None:
        """只接收数值用量，不保存请求参数、响应文本和密钥。"""
        nonlocal responded, counts
        responded = True
        counts = _usage(usage, embedding)

    start = perf_counter_ns()
    try:
        yield capture
    finally:
        elapsed = perf_counter_ns() - start
        cost = _cost(model, *counts) if counts else None
        # 采集库不可写或被锁时仍允许正常业务返回。
        try:
            path = Path(target)
            path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path, timeout=0.2)) as db, db:
                db.execute(_SCHEMA)
                db.execute(
                    "INSERT INTO model_calls VALUES(?,?,?,?,?)",
                    (elapsed, int(responded), *(counts or (None, None)), cost),
                )
        except (OSError, sqlite3.Error):
            pass


def model_metrics(path: Path) -> dict[str, int | float]:
    """聚合该文件的全部采样，仅对成功收到的响应计算延迟分位数。"""
    result: dict[str, int | float] = {
        "调用数": 0,
        "响应数": 0,
        "用量样本数": 0,
        "已计价次数": 0,
    }
    if not path.is_file():
        return result
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='model_calls'").fetchone():
            return result
        rows = db.execute(
            "SELECT elapsed_ns, responded, prompt, completion, usd FROM model_calls"
        ).fetchall()
    elapsed = [r[0] / 1_000_000 for r in rows if r[1]]
    tracked = [r for r in rows if r[2] is not None]
    priced = [Decimal(r[4]) for r in tracked if r[4] is not None]
    result.update(
        {
            "调用数": len(rows),
            "响应数": len(elapsed),
            "用量样本数": len(tracked),
            "已计价次数": len(priced),
        }
    )
    if elapsed:
        result["P50毫秒"] = median(elapsed)
        result["P95毫秒"] = (
            quantiles(elapsed, n=100, method="inclusive")[94]
            if len(elapsed) > 1
            else elapsed[0]
        )
    if tracked:
        result["输入Token"] = sum(r[2] for r in tracked)
        result["输出Token"] = sum(r[3] for r in tracked)
    if priced:
        result["估算成本美元"] = float(sum(priced))
    return result
