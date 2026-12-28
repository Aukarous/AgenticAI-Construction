"""按需收集测试和专业智能体评测，在现有首页下方生成快照。"""

import argparse
import json
from pathlib import Path

from scripts.agent_benchmark import benchmark
from scripts.collect_report import ROOT, collect
from scripts.quality_metrics import snapshot


def build(output: Path) -> None:
    """生成自包含的 HTML，保留工作台原始模板和可追溯的提交信息。"""
    report = collect()
    agents = benchmark()
    report["agents"] = agents
    report["metrics"] = snapshot(
        ROOT, sum(int(a["passed"]) for a in agents), sum(int(a["total"]) for a in agents)
    )
    report["suite"] = "六专业变更复核 v1"
    page = (ROOT / "index.html").read_bytes().decode("utf-8")
    panel = (ROOT / "scripts/dashboard.html").read_text(encoding="utf-8")
    if page.count("</body>") != 1 or panel.count("__REPORT_JSON__") != 1:
        raise ValueError("首页结构或评测模板已变更，请检查插入位置")
    # 避免分支名或提交标题提前关闭 script 标签。
    data = json.dumps(report, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    content = page.replace(
        "</body>",
        "<!-- swanlab-report -->" + panel.replace("__REPORT_JSON__", data) + "</body>",
    )
    if output.resolve() == (ROOT / "index.html").resolve():
        raise ValueError("请将评测快照保存到独立文件")
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_bytes(content.encode("utf-8"))
    print(report["commit"], report["tests"], report["agents"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="本地预览文件")
    build(parser.parse_args().output)
