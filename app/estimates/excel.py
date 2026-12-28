"""测算模板和只读导入预览，中文工作表与网页使用相同字段定义。"""

from datetime import datetime
from io import BytesIO
from typing import Any

from fastapi import Response
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from pydantic import ValidationError

from app.changes.schemas import ChangeError
from app.estimates.schemas import (
    Allowance,
    Bid,
    Document,
    Estimate,
    Factor,
    Line,
    Note,
    Offers,
    Positive,
    Rate,
)
from app.schemas import Name, Record
from app.tools.workbook import read_tables


class Header(Document):
    """仅包含单行方案信息。"""

    area: Positive | None = None
    exclusions: Note = ""


class Component(Record):
    """预期覆盖范围单独声明，整行漏填也能检出。"""

    component: Name


BOOK = {
    "方案": Header,
    "清单": Line,
    "单价": Rate,
    "必需构件": Component,
    "因子": Factor,
    "暂列": Allowance,
}
QUOTES = {"报价": Bid}
LABELS = {
    "name": "名称",
    "change_id": "变更编号",
    "currency": "币种",
    "area": "核算面积 m²",
    "exclusions": "排除项",
    "code": "清单编号",
    "component": "构件",
    "quantity": "数量",
    "spec": "规格",
    "unit": "单位",
    "basis": "计量口径",
    "source": "来源",
    "factor_id": "因子编号",
    "mass_per_m2": "单位面积质量 kg/m²",
    "conversion_ref": "换算依据",
    "price": "单价",
    "quoted": "报价日期",
    "value": "碳因子 kgCO₂e/单位",
    "scope": "核算范围",
    "indicator": "指标",
    "verified": "环境声明已核实",
    "amount": "金额",
    "vendor": "供应商",
    "package_id": "采购包编号",
    "extras": "附加费",
    "weeks": "交期（周）",
    "carbon": "单位碳排 kgCO₂e",
    "carbon_ref": "碳排依据",
    "accepted": "范围一致",
    "review_ref": "技术核对依据",
    "quote_ref": "报价依据",
    "reliability": "可靠性 1–5",
    "supply": "供应风险 1–5",
    "budget": "预算",
    "line_code": "清单编号",
    "estimate_id": "清单版本",
    "cost": "成本",
    "time": "交期",
    "best_cost": "满分总价",
    "best_weeks": "满分周数",
    "best_carbon": "满分碳排",
    "worst_carbon": "零分碳排",
}


def template(bids: bool) -> Response:
    """表头保留机器字段名，中文释义和单位放在批注中。"""
    book = Workbook()
    book.remove(book.active)
    for name, model in (QUOTES if bids else BOOK).items():
        sheet = book.create_sheet(name)
        sheet.freeze_panes = "B2"
        for index, (key, field) in enumerate(model.model_fields.items(), 1):
            cell = sheet.cell(1, index, key)
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="166258")
            info = model.model_json_schema()["properties"][key]
            values = info.get("enum", [])
            hint = "必填" if field.is_required() else "选填"
            cell.comment = Comment(f"{LABELS[key]} · {hint} " + " / ".join(values), "工作台")
            sheet.column_dimensions[cell.column_letter].width = max(18, len(key) + 4)
    stream = BytesIO()
    book.save(stream)
    return Response(
        stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="template.xlsx"'},
    )


def preview(raw: bytes, bids: bool) -> dict[str, Any]:
    """逐行校验，预览所有原始行，错误行保留供网页修订。"""
    models = QUOTES if bids else BOOK
    sheets = read_tables(raw, models)
    errors = []
    for title, rows in sheets.items():
        properties = models[title].model_json_schema()["properties"]
        for idx, row in enumerate(rows, 2):
            for k, v in list(row.items()):
                if isinstance(v, datetime):
                    row[k] = v.date().isoformat()
                elif type(v) in (int, float) and properties[k].get("type") == "string":
                    row[k] = str(v)
            try:
                normalized = models[title].model_validate(row).model_dump(mode="json")
                row.update(normalized)
            except ValidationError as exc:
                errors.append(f"{title} 第 {idx} 行 · {exc.errors()[0]['loc']} 格式或范围错误")
    if bids:
        data = {"bids": sheets.get("报价", [])}
    else:
        if len(sheets.get("方案", [])) != 1:
            raise ChangeError("方案表须填写一行版本信息")
        data = {
            **sheets["方案"][0],
            "lines": sheets.get("清单", []),
            "rates": sheets.get("单价", []),
            "required": [r.get("component", "") for r in sheets.get("必需构件", [])],
            "factors": sheets.get("因子", []),
            "allowances": sheets.get("暂列", []),
        }
    if not errors:
        try:
            model = Offers if bids else Estimate
            data = model.model_validate(data).model_dump(mode="json")
        except ValidationError as exc:
            errors.append(exc.errors()[0]["msg"])
    return {"data": data, "errors": errors, "counts": {k: len(v) for k, v in sheets.items()}}
