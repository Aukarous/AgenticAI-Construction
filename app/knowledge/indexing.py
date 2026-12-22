"""为中英文工程术语生成可复现的全文索引。"""

import logging
import re
import sqlite3
import unicodedata
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import jieba

# 仅扩充查询端同义词，原文和引用不被翻译或改写。
TERMS = {
    "建筑高度": ["限高", "楼高", "高度", "height", "skyline"],
    "建筑退界": ["退界", "退线", "setback"],
    "地下车库": ["车库", "停车场", "garage", "parking"],
    "净高": ["净空", "clearance"],
    "公共空间": ["公共区域", "public", "realm"],
    "机房": ["设备房", "plant"],
    "采光": ["日照", "daylight"],
    "消防": ["防火", "fire"],
    "碳排放": ["碳排", "carbon"],
    "停车": ["parking"],
    "办公室": ["办公", "office"],
    "楼层": ["storey", "floor"],
    "风管": ["duct"],
}
STOP = set(
    "的 了 和 在 对 与 及 或 由 该 有 是 要 能 吗 需要 什么 多少 可能 影响 因素 如何 哪些 项目 资料 请问 要求 规定 what which the is are and of could affect for a on in".split()
)


@lru_cache(maxsize=1)
def tokenizer() -> "jieba.Tokenizer":
    """专业词典实例只构建一次，不改变其他模块使用的全局分词器。"""
    import jieba

    jieba.setLogLevel(logging.WARNING)
    cutter = jieba.Tokenizer()
    for word, aliases in TERMS.items():
        for item in (word, *aliases):
            if not item.isascii():
                cutter.add_word(item)
    return cutter


def words(text: str, *, expand: bool = False) -> list[str]:
    """清理全角字符并统一大小写，保留图号、英文与数字。"""
    normalized = unicodedata.normalize("NFKC", text).lower()
    if "car park" in normalized:
        normalized += " parking"
    parts: list[str] = []
    for span in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", normalized):
        if span.isascii():
            parts.append(span)
        else:
            parts.extend(tokenizer().cut_for_search(span, HMM=False))
    if expand:
        for term, aliases in TERMS.items():
            if term in normalized or set(aliases).intersection(parts):
                parts.extend((term, *aliases))
    return [w for w in parts if w not in STOP and len(w) < 128]


def refresh_index(db: sqlite3.Connection, document_id: int | None = None) -> int:
    """在版本切换的同一事务内移除过期条目，按需全量重建。"""
    if document_id is None:
        db.execute("DELETE FROM knowledge_fts")
    else:
        db.execute(
            """DELETE FROM knowledge_fts WHERE rowid IN (
            SELECT c.id FROM knowledge_chunks c JOIN document_versions v ON v.id=c.version_id
            WHERE v.document_id=?)""",
            (document_id,),
        )
    db.execute(
        """INSERT INTO knowledge_fts(rowid,tokens)
        SELECT id,tokens FROM usable_chunks WHERE ? IS NULL OR document_id=?""",
        (document_id, document_id),
    )
    return db.execute("SELECT count(*) FROM knowledge_fts").fetchone()[0]
