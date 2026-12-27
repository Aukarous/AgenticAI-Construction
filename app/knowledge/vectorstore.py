"""持久化本地 Qdrant 索引，SQLite 始终是有效资料的权威来源。"""

import atexit
import hashlib
import json
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient, models

from app.knowledge.local_embedding import MODEL_NAME, _session, embed_local
from app.knowledge.schemas import LibraryError

if TYPE_CHECKING:
    from app.core import Settings
    from app.repository import Repository

_lock = RLock()
_clients: dict[str, QdrantClient] = {}


def _client(path: str) -> QdrantClient:
    """每个数据库目录复用一个客户端，满足本地模式单进程文件锁。"""
    with _lock:
        if path not in _clients:
            Path(path).mkdir(parents=True, exist_ok=True)
            _clients[path] = QdrantClient(path=path)
        return _clients[path]


@atexit.register
def _close_clients() -> None:
    """解释器退出前主动释放 Qdrant 本地数据库锁。"""
    for client in _clients.values():
        client.close()
    _clients.clear()


def _open(settings: "Settings") -> QdrantClient:
    """创建或验证向量集合，拒绝静默复用不匹配的维度。"""
    path = settings.database.parent / "vectors" / settings.database.name
    try:
        client = _client(str(path.resolve()))
        if not client.collection_exists(settings.qdrant_collection):
            client.create_collection(
                collection_name=settings.qdrant_collection,
                vectors_config=models.VectorParams(size=512, distance=models.Distance.COSINE),
            )
        config = client.get_collection(settings.qdrant_collection).config.params.vectors
        if not isinstance(config, models.VectorParams) or config.size != 512:
            raise LibraryError("向量集合维度不匹配，请重建索引", 409)
        return client
    except LibraryError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise LibraryError("本地向量库不可用，请检查是否被其他进程占用", 503) from exc


def _segments(text: str) -> list[tuple[int, str]]:
    """按实际词元切块并保留归一化原文偏移，确保模型不会截断尾部。"""
    normalized = " ".join(text.split())
    if not normalized:
        return []
    _, tokenizer = _session()
    # 分词器会默认截断到模型输入长度，切块前另建不截断的实例。
    from tokenizers import Tokenizer

    full = Tokenizer.from_str(tokenizer.to_str())
    full.no_truncation()
    full.no_padding()
    offsets = [(start, end) for start, end in full.encode(normalized).offsets if end > start]
    result: list[tuple[int, str]] = []
    for start in range(0, len(offsets), 320):
        group = offsets[start : start + 384]
        if not group:
            break
        begin, end = group[0][0], group[-1][1]
        result.append((begin, normalized[begin:end]))
        if start + 384 >= len(offsets):
            break
    return result


def sync_pending(repository: "Repository", *, limit: int = 20) -> int:
    """处理持久任务，同一资料有并发更新时保留新任务供重试。"""
    settings = repository.settings
    if not settings.local_embedding:
        return 0
    done = 0
    with _lock:
        client = _open(settings)
        with repository.transaction() as db:
            jobs = db.execute(
                "SELECT document_id,revision FROM vector_sync_jobs ORDER BY document_id LIMIT ?",
                (limit,),
            ).fetchall()
        for job in jobs:
            doc_id, revision = job["document_id"], job["revision"]
            with repository.transaction() as db:
                rows = db.execute(
                    "SELECT id,payload FROM usable_chunks WHERE document_id=? ORDER BY id",
                    (doc_id,),
                ).fetchall()
            blocks: list[tuple[int, str, int, str]] = []
            for row in rows:
                digest = hashlib.sha256(row["payload"].encode()).hexdigest()
                content = json.loads(row["payload"])["text"]
                blocks.extend(
                    (row["id"], digest, offset, text) for offset, text in _segments(content)
                )
            points: list[models.PointStruct] = []
            for start in range(0, len(blocks), 16):
                batch = blocks[start : start + 16]
                vectors = embed_local([row[3] for row in batch])
                for (chunk_id, digest, offset, _), vector in zip(batch, vectors, strict=True):
                    point_id = str(
                        uuid5(NAMESPACE_URL, f"{chunk_id}:{digest}:{offset}:{MODEL_NAME}")
                    )
                    points.append(
                        models.PointStruct(
                            id=point_id,
                            vector=vector,
                            payload={
                                "document_id": doc_id,
                                "chunk_id": chunk_id,
                                "payload_hash": digest,
                                "offset": offset,
                            },
                        )
                    )
            with repository.transaction() as db:
                current = db.execute(
                    "SELECT revision FROM vector_sync_jobs WHERE document_id=?", (doc_id,)
                ).fetchone()
            if not current or current["revision"] != revision:
                continue
            client.delete(
                settings.qdrant_collection,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="document_id", match=models.MatchValue(value=doc_id)
                            )
                        ]
                    )
                ),
                wait=True,
            )
            if points:
                client.upsert(settings.qdrant_collection, points=points, wait=True)
            with repository.transaction(write=True) as db:
                db.execute(
                    "DELETE FROM vector_sync_jobs WHERE document_id=? AND revision=?",
                    (doc_id, revision),
                )
            done += len(points)
    return done


def candidates(settings: "Settings", query: str, limit: int = 500) -> list[dict[str, object]]:
    """向本机集合检索候选，调用方必须再次核验 SQLite 权威状态。"""
    with _lock:
        client = _open(settings)
        try:
            response = client.query_points(
                settings.qdrant_collection,
                query=embed_local([query], query=True)[0],
                limit=limit,
                with_payload=True,
            )
            return [
                {**(point.payload or {}), "score": point.score} for point in response.points
            ]
        except (OSError, RuntimeError, ValueError) as exc:
            raise LibraryError("本地向量检索失败", 503) from exc
