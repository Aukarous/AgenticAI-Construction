"""模型状态和用户主动触发的测试接口。"""

from urllib.parse import urlsplit

import pymupdf
from fastapi import APIRouter

from app.core import Settings
from app.governance.gate import bind
from app.knowledge.local_embedding import MODEL_HOME, MODEL_NAME, embed_local
from app.knowledge.models import chat, recognize


def model_router(settings: Settings) -> APIRouter:
    """绑定应用配置，避免状态接口暴露凭据和产生远程推理请求。"""
    router = APIRouter(tags=["模型管理"])

    @router.get("/models")
    @router.get("/models/status")
    def status() -> dict[str, object]:
        """返回本地资源配置状态和向量服务连接状态。"""
        # 仅公开服务主机名，地址中的凭据、路径和查询参数留在服务端。
        return {
            "external": urlsplit(settings.model_url).hostname if settings.model_key else None,
            "private": urlsplit(settings.private_url).hostname
            if settings.private_key
            else None,
            "internal_external": settings.internal_external,
            "vector": urlsplit(settings.embedding_url).hostname
            if not settings.local_embedding and settings.embeddings_available
            else None,
            "vector_model": settings.embedding_model,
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
