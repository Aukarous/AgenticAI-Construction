"""一次几何计算独占子进程，标准输入仅接收服务端生成的任务。"""

import hashlib
import json
import sys
from pathlib import Path

from app.tools.geometry import inspect


def digest(path: Path) -> str:
    """流式核验原件，避免大扫描重复驻留内存。"""
    code = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            code.update(block)
    return code.hexdigest()


def main() -> None:
    """原生库报错只返回业务提示，禁止返回本地绝对路径。"""
    args = json.load(sys.stdin)
    job = args["job"]
    model, cloud = Path(args["model"]), Path(args["cloud"])
    try:
        if (
            digest(model) != job["mapping"]["model_hash"]
            or digest(cloud) != job["capture"]["digest"]
        ):
            raise ValueError("模型或点云原件已改变")
        result = inspect(model, cloud, job)
        print(json.dumps(dict(result=result), ensure_ascii=True, allow_nan=False))
    except (ImportError, ModuleNotFoundError):
        print(json.dumps(dict(error="缺少几何依赖，请安装 IFC 解析器或使用基础计算引擎")))
    except ValueError as exc:
        message = (
            str(exc)
            if exc.__traceback__
            and Path(last_file(exc)).name == "geometry.py"
            and not str(exc).isascii()
            else "无法解析点云或几何数据"
        )
        print(json.dumps(dict(error=message)))
    except (RuntimeError, OSError, IndexError, TypeError, OverflowError):
        print(json.dumps(dict(error="无法加载模型或点云，请检查构件和文件")))


def last_file(exc: Exception) -> str:
    """仅允许本地校验器生成的中文业务错误出现在工作台。"""
    import traceback

    return traceback.extract_tb(exc.__traceback__)[-1].filename


if __name__ == "__main__":
    main()
