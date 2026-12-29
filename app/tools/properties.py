"""从结构化清单和模型中获取有原始定位的构件属性。"""

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ifcopenshell import entity_instance, file
from pydantic import ValidationError

from app.knowledge.schemas import Contract, Fragment, Label, LibraryError
from app.tools.workbook import WorkbookError, read_tables

# 项目常用字段别名统一到可重复执行的规则键，保留原始属性路径。
ALIASES = {
    "firerating": "fire_rating",
    "耐火等级": "fire_rating",
    "耐火极限": "fire_rating",
    "assetclassification": "asset_class",
    "资产分类": "asset_class",
    "maintenanceaccessclearancemm": "clearance",
    "检修净距": "clearance",
    "检修净距mm": "clearance",
    "roomclassification": "space_class",
    "空间分类": "space_class",
    "accessiblefacility": "accessible",
    "无障碍空间": "accessible",
    "accessibilityclearanceconfirmed": "access_confirmed",
    "无障碍净距确认": "access_confirmed",
    "thermaltransmittance": "u_value",
    "传热系数": "u_value",
    "uvalue": "u_value",
    "clearheight": "height",
    "净高": "height",
}


def canonical(key: str) -> str:
    """接受标准属性集、清单字段和中文项目名称。"""
    name = key.split(".")[-1].strip()
    return ALIASES.get(name.lower().replace("_", "").replace(" ", ""), name)


class PropertyRow(Contract):
    """属性表每行对应一个对象的一项属性。"""

    object_id: Label
    category: Label
    storey: str = ""
    parameter: Label
    value: str | bool | float | None = None
    unit: str = ""
    path: str = ""


def workbook(data: bytes) -> list[Fragment]:
    """按稳定对象编号汇集多行属性，沿用上传表格的压缩与公式限制。"""
    try:
        rows = read_tables(data, {"properties": PropertyRow})["properties"]
        groups: dict[str, Fragment] = {}
        for i, raw in enumerate(rows, 2):
            row = PropertyRow.model_validate(raw)
            part = groups.setdefault(
                row.object_id,
                Fragment(
                    ifc_id=row.object_id,
                    topic=row.category,
                    storey=row.storey or None,
                    text=f"{row.category} {row.object_id} {row.storey}",
                    extraction="属性表",
                ),
            )
            key = canonical(row.parameter)
            if (
                part.topic != row.category
                or part.storey != (row.storey or None)
                or key in part.properties
            ):
                raise LibraryError(f"对象 {row.object_id} 存在重复字段或楼层、类别冲突")
            part.properties[key] = {
                "value": row.value,
                "unit": row.unit,
                "path": row.path or row.parameter,
                "origin": f"properties · 导入记录 {i - 1}",
            }
            part.text += (
                f"\n{row.parameter} {row.value if row.value is not None else ''} {row.unit}"
            )
        if not groups:
            raise LibraryError("请填写构件属性表")
        return list(groups.values())
    except (WorkbookError, ValidationError, KeyError) as exc:
        raise LibraryError("请检查 properties 工作表、表头及字段格式") from exc


def components(
    model: "file", storey: Callable[["entity_instance"], str | None]
) -> list[Fragment]:
    """实例属性优先，记录实际来源。属性集中的复杂结构保留为待核验线索。"""
    from ifcopenshell.util.element import get_psets, get_type
    from ifcopenshell.util.unit import calculate_unit_scale

    result: list[Fragment] = []
    scale = calculate_unit_scale(model)
    for kind, label in (
        ("IfcSpace", "空间"),
        ("IfcSlab", "楼板"),
        ("IfcDoor", "门"),
        ("IfcWall", "墙"),
        ("IfcDistributionElement", "机电设备"),
    ):
        for obj in model.by_type(kind):
            props: dict[str, dict[str, object]] = {}
            for element, origin in ((get_type(obj), "类型"), (obj, "实例")):
                if element is None:
                    continue
                for group, items in get_psets(
                    element, should_inherit=False, verbose=True
                ).items():
                    for field, entry in items.items():
                        key = canonical(field)
                        if field == "id" or not isinstance(entry, dict):
                            continue
                        value = entry.get("value")
                        unit = ""
                        if entry.get("value_type") in {
                            "IfcLengthMeasure",
                            "IfcPositiveLengthMeasure",
                        }:
                            prop = model.by_id(entry["id"])
                            if getattr(prop, "Unit", None):
                                unit = "显式单位待核验"
                            elif isinstance(value, (float, int)):
                                value = value * scale
                                unit = "m"
                        if (
                            key == "u_value"
                            and entry.get("value_type") == "IfcThermalTransmittanceMeasure"
                        ):
                            unit = (
                                "W/(m²·K)"
                                if not getattr(model.by_id(entry["id"]), "Unit", None)
                                else "显式单位待核验"
                            )
                        if field.lower().endswith("_mm") and not unit:
                            unit = "mm"
                        props[key] = {
                            "value": value,
                            "unit": unit,
                            "path": group + "." + field,
                            "origin": origin,
                        }
            if kind == "IfcSpace" and obj.ObjectType:
                props.setdefault(
                    "space_class",
                    {"value": obj.ObjectType, "path": "ObjectType", "origin": "实例"},
                )
            if not obj.GlobalId:
                raise LibraryError("构件缺少 GlobalId")
            result.append(
                Fragment(
                    ifc_id=obj.GlobalId,
                    name=obj.Name,
                    topic=label,
                    storey=storey(obj),
                    text=f"{label} {obj.Name or ''} {obj.GlobalId}",
                    properties=props,
                    extraction="IFC",
                )
            )
            if len(result) > 20000:
                raise LibraryError("构件数量超过 20000，请按专业拆分")
    return result
