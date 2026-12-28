"""只恢复指定的私有首页实验，同步置顶 HTML 与本次实测值。"""

import hashlib
import json
import os
import sys
from pathlib import Path
from time import sleep
from typing import Any
from unittest.mock import patch

import requests
import swanlab
from swanlab.api.experiment import Experiment
from swanlab.sdk.internal.core_python import client
from swanlab.sdk.internal.run import Run

OWNER = os.environ["DASH_WORKSPACE"]
PROJECT = os.environ["DASH_PROJECT"]
PROJECT_ID = os.environ["DASH_PROJECT_ID"]
SLUG = os.environ["DASH_RUN"]
RUN_ID = os.environ["DASH_RUN_ID"]
KEY = os.environ["DASH_HTML_KEY"]
TARGET = f"{OWNER}/{PROJECT}"


def check_target() -> Experiment:
    """确认项目身份、可见性和唯一实验，查询异常时停止。"""
    api = swanlab.Api()
    project = api.project(TARGET)
    run = api.run(f"{TARGET}/{SLUG}")
    if (
        (api.username, project.path, project.project_id, project.visibility)
        != (OWNER, TARGET, PROJECT_ID, "PRIVATE")
        or [entry.run_id for entry in project.runs_get()] != [RUN_ID]
        or (run.run_id, run.name) != (RUN_ID, "项目首页")
    ):
        raise RuntimeError("项目或实验身份不匹配")
    return run


def latest(run: Experiment) -> tuple[int, bytes]:
    """读取已有 HTML 的最新步数与内容，忽略临时签名地址。"""
    for attempt in range(4):
        try:
            series = next(k for k in run.series(metric_type="MEDIA") if k.key == KEY)
            points = series.metric(all=True)["metrics"]
            point = max(points, key=lambda p: int(p["index"]))
            url = point["items"][0]["url"]
            response = requests.get(url, timeout=25)
            response.raise_for_status()
            return int(point["index"]), response.content
        except (StopIteration, KeyError, ValueError, IndexError, requests.RequestException):
            sleep(1 + attempt)
    raise RuntimeError("无法核验置顶首页，已停止")


def measures(report: dict[str, Any]) -> dict[str, int | float]:
    """指标名固定，版本和评测时间随同一步的 HTML 保存。"""
    values = {"开发进度/累计提交": report["commits"]}
    tests = report["tests"]
    for key, label in (
        ("passed", "通过"),
        ("failed", "失败"),
        ("errors", "错误"),
        ("skipped", "跳过"),
        ("seconds", "耗时秒"),
    ):
        values[f"自动化测试/{label}"] = tests[key]
    for row in report["agents"]:
        prefix = f"专业评测/{row['name']}"
        values[f"{prefix}通过数"] = row["passed"]
        values[f"{prefix}P50毫秒"] = row["p50_ms"]
        values[f"{prefix}P95毫秒"] = row["p95_ms"]
    values.update(report.get("metrics", {}))
    return values


def resume() -> Run:
    """禁止 SDK 在读取项目失败后尝试创建，并在恢复前再次核对实验。"""
    settings = swanlab.Settings(
        interactive=False,
        on_online_error="raise",
        terminal={"proxy_type": "none"},
        probe={
            key: False
            for key in (
                "hardware",
                "runtime",
                "requirements",
                "conda",
                "git",
                "swanlab",
                "monitor",
            )
        },
        core={"skip_store": True},
    )
    post = client.post

    def guarded_post(url: str, data: dict[str, Any] | None = None, **kwargs: object) -> object:
        """仅允许 SDK 恢复刚查询到的同一条记录。"""
        if url.startswith("/projects/") or url in {"/project", "/projects"}:
            raise RuntimeError("禁止创建项目")
        if url.endswith("/experiment"):
            if url != f"/project/{TARGET}/experiment" or not data or data.get("cuid") != SLUG:
                raise RuntimeError("实验标识变化")
            existing = client.get(f"/project/{TARGET}/runs/{SLUG}").data
            if existing.get("cuid") != RUN_ID or existing.get("name") != "项目首页":
                raise RuntimeError("恢复目标不符")
        return post(url, data=data, **kwargs)

    with patch.object(client, "post", guarded_post):
        return swanlab.init(
            workspace=OWNER,
            project=PROJECT,
            public=False,
            mode="online",
            id=SLUG,
            resume="must",
            name="项目首页",
            settings=settings,
        )


def publish(file: Path, *, verify_only: bool = False) -> None:
    """核验本地报告和上次首页，追加一次并回读云端文件。"""
    body = file.read_bytes()
    html = body.decode("utf-8")
    report, _ = json.JSONDecoder().raw_decode(html.split("const report = ", 1)[1])
    if report["dirty"]:
        raise RuntimeError("请从干净的分支提交发布")
    values = measures(report)
    run = check_target()
    step, prior = latest(run)
    print("读取首页", step, run.state, run.url, flush=True)
    if body != prior and not verify_only:
        # 只有本地模板与上一版相同，或确认为已发布的评测页，才可替换。
        template = Path(__file__).resolve().parents[1] / "index.html"
        previous = hashlib.sha256(prior).hexdigest()
        if previous != os.environ["DASH_PREVIOUS_SHA256"] or not body.startswith(
            template.read_bytes().split(b"</body>")[0] + b"<!-- swanlab-report -->"
        ):
            raise RuntimeError("首页已更新，请先核对远端版本")
        if run.state != "FINISHED":
            raise RuntimeError("首页正在写入，请先检查状态")
        page = swanlab.Html(html, caption="工作台演示 · 下方为开发和离线实测数据")
        exp = resume()
        try:
            exp.log({KEY: page, **values}, step=step + 1)
        finally:
            exp.finish()
        step += 1
    for _ in range(5):
        current = check_target()
        index, content = latest(current)
        if current.state == "FINISHED" and index == step and body == content:
            print("已验证首页", index, hashlib.sha256(body).hexdigest(), flush=True)
            return
        sleep(2)
    raise RuntimeError("云端结果待核查，请先使用 --verify 回读")


if __name__ == "__main__":
    publish(Path(sys.argv[1]), verify_only="--verify" in sys.argv[2:])
