"""逐页抽取 PDF，识别主题，页码从一开始。"""

from threading import Lock

from app.core import Settings
from app.knowledge.models import recognize
from app.knowledge.schemas import Fragment, LibraryError

# 仅在锁内调用非线程安全的解析器，模型请求留在锁外。
_PDF_LOCK = Lock()
TOPICS = {
    "建筑高度": ("建筑高度", "限高", "天际线", "height", "skyline", "storeys"),
    "建筑退界": ("退线", "退界", "建筑退让", "setback"),
    "日照采光": ("日照", "采光", "daylight", "sunlight"),
    "土地用途": ("用地性质", "用地功能", "land use", "active frontage"),
    "停车与交通": ("停车", "车库", "车道", "parking", "servicing"),
    "公共空间": ("公共空间", "开放空间", "public realm", "open space"),
    "可持续性": ("绿色建筑", "节能", "碳排放", "sustainability", "net zero", "embodied carbon"),
    "前期规划意见": ("规划意见", "规划咨询", "pre-application"),
    "消防安全": ("消防", "防火", "疏散", "fire safety"),
    "机电协调": ("风管", "桥架", "机电", "管线", "duct"),
}


def topic(text: str) -> str:
    """按命中关键词数量打标签，未命中保留通用分类。"""
    lowered = text.lower()
    # 短标题优先于正文交叉引用，避免退界条款因提到建筑高度而被错分。
    heading = lowered.partition("\n")[0].strip()
    if len(heading) > 100:
        heading = ""
    scores = {
        k: sum((word in lowered) + 5 * (word in heading) for word in words)
        for k, words in TOPICS.items()
    }
    return max(scores, key=scores.get) if any(scores.values()) else "综合资料"


def parse_pdf(data: bytes, settings: Settings, vision: bool = False) -> list[Fragment]:
    """优先提取本地文本，按用户选择识别扫描页，限制渲染规模。"""
    import pymupdf

    if not data.startswith(b"%PDF-"):
        raise LibraryError("文件内容不是 PDF")
    parts: list[Fragment] = []
    scans: dict[int, bytes] = {}
    try:
        with _PDF_LOCK, pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass or not 1 <= len(doc) <= 1000:
                raise LibraryError("请提交未加密且不超过 1000 页的 PDF")
            total = 0
            for page in doc:
                text = page.get_text(sort=True).strip()
                total += len(text)
                if total > 5_000_000 or len(text) > 150_000:
                    raise LibraryError("文档文本量过大，请拆分文件")
                if not text and vision:
                    if len(scans) >= 10:
                        raise LibraryError("单次最多识别 10 张扫描页，请拆分文件")
                    zoom = min(2, 1800 / max(page.rect.width, page.rect.height, 1))
                    scans[page.number] = page.get_pixmap(
                        matrix=pymupdf.Matrix(zoom, zoom)
                    ).tobytes("png")
                parts.append(Fragment(page=page.number + 1, text=text, topic=topic(text)))
    except LibraryError:
        raise
    except (RuntimeError, ValueError, TypeError, OverflowError) as exc:
        raise LibraryError("PDF 无法读取，请检查文件是否损坏") from exc
    if not scans:
        return parts
    # 同批所有页面由同一个许可绑定。客户端无法补充未选定的页。
    import hashlib

    from app.governance.gate import batch_verified, outbound

    pages = {str(k + 1): hashlib.sha256(v).hexdigest() for k, v in scans.items()}
    with outbound(settings, "扫描识别", settings.vision_model, pages) as destination:
        token = batch_verified.set(destination)
        try:
            return _ocr(parts, scans, settings)
        finally:
            batch_verified.reset(token)


def _ocr(parts: list[Fragment], scans: dict[int, bytes], settings: Settings) -> list[Fragment]:
    """在本批获准范围内逐页识别，保留原页码。"""
    for i, image in scans.items():
        text = recognize(settings, image)
        parts[i] = Fragment(
            page=i + 1, text=text, topic=topic(text), extraction=settings.vision_model
        )
    return parts
