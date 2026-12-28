"""配置只在创建应用时读取，智能体不持有数据库写入权限。"""

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from app.knowledge.schemas import Citation
from app.schemas import Ledger

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    """一个数据库对应一个项目，显式指定数据文件时默认不写演示数据。"""

    database: Path
    demo: bool = False
    model_url: str = ""
    model_key: str = field(default="", repr=False)
    text_model: str = "gpt-6-luna"
    vision_model: str = "gpt-6.1-terra"
    knowledge_ai: bool = False
    embedding_url: str = ""
    embedding_model: str = ""
    embedding_key: str = field(default="", repr=False)
    summary_ai: bool = True
    local_embedding: bool = False
    openai_native: bool = False
    qdrant_collection: str = "engineering_knowledge_v1"

    internal_external: bool = False
    private_url: str = ""
    private_key: str = field(default="", repr=False)

    @property
    def external_available(self) -> bool:
        """外部服务地址和密钥必须成对配置。"""
        return bool(self.model_url and self.model_key)

    @property
    def private_available(self) -> bool:
        """私有服务使用独立地址和凭据，不借用外部密钥。"""
        return bool(self.private_url and self.private_key)

    @property
    def model_available(self) -> bool:
        """功能开关控制问答和识别，实际目标由发送策略决定。"""
        return self.knowledge_ai and (self.external_available or self.private_available)

    @property
    def embeddings_available(self) -> bool:
        """只有显式指定服务和模型才向量化原文。"""
        if self.local_embedding:
            from app.knowledge.local_embedding import MODEL_HOME

            return (MODEL_HOME / "model.onnx").is_file() and (
                MODEL_HOME / "tokenizer.json"
            ).is_file()
        return bool(self.embedding_url and self.embedding_key and self.embedding_model)

    @classmethod
    def from_env(cls) -> "Settings":
        """模型服务必须同时配置地址和凭据，缺省只在本机起草。"""
        path = os.getenv("COORDINATION_DB")
        custom_url = os.getenv("COORDINATION_MODEL_URL", "")
        custom_key = os.getenv("COORDINATION_MODEL_KEY", "")
        openai_key = os.getenv("OPENAI_API_KEY", "")
        custom_requested = bool(custom_url or custom_key)
        model_url = (
            custom_url if custom_requested else "https://api.openai.com/v1/chat/completions"
        )
        model_key = custom_key if custom_requested else openai_key
        ai_env = os.getenv("KNOWLEDGE_AI")
        private_url = os.getenv("PROJECT_PRIVATE_URL", "")
        private_key = os.getenv("PROJECT_PRIVATE_KEY", "")
        private_ready = bool(private_url and private_key)
        return cls(
            database=Path(path) if path else ROOT / "data" / "demo.sqlite3",
            demo=not path,
            internal_external=os.getenv("PROJECT_ALLOW_INTERNAL") == "1",
            private_url=private_url,
            private_key=private_key,
            model_url=model_url,
            model_key=model_key,
            knowledge_ai=ai_env == "1"
            if ai_env is not None
            else bool(model_key or private_ready),
            embedding_url=os.getenv("KNOWLEDGE_EMBEDDING_URL", ""),
            embedding_model=os.getenv("KNOWLEDGE_EMBEDDING_MODEL", ""),
            embedding_key=os.getenv("KNOWLEDGE_EMBEDDING_KEY", ""),
            summary_ai=custom_requested or private_ready,
            local_embedding=os.getenv("KNOWLEDGE_LOCAL_EMBEDDING", "1") == "1",
            openai_native=not custom_requested,
            qdrant_collection=os.getenv("QDRANT_COLLECTION", "engineering_knowledge_v1"),
        )


@dataclass(frozen=True)
class AgentContext:
    """限定一次执行能够访问的数据及统计口径。"""

    as_of: date
    ledger: Ledger
    citations: tuple[Citation, ...] = ()
    outdated: frozenset[str] = frozenset()
