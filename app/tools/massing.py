"""体量面积口径、轮廓和逐项约束核对。"""

from itertools import product
from math import prod
from typing import Any

from pydantic import ValidationError
from shapely.geometry import box, mapping

from app.changes.schemas import ChangeError
from app.design.schemas import Batch, Option
from app.feasibility.schemas import Brief, Rules
from app.tools.site import Layers


def expand(batch: Batch) -> list[Option]:
    """计算笛卡尔积规模后再展开，组合生成不得沿用专项测算。"""
    count = len(batch.options) * prod(len(values) for values in batch.grid.values())
    if not 1 <= count <= 500 or any(len(set(v)) != len(v) for v in batch.grid.values()):
        raise ChangeError("请提供互异参数，组合数须为 1 至 500")
    output = []
    for seed in batch.options:
        if batch.grid and (
            seed.cost_id or seed.carbon_id or seed.estimate_id or seed.daylight is not None
        ):
            raise ChangeError("组合变化后请逐方案关联专项依据")
        for i, values in enumerate(product(*batch.grid.values()), 1):
            item = {**seed.model_dump(), **dict(zip(batch.grid, values))}
            if batch.grid:
                item["name"] = f"{seed.name}-{i}"
            try:
                output.append(Option.model_validate(item))
            except ValidationError as exc:
                raise ChangeError(f"组合 {i} 的楼层或尺寸无效") from exc
    if len({v.name for v in output}) != count:
        raise ChangeError("同批方案名称不能重复")
    return output


def calculate(v: Option, b: Brief, rules: Rules, shapes: Layers) -> dict[str, Any]:
    """分开计算地上建筑面积、内部面积和净面积，空值不作零处理。"""
    upper = v.floors - v.podium
    tower = v.width * v.depth
    base = (v.base_width or 0) * (v.base_depth or 0)
    # 矩形同心叠放时占地按并集计算，避免长短边交错时多计角部。
    shared = min(v.width, v.base_width or 0) * min(v.depth, v.base_depth or 0)
    footprint = base + (tower - shared if upper else 0)
    gross = upper * tower + base * v.podium
    counted = upper * tower + (base * v.podium if b.count_podium else 0)
    height = upper * b.storey + v.podium * b.podium_height
    gia = gross * v.internal_ratio if v.internal_ratio else None
    net = None
    if gia and (not upper or v.core is not None) and (not v.podium or v.base_core is not None):
        if (
            upper
            and (v.core or 0) >= tower * v.internal_ratio
            or v.podium
            and (v.base_core or 0) >= base * v.internal_ratio
        ):
            raise ChangeError(v.name + " 核心筒超过单层内部面积")
        net = gia - upper * (v.core or 0) - v.podium * (v.base_core or 0)
    area = {"建筑面积": gross, "总内部面积": gia, "净使用面积": net}[b.basis]
    if (
        set(v.uses) - b.targets.keys()
        or area is not None
        and sum(v.uses.values()) > area + 1e-6
    ):
        raise ChangeError(v.name + " 业态未登记或分配超过所选口径面积")
    target = sum(b.targets.values())
    gaps = []
    warnings = []
    if area is None:
        gaps.append("缺内部面积系数或核心筒面积")
    if b.targets.keys() != v.uses.keys():
        gaps.append("业态面积分配未齐")
    if v.irregular or v.split:
        gaps.append("复杂轮廓仅用外包矩形估算，需核实真实面积和退界")
    if v.public is None:
        gaps.append("公共空间待核实")
    if v.public is not None and v.public + footprint > b.area + 1e-6:
        warnings.append("地面公共空间与建筑占地合计超出用地")
    if (
        v.transfer
        or v.split
        or v.irregular
        or v.cores > 1
        or v.aligned is False
        or v.podium
        and upper
        and (v.width > (v.base_width or 0) or v.depth > (v.base_depth or 0))
    ):
        warnings.append("转换、多核、异形或上下层错位，请复核传力路径和材料增量")
    if v.aligned is None:
        gaps.append("需确认上下层对齐条件")
    setback = v.setback
    receptors = []
    plan = None
    # 方案占位按经验筛查，不能直接推定为专项结论。
    if b.area < footprint:
        warnings.append("建筑占地超出任务书面积")
    if shapes["parcel"]:
        parcel = shapes["parcel"][0][1]
        left, bottom = parcel.bounds[:2]
        x, y = left + v.x, bottom + v.y
        contour = box(x, y, x + v.width, y + v.depth)
        if v.podium:
            dx, dy = ((v.base_width or 0) - v.width) / 2, ((v.base_depth or 0) - v.depth) / 2
            podium = box(x - dx, y - dy, x + v.width + dx, y + v.depth + dy)
            contour = podium.union(contour) if upper else podium
        footprint = contour.area
        plan = mapping(contour)
        if not parcel.covers(contour):
            warnings.append("轮廓越过地块红线")
            setback = 0
        else:
            setback = parcel.boundary.distance(contour)
        for label, poly in shapes["sensitive"]:
            distance = poly.distance(contour)
            receptors.append(
                dict(
                    name=label,
                    distance=distance,
                    margin=distance - height * b.daylight_factor if b.daylight_factor else None,
                )
            )
    if receptors and not b.daylight_factor and v.daylight is None:
        gaps.append("缺项目采光筛查系数或专项报告")
    if v.daylight is None and not receptors:
        gaps.append("缺敏感受体位置或采光报告")
    if any(r["margin"] is not None and r["margin"] < 0 for r in receptors):
        warnings.append("经验筛查存在采光风险，需专项论证")
    metrics = dict(
        floors=v.floors,
        height=height,
        area=area,
        setback=setback,
        public=v.public,
        far=counted / b.area,
        coverage=100 * footprint / b.area,
        daylight=v.daylight,
    )
    checks = []
    for rule in rules.rules:
        value = metrics[rule.metric]
        if (
            rule.subject not in ("全地块", b.zone, v.name)
            or rule.above is not None
            and v.floors <= rule.above
        ):
            status = "不适用"
        elif value is None:
            status = "缺证"
            gaps.append(rule.metric + " 缺证")
        elif value >= rule.limit if rule.op == "min" else value <= rule.limit:
            status = "满足"
        elif rule.mode == "硬约束":
            status = "冲突"
        else:
            status = "待论证"
        if rule.exception and status == "冲突":
            warnings.append("请核实例外适用性：" + rule.exception)
        checks.append(dict(**rule.model_dump(), actual=value, status=status))
    return dict(
        name=v.name,
        metrics=metrics,
        checks=checks,
        gaps=gaps,
        warnings=warnings,
        plan=plan,
        receptors=receptors,
        footprint=footprint,
        gross=gross,
        gia=gia,
        net=net,
        counted=counted,
        delta=None if area is None else area - target,
        use_delta={k: v.uses[k] - t if k in v.uses else None for k, t in b.targets.items()},
        section=[v.podium * b.podium_height, height],
        carbon_hint="复核转换及附加构件用量" if warnings else "按清单核算材料用量",
    )
