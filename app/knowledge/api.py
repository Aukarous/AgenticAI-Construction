"""工作台资料、知识和问题证据的同源接口。"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.responses import FileResponse

from app.knowledge import citations, models
from app.knowledge import repository as store
from app.knowledge.schemas import (
    Answer,
    Chunk,
    Citation,
    EditFragment,
    Fragment,
    Hit,
    LibraryError,
    Link,
    Metadata,
    Overview,
    Question,
    Search,
    Status,
    Version,
)
from app.knowledge.service import MAX_UPLOAD, KnowledgeService
from app.repository import Repository


def knowledge_router(repository: Repository) -> APIRouter:
    """所有接口与协调服务共用当前项目的 SQLite 数据库。"""
    router = APIRouter(tags=["项目资料与知识检索"])
    service = KnowledgeService(repository)

    @router.post("/documents/upload", status_code=201)
    @router.post("/documents/{document_id}/versions", status_code=201)
    def upload(
        file: Annotated[UploadFile, File()],
        document_id: int | None = None,
        code: Annotated[str, Form(max_length=120)] = "",
        revision: Annotated[str, Form(max_length=64)] = "",
        discipline: Annotated[str, Form(max_length=80)] = "",
        status: Annotated[Status, Form()] = "Draft",
        stage: Annotated[str, Form(max_length=80)] = "",
        source: Annotated[str, Form(max_length=160)] = "",
        owner: Annotated[str, Form(max_length=80)] = "",
        document_date: Annotated[date | None, Form(alias="date")] = None,
        vision: Annotated[bool, Form()] = False,
    ) -> Version:
        """上传新资料或追加版本，统一执行解析、核验和索引更新。"""
        metadata = Metadata(
            revision=revision,
            discipline=discipline,
            status=status,
            stage=stage,
            source=source,
            owner=owner,
            date=document_date or date.today(),
        )
        return service.upload(
            file.filename or "",
            file.file.read(MAX_UPLOAD + 1),
            metadata,
            code,
            document_id,
            vision,
        )

    @router.get("/documents")
    def documents() -> list[Version]:
        """返回每份资料最新上传的版本，当前在用标识单独给出。"""
        with repository.transaction() as db:
            return store.list_versions(db)

    @router.get("/documents/{document_id}")
    def document(document_id: int) -> Version:
        """优先返回在用版本，未发布时返回最新登记版本。"""
        with repository.transaction() as db:
            items = store.list_versions(db, document_id)
            return next((v for v in items if v.current), items[0])

    @router.get("/documents/{document_id}/versions")
    def versions(document_id: int) -> list[Version]:
        """同一资料的全部版本和检查结果。"""
        with repository.transaction() as db:
            return store.list_versions(db, document_id)

    @router.get("/document-versions/{version_id}/readiness")
    def readiness(version_id: int) -> Version:
        """读取核验结果和当前发布状态。"""
        with repository.transaction() as db:
            return store.get_version(db, version_id)

    @router.patch("/document-versions/{version_id}")
    def update(version_id: int, metadata: Metadata) -> Version:
        """人工修订元数据，重新核验并启用合格版本。"""
        return service.update(version_id, metadata)

    @router.post("/document-versions/{version_id}/parse")
    def parse(version_id: int, vision: bool = False) -> Version:
        """从原件重新抽取，按需识别扫描页。"""
        return service.reparse(version_id, vision)

    @router.get("/document-versions/{version_id}/chunks")
    def fragments(
        version_id: int, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)
    ) -> list[Chunk]:
        """分批查看原始片段，待核验资料也能由资料管理者检查。"""
        with repository.transaction() as db:
            store.get_version(db, version_id)
            return store.chunks(db, version_id, offset, limit)

    @router.patch("/document-versions/{version_id}/chunks/{chunk_id}")
    def edit_fragment(version_id: int, chunk_id: int, edit: EditFragment) -> Version:
        """人工核对片段后转为草稿，须重新发布。"""
        return service.edit_fragment(version_id, chunk_id, edit.text)

    @router.post("/document-versions/{version_id}/chunks/{chunk_id}/recognize")
    def recognize_fragment(version_id: int, chunk_id: int) -> Version:
        """用户单独重试一个扫描页，保留其他页的核对内容。"""
        return service.recognize_fragment(version_id, chunk_id)

    @router.get("/document-versions/{version_id}/preview")
    def preview(version_id: int) -> FileResponse:
        """PDF 支持浏览器定位页码，模型与空间清单提供原件下载。"""
        item, path = service.original(version_id)
        pdf = item.kind == "pdf"
        return FileResponse(
            path,
            filename=item.filename,
            media_type="application/pdf" if pdf else "application/octet-stream",
            content_disposition_type="inline" if pdf else "attachment",
            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
        )

    @router.get("/knowledge/statistics")
    def statistics() -> Overview:
        """资料管理指标与模型配置可用性。"""
        return service.overview()

    @router.post("/knowledge/search")
    def lookup(request: Search) -> list[Hit]:
        """仅返回核验通过且当前在用的片段。"""
        return service.lookup(request)

    @router.post("/knowledge/ask")
    def ask(request: Question) -> Answer:
        """依据检索结果作答，无可用依据时不调用模型。"""
        return models.answer(service.settings, request, service.lookup(request))

    @router.post("/knowledge/reindex")
    def reindex(vectors: bool = False) -> dict[str, int]:
        """默认仅重建本地全文索引。"""
        return service.reindex(vectors)

    @router.post("/issues/{issue_id:path}/documents", status_code=201)
    def attach(issue_id: str, link: Link) -> Citation:
        """人工指定引用，重复操作不增加相同链接。"""
        with repository.transaction(write=True) as db:
            return citations.attach(
                db, issue_id, link.chunk_id, link.excerpt_start, repository.settings.database
            )

    @router.get("/issues/{issue_id:path}/documents")
    def links(issue_id: str) -> list[Chunk]:
        """列出问题关联的片段，包含已失效但尚未解除的关联。"""
        with repository.transaction() as db:
            rows = db.execute(
                """SELECT c.* FROM knowledge_chunks c JOIN issue_document_links l
                ON c.id=l.chunk_id WHERE l.issue_id=? ORDER BY c.id""",
                (issue_id,),
            )
            return [
                Chunk(
                    id=r["id"],
                    version_id=r["version_id"],
                    **Fragment.model_validate_json(r["payload"]).model_dump(),
                )
                for r in rows
            ]

    @router.delete("/issues/{issue_id:path}/documents/{chunk_id}")
    def detach(issue_id: str, chunk_id: int) -> dict[str, bool]:
        """解除当前关联，保留历史报告中的证据。"""
        with repository.transaction(write=True) as db:
            deleted = db.execute(
                "DELETE FROM issue_document_links WHERE issue_id=? AND chunk_id=?",
                (issue_id, chunk_id),
            ).rowcount
            if not deleted:
                raise LibraryError("关联不存在", 404)
        return {"removed": True}

    @router.get("/coordination/reports/{report_id}/citations")
    def report_evidence(report_id: int) -> list[Citation]:
        """回读生成时的证据副本。"""
        with repository.transaction() as db:
            return citations.snapshots(db, report_id)

    return router
