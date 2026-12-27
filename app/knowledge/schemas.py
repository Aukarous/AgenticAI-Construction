"""独立的知识库契约，台账与周报可共享其中的证据快照。"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Label = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Status = Literal["Draft", "Approved", "For Coordination", "Superseded", "Archived"]
Kind = Literal["pdf", "ifc", "json", "xlsx"]


class Contract(BaseModel):
    """拒绝未知输入，避免客户端伪造审核结论或索引状态。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Metadata(Contract):
    """缺漏的资料可以登记，核验通过后才能参与检索。"""

    discipline: str = Field(default="", max_length=80)
    revision: str = Field(default="", max_length=64)
    status: Status = "Draft"
    stage: str = Field(default="", max_length=80)
    date: date
    source: str = Field(default="", max_length=160)
    owner: str = Field(default="", max_length=80)


class Version(Metadata):
    """一次上传对应不可替换的原件和独立的质量检查结果。"""

    id: int
    document_id: int
    code: str
    filename: str
    kind: Kind
    sha256: str
    size: int
    created_at: datetime
    updated_at: datetime
    ready: bool
    current: bool
    problems: list[str]
    chunk_count: int
    version_count: int


class Fragment(Contract):
    """以原始页码或 IFC 全局标识定位，重解析时不按数组序号关联。"""

    text: str
    topic: str
    page: int | None = None
    ifc_id: str | None = None
    name: str | None = None
    space_type: str | None = None
    storey: str | None = None
    properties: dict[str, dict[str, object]] = Field(default_factory=dict)
    extraction: str = "文本"

    @property
    def locator(self) -> str:
        """同一版本内稳定的片段标识。"""
        return f"p:{self.page}" if self.page is not None else f"s:{self.ifc_id}"


class Chunk(Fragment):
    """已落库的原始片段。"""

    id: int
    version_id: int


class EditFragment(Contract):
    """人工修改识别文字后，需要重新进行资料核验。"""

    text: str = Field(min_length=1, max_length=150000)


class Evidence(Contract):
    """摘录连同来源一起返回，便于定位原件和审计历史报告。"""

    chunk_id: int
    version_id: int
    document_id: int
    code: str
    filename: str
    discipline: str
    revision: str
    status: Status
    source: str
    stage: str
    owner: str
    date: date
    topic: str
    page: int | None
    ifc_id: str | None
    storey: str | None
    excerpt: str
    excerpt_start: int = 0
    sha256: str
    extraction: str


class Hit(Evidence):
    """分数用于检索排序，不代表工程结论的置信度。"""

    score: float


class Citation(Evidence):
    """由人工确认的台账问题与固定版本片段的关联。"""

    issue_id: str


class Link(Contract):
    """指定要关联的具体知识片段。"""

    chunk_id: int = Field(gt=0)
    excerpt_start: int = Field(default=0, ge=0, le=150000)


class Search(Contract):
    """本地全文、词向量或混合检索请求。"""

    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=30)
    discipline: str | None = Field(default=None, max_length=80)
    status_in: list[Status] | None = None
    kind: Kind | None = None
    document_id: int | None = Field(default=None, gt=0)
    mode: Literal["keyword", "tfidf", "hybrid", "semantic", "vector"] = "keyword"


class Question(Search):
    """仅在用户主动选择时使用已配置的模型整理解答。"""

    use_model: bool = False


class Answer(Contract):
    """原文和答案分列，缺少依据时拒绝猜测。"""

    answer: str
    citations: list[Hit]
    method: str


class Overview(Contract):
    """当前项目的资料库统计，历史版本单独计数。"""

    documents: int
    versions: int
    ready: int
    review: int
    chunks: int
    model_available: bool
    embeddings_available: bool
    embedding_mode: Literal["local", "remote", "disabled"] = "disabled"
    pending_vectors: int = 0


class LibraryError(Exception):
    """客户端可读的业务异常，绝不将文件系统路径传给浏览器。"""

    def __init__(self, message: str, status: int = 422) -> None:
        """记录供 API 转换的错误状态。"""
        super().__init__(message)
        self.status = status
