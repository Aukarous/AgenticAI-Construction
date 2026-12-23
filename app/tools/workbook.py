"""将小型 Excel 台账转换成与 JSON 接口相同的数据结构。"""

from io import BytesIO
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from pydantic import BaseModel, ValidationError

from app.schemas import ImportBatch, Issue, Rfi

MAX_BYTES = 2 * 1024 * 1024


class WorkbookError(Exception):
    """文件无法识别或违反台账约定，允许将提示直接反馈给提交人。"""


def parse_workbook(data: bytes) -> ImportBatch:
    """解析 issues、rfis 工作表，拒绝公式、错误单元格和重复列。

    Args:
        data: 已限制大小的工作簿二进制内容。

    Returns:
        通过字段、日期及条数校验的批次。

    Raises:
        WorkbookError: 文件不是可用的台账或超过处理上限。
    """
    try:
        return ImportBatch.model_validate(read_tables(data, {"issues": Issue, "rfis": Rfi}))
    except ValidationError as exc:
        first = exc.errors()[0]["loc"]
        field = ".".join(map(str, first)) or "记录数量"
        raise WorkbookError(f"请检查 {field} 的内容、日期和状态") from exc


def read_tables(
    data: bytes, sheets: dict[str, type[BaseModel]]
) -> dict[str, list[dict[str, object]]]:
    """按白名单读取工作表，台账、专业参数和供应商共享解压与公式限制。"""
    if len(data) > MAX_BYTES:
        raise WorkbookError("工作簿超过 2 MiB")
    records: dict[str, list[dict[str, object]]] = {}
    try:
        # 先限制解压规模，再以只读模式逐行处理，不保留外部链接。
        with ZipFile(BytesIO(data)) as archive:
            files = archive.infolist()
            if len(files) > 200 or sum(item.file_size for item in files) > 12 * 1024 * 1024:
                raise WorkbookError("工作簿解压后过大，请拆分文件")
        book = load_workbook(BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            if not book.sheetnames or set(book.sheetnames) - sheets.keys():
                raise WorkbookError("工作表名称仅限 " + " 和 ".join(sheets))
            for sheet in book.worksheets:
                model = sheets[sheet.title]
                sheet.reset_dimensions()
                rows = sheet.iter_rows()
                keys = [str(cell.value).strip() for cell in next(rows, ())]
                if (
                    not keys
                    or len(set(keys)) != len(keys)
                    or set(keys) - model.model_fields.keys()
                ):
                    raise WorkbookError(f"{sheet.title} 表头缺失、有重复或含未知字段")
                records[sheet.title] = []
                for index, row in enumerate(rows, 2):
                    if index > 1001 or len(row) > len(keys):
                        raise WorkbookError(f"{sheet.title} 第 {index} 行超出范围")
                    if any(cell.data_type in ("f", "e") for cell in row):
                        raise WorkbookError(f"{sheet.title} 第 {index} 行含公式或错误值")
                    values = {
                        key: cell.value
                        for key, cell in zip(keys, row)
                        if cell.value is not None
                    }
                    if values:
                        records[sheet.title].append(values)
        finally:
            book.close()
        return records
    except (
        BadZipFile,
        ParseError,
        OSError,
        ValueError,
        LookupError,
        TypeError,
        OverflowError,
        RuntimeError,
    ) as exc:
        raise WorkbookError("无法读取工作簿，请检查文件格式") from exc
