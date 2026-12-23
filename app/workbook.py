"""兼容已有台账导入调用。"""

from app.tools.workbook import MAX_BYTES, WorkbookError, parse_workbook

__all__ = ["MAX_BYTES", "WorkbookError", "parse_workbook"]
