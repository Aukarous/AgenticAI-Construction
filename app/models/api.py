"""模型状态和用户主动触发的测试接口。"""

from urllib.parse import urlsplit

import pymupdf
from fastapi import APIRouter

from app.core import Settings
from app.governance.access import actor, audit, role
from app.governance.gate import authorized, bind, configuration
from app.knowledge.local_embedding import MODEL_HOME, MODEL_NAME, embed_local
from app.knowledge.models import chat, recognize
from app.knowledge.schemas import Contract, LibraryError
from app.repository import Repository


class ModelAuthorization(Contract):
    """绑定用户看到的服务配置，防止旧页面误授权新目标。"""

    configuration: str
    enabled: bool


def model_router(settings: Settings) -> APIRouter:
    """绑定应用配置，避免状态接口暴露凭据和产生远程推理请求。"""
    router = APIRouter(tags=["模型管理"])

    repo = Repository(settings)

    @router.get("/models/authorization")
    def authorization() -> dict[str, object]:
        """展示授权范围，只显示主机名，避免泄漏带令牌的完整地址。"""
        with repo.transaction() as db:
            return {
                "signed_in": role(db) != "demo",
                "enabled": authorized(db, settings),
                "configuration": configuration(settings),
                "external": urlsplit(settings.model_url).hostname
                if settings.model_key
                else None,
                "private": urlsplit(settings.private_url).hostname
                if settings.private_key
                else None,
                "internal_external": settings.internal_external,
                "vector": urlsplit(settings.embedding_url).hostname
                if not settings.local_embedding and settings.embeddings_available
                else None,
                "vector_model": settings.embedding_model,
            }

    @router.post("/models/authorization")
    def configure(data: ModelAuthorization) -> dict[str, bool]:
        """在同一事务中保存或撤销本人授权并记录操作。"""
        with repo.transaction(write=True) as db:
            if role(db) == "demo":
                raise LibraryError("请先登录项目账号", 403)
            if data.enabled:
                if data.configuration != configuration(settings):
                    raise LibraryError("模型配置已变化，请重新打开模型管理", 409)
                db.execute(
                    """INSERT INTO model_authorizations(name,configuration) VALUES(?,?)
                    ON CONFLICT(name) DO UPDATE SET configuration=excluded.configuration""",
                    (actor.get(), data.configuration),
                )
            else:
                db.execute("DELETE FROM model_authorizations WHERE name=?", (actor.get(),))
            audit(
                db,
                "授权模型" if data.enabled else "撤销模型授权",
                "models",
                configuration(settings),
            )
        return {"enabled": data.enabled}

    @router.get("/models")
    @router.get("/models/status")
    def status() -> dict[str, object]:
        """返回本地资源配置状态和向量服务连接状态。"""
        return {
            "text": {"name": settings.text_model, "configured": settings.model_available},
            "vision": {"name": settings.vision_model, "configured": settings.model_available},
            "embedding": {
                "name": MODEL_NAME,
                "configured": (MODEL_HOME / "model.onnx").is_file()
                and (MODEL_HOME / "tokenizer.json").is_file(),
            },
            "qdrant": {"configured": settings.local_embedding, "mode": "local"},
        }

    @router.get("/models/qdrant/status")
    def qdrant_status() -> dict[str, object]:
        """主动检查本地集合是否可打开。"""
        from app.knowledge.schemas import LibraryError
        from app.knowledge.vectorstore import _lock, _open

        if not settings.local_embedding:
            raise LibraryError("尚未启用本地向量库", 409)
        with _lock:
            client = _open(settings)
            collection = client.get_collection(settings.qdrant_collection)
            return {"mode": "local", "available": True, "points": collection.points_count}

    @router.post("/models/text/test")
    def test_text() -> dict[str, object]:
        """向文本模型发送虚构短句，测试会产生 API 请求。"""
        bind("连通验证", [])
        result = chat(settings, "简洁回答测试问题。", "请只回复 OK。")
        return {"name": settings.text_model, "success": bool(result)}

    @router.post("/models/vision/test")
    def test_vision() -> dict[str, object]:
        """用临时生成的测试图片检查图文模型，无需上传用户资料。"""
        with pymupdf.open() as document:
            page = document.new_page(width=300, height=80)
            page.insert_text((20, 45), "TEST 2200 mm", fontsize=18)
            image = page.get_pixmap().tobytes("png")
        bind("连通验证", [])
        result = recognize(settings, image)
        return {"name": settings.vision_model, "success": bool(result)}

    @router.post("/models/embedding/test")
    def test_embedding() -> dict[str, object]:
        """本地测试模型输出维度。"""
        vector = embed_local(["本地向量模型测试"])[0]
        return {"name": MODEL_NAME, "success": len(vector) == 512, "dimension": len(vector)}

    return router
