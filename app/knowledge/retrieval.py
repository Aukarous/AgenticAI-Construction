"""全文检索、离线 TF-IDF 与可选的语义检索，统一返回带出处的片段。"""

import json
import math
import sqlite3
from collections import Counter

from app.knowledge.citations import evidence
from app.knowledge.indexing import words
from app.knowledge.schemas import Hit, LibraryError, Search


def _cosine(a: list[float], b: list[float]) -> float:
    """非零等维向量的余弦相似度。"""
    if len(a) != len(b):
        raise LibraryError("向量维度不一致，请重建语义索引", 409)
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b)) / norm if norm else 0.0


def _tfidf(rows: list[sqlite3.Row], terms: list[str]) -> dict[int, float]:
    """小型离线语料的稀疏词向量基线，按过滤后的集合计算逆文档频率。"""
    frequencies: Counter[str] = Counter()
    docs = {r["id"]: Counter(r["tokens"].split()) for r in rows}
    for doc in docs.values():
        frequencies.update(doc.keys())
    weight = {
        term: 1 + math.log((1 + len(rows)) / (1 + count)) for term, count in frequencies.items()
    }
    query = {term: n * weight[term] for term, n in Counter(terms).items() if term in weight}
    norm = math.hypot(*query.values())
    scores: dict[int, float] = {}
    if norm:
        for key, doc in docs.items():
            dot = sum(value * doc[word] * weight[word] for word, value in query.items())
            if dot:
                scores[key] = dot / (
                    norm * math.sqrt(sum((n * weight[w]) ** 2 for w, n in doc.items()))
                )
    return scores


def _merge(*scores: dict[int, float]) -> dict[int, float]:
    """按倒数排名融合，不直接相加不同量纲的原始分数。"""
    totals: Counter[int] = Counter()
    for result in scores:
        for rank, key in enumerate(sorted(result, key=lambda i: (-result[i], i)), 1):
            totals[key] += 1 / (60 + rank)
    return dict(totals)


def search(
    db: sqlite3.Connection,
    request: Search,
    vector: list[float] | None = None,
    model: str = "",
    semantic_hits: dict[int, tuple[float, int]] | None = None,
) -> list[Hit]:
    """先限定来源与当前状态，再排序。用户输入只作为绑定参数。"""
    terms = list(dict.fromkeys(words(request.query, expand=True)))[:64]
    filters = ["1=1"]
    args: list[object] = []
    for column, value in (
        ("discipline", request.discipline),
        ("kind", request.kind),
        ("document_id", request.document_id),
    ):
        if value is not None:
            filters.append(f"u.{column}=?")
            args.append(value)
    if request.status_in is not None:
        filters.append("u.status IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(request.status_in))
    condition = " AND ".join(filters)
    lexical: dict[int, float] = {}
    if terms and request.mode not in {"tfidf", "vector"}:
        expression = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
        ranked = db.execute(
            f"""SELECT u.id,-bm25(knowledge_fts) AS score
            FROM knowledge_fts JOIN usable_chunks u ON u.id=knowledge_fts.rowid
            WHERE knowledge_fts MATCH ? AND {condition} ORDER BY score DESC,u.id LIMIT ?""",
            (expression, *args, max(100, request.top_k * 5)),
        )
        lexical = {r["id"]: r["score"] for r in ranked}
    scores = lexical
    if request.mode in {"tfidf", "hybrid"}:
        docs = db.execute(
            f"SELECT u.id,u.tokens FROM usable_chunks u WHERE {condition}", args
        ).fetchall()
        offline = _tfidf(docs, terms)
        scores = offline if request.mode == "tfidf" else _merge(lexical, offline)
    elif request.mode in {"semantic", "vector"}:
        if semantic_hits is not None:
            allowed = {
                row["id"]
                for row in db.execute(
                    f"SELECT u.id FROM usable_chunks u WHERE {condition}", args
                )
            }
            semantic = {i: item[0] for i, item in semantic_hits.items() if i in allowed}
        else:
            if vector is None:
                raise LibraryError("请先启用向量模型", 409)
            docs = db.execute(
                f"""SELECT u.id,u.embedding FROM usable_chunks u
                  WHERE {condition} AND u.embedding_model=? AND u.embedding IS NOT NULL""",
                (*args, model),
            )
            semantic = {r["id"]: _cosine(vector, json.loads(r["embedding"])) for r in docs}
        if not semantic:
            raise LibraryError("该范围暂无语义索引，请先生成向量或切换本地检索", 409)
        semantic = {i: s for i, s in semantic.items() if s > 0}
        scores = semantic if request.mode == "vector" else _merge(lexical, semantic)
    best = sorted(scores, key=lambda i: (-scores[i], i))[: request.top_k]
    rows = db.execute(
        "SELECT * FROM usable_chunks WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(best),),
    )
    records = {r["id"]: r for r in rows}
    return [
        Hit(
            **evidence(
                records[key],
                terms,
                start=semantic_hits[key][1] if semantic_hits and key in semantic_hits else 0,
            ).model_dump(),
            score=scores[key],
        )
        for key in best
    ]
