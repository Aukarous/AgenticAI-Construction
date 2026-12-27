"""在本机执行向量模型，工程资料不会因向量化离开本机。"""

from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.knowledge.schemas import LibraryError

MODEL_REVISION = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
MODEL_NAME = "BAAI/bge-small-zh-v1.5"
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
MODEL_HOME = (
    Path.home() / ".cache" / "construction-workbench" / "bge-small-zh-v1.5" / MODEL_REVISION
)


@lru_cache(maxsize=1)
def _session() -> tuple[ort.InferenceSession, Tokenizer]:
    """按固定版本加载模型与分词器，并复用会话。"""
    try:
        tokenizer = Tokenizer.from_file(str(MODEL_HOME / "tokenizer.json"))
        tokenizer.enable_padding()
        tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        session = ort.InferenceSession(
            str(MODEL_HOME / "model.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        return session, tokenizer
    except (OSError, RuntimeError, ValueError) as exc:
        raise LibraryError("本地向量模型不可用，请检查模型文件", 503) from exc


def embed_local(texts: list[str], *, query: bool = False) -> list[list[float]]:
    """将文字编码成单位长度向量，查询侧使用模型推荐的检索提示。"""
    if not texts:
        return []
    session, tokenizer = _session()
    encoded = tokenizer.encode_batch([QUERY_PREFIX + text if query else text for text in texts])
    fields = {
        "input_ids": "ids",
        "attention_mask": "attention_mask",
        "token_type_ids": "type_ids",
    }
    inputs = {
        item.name: np.asarray(
            [getattr(row, fields[item.name]) for row in encoded], dtype=np.int64
        )
        for item in session.get_inputs()
    }
    values = session.run(None, inputs)[0][:, 0, :]
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if values.shape != (len(texts), 512) or not np.isfinite(values).all() or (norms == 0).any():
        raise LibraryError("本地向量模型返回无效数据", 502)
    return (values / norms).tolist()
