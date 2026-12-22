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

    @property
    def model_available(self) -> bool:
        """知识问答与扫描页识别需要独立授权，不继承周报的默认行为。"""
        return self.knowledge_ai and bool(self.model_url and self.model_key)

    @property
    def embeddings_available(self) -> bool:
        """只有显式指定服务和模型才向量化原文。"""
        return bool(self.embedding_url and self.embedding_key and self.embedding_model)

    @classmethod
    def from_env(cls) -> "Settings":
        """模型服务必须同时配置地址和凭据，缺省只在本机起草。"""
        path = os.getenv("COORDINATION_DB")
        return cls(
            database=Path(path) if path else ROOT / "data" / "demo.sqlite3",
            demo=not path,
            model_url=os.getenv("COORDINATION_MODEL_URL", ""),
            model_key=os.getenv("COORDINATION_MODEL_KEY", ""),
            knowledge_ai=os.getenv("KNOWLEDGE_AI") == "1",
            embedding_url=os.getenv("KNOWLEDGE_EMBEDDING_URL", ""),
            embedding_model=os.getenv("KNOWLEDGE_EMBEDDING_MODEL", ""),
            embedding_key=os.getenv("KNOWLEDGE_EMBEDDING_KEY", ""),
        )


@dataclass(frozen=True)
class AgentContext:
    """限定一次执行能够访问的数据及统计口径。"""

    as_of: date
    ledger: Ledger
    citations: tuple[Citation, ...] = ()
    outdated: frozenset[str] = frozenset()
