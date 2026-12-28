"""汇总当前代码版本和本次自动化测试的真实结果。"""

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import parse

ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str) -> str:
    """读取仓库元数据，保留中文提交标题。"""
    return subprocess.check_output(["git", *args], cwd=ROOT, encoding="utf-8").strip()


def _tests() -> dict[str, int | float]:
    """读取 pytest 的 JUnit 汇总，区分用例失败和执行中断。"""
    with TemporaryDirectory() as folder:
        report = Path(folder) / "results.xml"
        # 模拟响应和临时签署只能进入测试库，避免它们增加实际样本数。
        env = os.environ.copy()
        for key in ("SWANLAB_METRICS_DB", "SWANLAB_PRICES_USD", "COORDINATION_DB"):
            env.pop(key, None)
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", f"--junitxml={report}"], cwd=ROOT, env=env
        )
        # 退出码 1 表示存在失败用例，其余异常不能作为完整评测上报。
        if run.returncode not in (0, 1):
            raise RuntimeError(f"测试未正常完成，退出码为 {run.returncode}")
        suites = parse(report).findall("testsuite")
        counts = {
            key: sum(int(s.attrib[key]) for s in suites)
            for key in ("tests", "failures", "skipped", "errors")
        }
        if not counts["tests"]:
            raise ValueError("测试报告缺少用例")
        return {
            "passed": counts["tests"]
            - counts["failures"]
            - counts["errors"]
            - counts["skipped"],
            "failed": counts["failures"],
            "skipped": counts["skipped"],
            "errors": counts["errors"],
            "seconds": sum(float(s.attrib["time"]) for s in suites),
        }


def collect() -> dict[str, object]:
    """采集分支、最近五次提交以及本机测试报告。"""
    commit = _git("rev-parse", "HEAD")
    branch = _git("branch", "--show-current") or "HEAD"
    dirty = bool(_git("status", "--porcelain"))
    history = []
    for line in _git("log", "-5", "--format=%h%x09%cs%x09%s", commit).splitlines():
        sha, date, title = line.split("\t", 2)
        history.append({"sha": sha, "title": title, "date": date})
    tests = _tests()
    if _git("rev-parse", "HEAD") != commit:
        raise RuntimeError("测试期间提交发生变化，请重新采集")
    return {
        "branch": branch,
        "commit": commit[:8],
        "date": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "dirty": dirty,
        "history": history,
        "commits": int(_git("rev-list", "--count", commit)),
        "tests": tests,
    }
