"""提取 IFC 空间及其真实层级，支持导入同一模型的结构化空间清单。"""

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ifcopenshell import entity_instance

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.knowledge.schemas import Fragment, Label, LibraryError


class Space(BaseModel):
    """预提取的空间清单与原始模型共用字段。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    ifc_id: Label
    name: str | None = Field(default=None, max_length=512)
    long_name: str | None = Field(default=None, max_length=512)
    type: str | None = Field(default=None, max_length=512)
    storey: str | None = Field(default=None, max_length=512)


def _storey(space: "entity_instance") -> str | None:
    """沿聚合或空间包含关系向上查找楼层，循环引用时安全停止。"""
    seen: set[int] = set()
    while space.id() not in seen:
        seen.add(space.id())
        if space.is_a("IfcBuildingStorey"):
            return space.Name or space.LongName
        parents = getattr(space, "Decomposes", ()) or ()
        containers = getattr(space, "ContainedInStructure", ()) or ()
        if parents:
            space = parents[0].RelatingObject
        elif containers:
            space = containers[0].RelatingStructure
        else:
            break
    return None


def parse_spaces(data: bytes, *, extracted: bool) -> list[Fragment]:
    """每个空间保留 GlobalId。无解析器时允许用户另行上传真实空间清单。"""
    try:
        if extracted:
            rows = json.loads(data.decode("utf-8-sig"))
            if not isinstance(rows, list):
                raise LibraryError("空间清单应为 JSON 数组")
            spaces = [Space.model_validate(row) for row in rows]
        else:
            import ifcopenshell

            source = data.decode("utf-8-sig").strip()
            if not source.startswith("ISO-10303-21;") or "END-ISO-10303-21;" not in source:
                raise LibraryError("请提交有效的 IFC STEP 文件")
            model = ifcopenshell.file.from_string(source)
            spaces = [
                Space(
                    ifc_id=s.GlobalId,
                    name=s.Name or s.LongName,
                    long_name=s.LongName if s.Name else None,
                    type=s.ObjectType,
                    storey=_storey(s),
                )
                for s in model.by_type("IfcSpace")
            ]
    except ImportError as exc:
        raise LibraryError("缺少 IFC 解析器，可上传预提取的空间清单", 503) from exc
    except (
        ValueError,
        RuntimeError,
        TypeError,
        AttributeError,
        ValidationError,
        IndexError,
    ) as exc:
        raise LibraryError("无法解析空间数据，请核对 IFC 或清单字段") from exc
    if len(spaces) > 20000 or len({s.ifc_id for s in spaces}) != len(spaces):
        raise LibraryError("空间超过 20000 个或 GlobalId 重复")
    return [
        Fragment(
            ifc_id=s.ifc_id,
            name=s.name,
            space_type=s.type,
            storey=s.storey,
            topic=s.type or "建筑空间",
            extraction="空间清单" if extracted else "IFC",
            text=f"空间 {s.name or '未命名'}，类型 {s.type or '未分类'}，楼层 {s.storey or '未提供'}，GlobalId {s.ifc_id}"
            + (f"，空间长名称 {s.long_name}" if s.long_name else ""),
        )
        for s in spaces
    ]
