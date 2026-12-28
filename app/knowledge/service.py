"""工程资料的写入、版本发布、检索与索引维护。"""

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from app.governance.gate import batch_verified, bind, outbound
from app.knowledge import models
from app.knowledge import repository as store
from app.knowledge.citations import intact
from app.knowledge.indexing import refresh_index
from app.knowledge.retrieval import search
from app.knowledge.schemas import (
    Fragment,
    Hit,
    Kind,
    LibraryError,
    Metadata,
    Overview,
    Search,
    Version,
)
from app.repository import Repository
from app.tools.ifc import parse_spaces
from app.tools.pdf import parse_pdf

MAX_UPLOAD = 32 * 1024 * 1024


class KnowledgeService:
    """按数据库隔离原件，解析和网络操作均在写事务外完成。"""

    def __init__(self, repository: Repository) -> None:
        """原件的磁盘路径只由数据库名称与文件摘要组成。"""
        self.repository = repository
        self.settings = repository.settings
        path = self.settings.database
        self.root = path.parent / "documents" / path.name

    def _parse(self, kind: Kind, data: bytes, vision: bool) -> list[Fragment]:
        """根据文件类型执行解析，不允许使用样例替换用户文件。"""
        if kind == "pdf":
            return parse_pdf(data, self.settings, vision)
        if vision:
            raise LibraryError("扫描识别仅适用于 PDF")
        if kind == "xlsx":
            from app.tools.properties import workbook

            return workbook(data)
        return parse_spaces(data, extracted=kind == "json")

    def _original(self, item: Version) -> Path:
        """预览和重新解析之前验证原件完整性。"""
        path = self.root / item.sha256
        if not intact(self.settings.database, item.sha256):
            raise LibraryError("原件丢失或完整性校验失败，请恢复备份", 409)
        return path

    def original(self, version_id: int) -> tuple[Version, Path]:
        """按固定版本定位，禁止通过请求传入磁盘路径。"""
        with self.repository.transaction() as db:
            item = store.get_version(db, version_id)
        return item, self._original(item)

    def upload(
        self,
        filename: str,
        data: bytes,
        meta: Metadata,
        code: str,
        document_id: int | None,
        vision: bool,
    ) -> Version:
        """相同资料编号只建一次档，相同内容仅保存一份原件。"""
        if not data or len(data) > MAX_UPLOAD:
            raise LibraryError("文件为空或超过 32 MiB", 413)
        if not filename or len(filename) > 240 or any(c in filename for c in "/\\\r\n\0"):
            raise LibraryError("文件名无效")
        ext = Path(filename).suffix.lower()
        if ext not in {".pdf", ".ifc", ".json", ".xlsx"}:
            raise LibraryError("只接受 PDF、IFC、属性表 XLSX 或空间清单 JSON", 415)
        kind: Kind = {".pdf": "pdf", ".ifc": "ifc", ".json": "json", ".xlsx": "xlsx"}[ext]
        code = code.strip() or Path(filename).stem
        if document_id is not None:
            with self.repository.transaction() as db:
                code = store.list_versions(db, document_id)[0].code
        if not 1 <= len(code) <= 120:
            raise LibraryError("资料编号长度须为 1 至 120 个字符")
        # 上传时先建立版本，资料定级后才能明确指定外发页。
        if vision and kind != "pdf":
            raise LibraryError("仅支持识别 PDF")
        if vision:
            meta = meta.model_copy(update={"status": "Draft"})
        parts = self._parse(kind, data, False)
        if any(p.extraction == self.settings.vision_model for p in parts):
            meta = meta.model_copy(update={"status": "Draft"})
        tokens = store.index_terms(code, filename, parts)
        digest = hashlib.sha256(data).hexdigest()
        timestamp = store.now()
        self.root.mkdir(parents=True, exist_ok=True)
        output = self.root / digest
        try:
            with self.repository.transaction(write=True) as db:
                if document_id is None:
                    document_id = db.execute(
                        "INSERT INTO documents(code) VALUES (?)", (code,)
                    ).lastrowid
                    assert document_id is not None
                version_id = db.execute(
                    """INSERT INTO document_versions
                    (document_id,filename,kind,sha256,size,revision,status,discipline,stage,date,source,owner,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        document_id,
                        filename,
                        kind,
                        digest,
                        len(data),
                        meta.revision,
                        meta.status,
                        meta.discipline,
                        meta.stage,
                        meta.date.isoformat(),
                        meta.source,
                        meta.owner,
                        timestamp,
                        timestamp,
                    ),
                ).lastrowid
                assert version_id is not None
                store.store_parts(db, version_id, parts, tokens)
                result = store.apply_checks(
                    db, document_id, version_id, meta, parts, activate=True
                )
                # 先写临时文件再原子替换，文件写失败则数据库事务一并回滚。
                if (
                    not output.is_file()
                    or hashlib.sha256(output.read_bytes()).hexdigest() != digest
                ):
                    with NamedTemporaryFile(dir=self.root, delete=False) as file:
                        temp = Path(file.name)
                        file.write(data)
                    try:
                        temp.replace(output)
                    finally:
                        temp.unlink(missing_ok=True)
                pending = result
            if vision:
                # 新资料尚未分级，先显示草稿供核定。异常时仍能从目录找到原件。
                with self.repository.transaction() as db:
                    from app.governance.gate import levels

                    classified = levels(db, [pending.id])[0]["classified"]
                if classified:
                    return self.reparse(pending.id, True)
                from app.governance.access import audit

                with self.repository.transaction(write=True) as db:
                    audit(
                        db,
                        "等待资料分级",
                        str(pending.id),
                        {"purpose": "扫描识别", "sources": [pending.id]},
                    )
            return pending
        except sqlite3.IntegrityError as exc:
            raise LibraryError(
                "资料编号已建档或版本号重复，请在已有资料下新增不同版本", 409
            ) from exc

    def update(self, version_id: int, meta: Metadata) -> Version:
        """人工补全元数据并发布合格版本，禁止用改名覆盖已登记的版本号。"""
        previous, _ = self.original(version_id)
        if previous.revision and meta.revision != previous.revision:
            raise LibraryError("已登记的版本号不可修改，请新增版本", 409)
        try:
            with self.repository.transaction(write=True) as db:
                changed = db.execute(
                    """UPDATE document_versions SET revision=?,status=?,discipline=?,
                    stage=?,date=?,source=?,owner=?,updated_at=? WHERE id=? AND updated_at=?""",
                    (
                        meta.revision,
                        meta.status,
                        meta.discipline,
                        meta.stage,
                        meta.date.isoformat(),
                        meta.source,
                        meta.owner,
                        store.now(),
                        version_id,
                        previous.updated_at.isoformat(),
                    ),
                ).rowcount
                if not changed:
                    raise LibraryError("资料已更新，请刷新后重试", 409)
                return store.apply_checks(
                    db,
                    previous.document_id,
                    version_id,
                    meta,
                    store.chunks(db, version_id),
                    activate=True,
                )
        except sqlite3.IntegrityError as exc:
            raise LibraryError("同一资料已有此版本号", 409) from exc

    def reparse(self, version_id: int, vision: bool) -> Version:
        """同一原件重解析不提升历史版本，图文模型结果需人工核对。"""
        item, path = self.original(version_id)
        if vision:
            bind("扫描识别", [version_id], item.updated_at.isoformat())
        if vision:
            with self.repository.transaction() as db:
                if any(q.extraction.startswith("人工") for q in store.chunks(db, item.id)):
                    raise LibraryError("存在人工校对结果，请逐页识别以保留修订", 409)
        parts = self._parse(item.kind, path.read_bytes(), vision)
        tokens = store.index_terms(item.code, item.filename, parts)
        if any(p.extraction == self.settings.vision_model for p in parts):
            item.status = "Draft"
        with self.repository.transaction(write=True) as db:
            changed = db.execute(
                "UPDATE document_versions SET status=?,updated_at=? WHERE id=? AND updated_at=?",
                (item.status, store.now(), item.id, item.updated_at.isoformat()),
            ).rowcount
            if not changed:
                raise LibraryError("资料已更新，请刷新后重试", 409)
            store.store_parts(db, item.id, parts, tokens)
            return store.apply_checks(
                db, item.document_id, item.id, item, parts, activate=False
            )

    def edit_fragment(
        self,
        version_id: int,
        chunk_id: int,
        text: str,
        *,
        extraction: str | None = None,
        expected: datetime | None = None,
    ) -> Version:
        """保存人工核对文字，强制撤销发布状态后再次审批。"""
        item, _ = self.original(version_id)
        if expected is not None and item.updated_at != expected:
            raise LibraryError("识别期间资料已更新，请刷新后重试", 409)
        with self.repository.transaction(write=True) as db:
            current = store.get_version(db, version_id)
            if current.updated_at != item.updated_at:
                raise LibraryError("资料已更新，请刷新后重试", 409)
            fragments = store.chunks(db, version_id)
            target = next((part for part in fragments if part.id == chunk_id), None)
            if target is None:
                raise LibraryError("片段不存在", 404)
            if target.properties:
                raise LibraryError("请修订属性表或模型原件并上传新版本", 409)
            target.text = text
            if extraction:
                target.extraction = extraction
            elif not target.extraction.startswith("人工核验 · "):
                target.extraction = "人工核验 · " + target.extraction
            parts = [
                Fragment.model_validate(part.model_dump(exclude={"id", "version_id"}))
                for part in fragments
            ]
            item.status = "Draft"
            db.execute(
                "UPDATE document_versions SET status=?,updated_at=? WHERE id=?",
                (item.status, store.now(), version_id),
            )
            store.store_parts(
                db, version_id, parts, store.index_terms(item.code, item.filename, parts)
            )
            return store.apply_checks(
                db, item.document_id, version_id, item, parts, activate=False
            )

    def recognize_fragment(self, version_id: int, chunk_id: int) -> Version:
        """针对单个扫描页重试，识别期间版本变化时不覆盖用户修改。"""
        import pymupdf

        from app.tools.pdf import _PDF_LOCK

        item, path = self.original(version_id)
        if item.kind != "pdf":
            raise LibraryError("扫描识别仅适用于 PDF")
        with self.repository.transaction() as db:
            part = next((p for p in store.chunks(db, version_id) if p.id == chunk_id), None)
        if part is None or part.page is None:
            raise LibraryError("页面不存在", 404)
        try:
            with _PDF_LOCK, pymupdf.open(path) as document:
                page = document[part.page - 1]
                if page.get_text(sort=True).strip():
                    raise LibraryError("页面已有文本层，无需扫描识别")
                zoom = min(2, 1800 / max(page.rect.width, page.rect.height, 1))
                image = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
        except LibraryError:
            raise
        except (RuntimeError, ValueError, IndexError) as exc:
            raise LibraryError("页面无法读取") from exc
        bind("单页识别", [version_id], str(chunk_id))
        text = models.recognize(self.settings, image)
        if not text.strip():
            raise LibraryError("页面未识别出文字，请人工核对")
        return self.edit_fragment(
            version_id,
            chunk_id,
            text,
            extraction=self.settings.vision_model,
            expected=item.updated_at,
        )

    def overview(self) -> Overview:
        """在用数量按资料统计，待检查数限于最新且尚未通过的非归档版本。"""
        with self.repository.transaction() as db:
            counts = db.execute(
                """SELECT count(*),count(current_version_id) FROM documents"""
            ).fetchone()
            review = db.execute("""SELECT count(*) FROM document_versions v JOIN readiness_checks r
                ON r.version_id=v.id WHERE r.ready=0 AND v.status NOT IN ('Archived','Superseded')
                AND v.id IN (SELECT max(id) FROM document_versions GROUP BY document_id)""").fetchone()[
                0
            ]
            return Overview(
                documents=counts[0],
                ready=counts[1],
                review=review,
                versions=db.execute("SELECT count(*) FROM document_versions").fetchone()[0],
                chunks=db.execute("SELECT count(*) FROM usable_chunks").fetchone()[0],
                model_available=self.settings.model_available,
                embeddings_available=self.settings.embeddings_available,
                embedding_mode=(
                    "local"
                    if self.settings.local_embedding
                    else "remote"
                    if self.settings.embeddings_available
                    else "disabled"
                ),
                pending_vectors=db.execute("SELECT count(*) FROM vector_sync_jobs").fetchone()[
                    0
                ]
                if self.settings.local_embedding
                else 0,
            )

    def lookup(self, request: Search) -> list[Hit]:
        """语义方式须显式选择，普通检索不触发任何外部请求。"""
        semantic_hits: dict[int, tuple[float, int]] | None = None
        results: list[dict[str, object]] = []
        if request.mode in {"semantic", "vector"} and self.settings.local_embedding:
            from app.knowledge.vectorstore import candidates

            results = candidates(self.settings, request.query)
            semantic_hits = {}
        bind("远程向量", [], request.model_dump_json())
        vector = (
            models.embed(self.settings, [request.query])[0]
            if request.mode in {"semantic", "vector"} and not self.settings.local_embedding
            else None
        )
        with self.repository.transaction() as db:
            for result in results:
                chunk_id = result.get("chunk_id")
                if not isinstance(chunk_id, int) or semantic_hits is None:
                    continue
                row = db.execute(
                    "SELECT payload FROM usable_chunks WHERE id=?", (chunk_id,)
                ).fetchone()
                if not row or hashlib.sha256(row["payload"].encode()).hexdigest() != result.get(
                    "payload_hash"
                ):
                    continue
                score, offset = result.get("score"), result.get("offset")
                if isinstance(score, (int, float)) and isinstance(offset, int):
                    old = semantic_hits.get(chunk_id)
                    if old is None or score > old[0]:
                        semantic_hits[chunk_id] = (float(score), offset)
            hits = search(db, request, vector, self.settings.embedding_model, semantic_hits)
        available = {
            digest
            for digest in {h.sha256 for h in hits}
            if intact(self.settings.database, digest)
        }
        return [hit for hit in hits if hit.sha256 in available]

    def reindex(self, vectors: bool) -> dict[str, int]:
        """重建本地索引，可选分批计算向量，原文变化时拒绝写入过期结果。"""
        if vectors and self.settings.local_embedding:
            from app.knowledge.vectorstore import sync_pending

            with self.repository.transaction(write=True) as db:
                db.execute("""INSERT INTO vector_sync_jobs(document_id,revision)
                    SELECT id,1 FROM documents WHERE 1
                    ON CONFLICT(document_id) DO UPDATE SET revision=revision+1""")
                chunks = refresh_index(db)
            count = sync_pending(self.repository, limit=100000)
            return {"chunks": chunks, "vectors": count}
        computed: list[tuple[str, str, int, str]] = []
        if vectors:
            if not self.settings.embeddings_available:
                raise LibraryError("请先配置向量模型", 409)
            with self.repository.transaction() as db:
                rows = db.execute(
                    "SELECT id,payload,version_id FROM usable_chunks ORDER BY id"
                ).fetchall()
            if rows:
                # 批次检查覆盖整批待索引原文，分包只改变传输大小。
                texts = [json.loads(row["payload"])["text"][:4000] for row in rows]
                bind("远程向量", [r["version_id"] for r in rows])
                hashes = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
                with outbound(
                    self.settings, "远程向量", self.settings.embedding_model, hashes
                ) as route:
                    token = batch_verified.set(route)
                    try:
                        for offset in range(0, len(rows), 16):
                            batch = rows[offset : offset + 16]
                            values = models.embed(self.settings, texts[offset : offset + 16])
                            computed.extend(
                                (
                                    json.dumps(v),
                                    self.settings.embedding_model,
                                    r["id"],
                                    r["payload"],
                                )
                                for r, v in zip(batch, values, strict=True)
                            )
                    finally:
                        batch_verified.reset(token)
        with self.repository.transaction(write=True) as db:
            if computed:
                updated = db.executemany(
                    """UPDATE knowledge_chunks SET embedding=?,embedding_model=?
                    WHERE id=? AND payload=? AND id IN (SELECT id FROM usable_chunks)""",
                    computed,
                )
                if updated.rowcount != len(computed):
                    raise LibraryError("资料发生变化，请重新生成向量", 409)
            return {"chunks": refresh_index(db), "vectors": len(computed)}
