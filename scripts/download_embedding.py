"""下载并校验固定版本的本地中文向量模型。"""

import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from app.knowledge.local_embedding import MODEL_HOME, MODEL_REVISION

BASE_URL = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{MODEL_REVISION}"
FILES = (
    (
        "tokenizer.json",
        "tokenizer.json",
        "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
    ),
    (
        "onnx/model.onnx",
        "model.onnx",
        "69a0b846f4f116b5e6aabf9546ea6754d02264f3211a13a1bd69b31b8040749a",
    ),
)


def checksum(path: Path) -> str:
    """流式计算文件摘要，避免加载整个模型到内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    """下载到临时文件，摘要匹配后原子替换目标。"""
    MODEL_HOME.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60) as client:
        for remote, name, expected in FILES:
            target = MODEL_HOME / name
            if target.is_file() and checksum(target) == expected:
                print(f"{name} 已校验")
                continue
            temporary: Path | None = None
            try:
                with NamedTemporaryFile(dir=MODEL_HOME, delete=False) as output:
                    temporary = Path(output.name)
                    with client.stream("GET", f"{BASE_URL}/{remote}") as response:
                        response.raise_for_status()
                        for block in response.iter_bytes():
                            output.write(block)
                if checksum(temporary) != expected:
                    raise ValueError(f"{name} 文件摘要不匹配")
                temporary.replace(target)
                print(f"{name} 下载并校验完成")
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
