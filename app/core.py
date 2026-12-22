"""配置只在创建应用时读取，智能体不持有数据库写入权限。"""

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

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

    @classmethod
    def from_env(cls) -> "Settings":
        """模型服务必须同时配置地址和凭据，缺省只在本机起草。"""
        path = os.getenv("COORDINATION_DB")
        return cls(
            database=Path(path) if path else ROOT / "data" / "demo.sqlite3",
            demo=not path,
            model_url=os.getenv("COORDINATION_MODEL_URL", ""),
            model_key=os.getenv("COORDINATION_MODEL_KEY", ""),
        )


@dataclass(frozen=True)
class AgentContext:
    """限定一次执行能够访问的数据及统计口径。"""

    as_of: date
    ledger: Ledger
