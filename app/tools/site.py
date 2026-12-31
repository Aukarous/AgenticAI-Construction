"""在同一米制平面内检查场地，并保留调查事实与空间推断的区别。"""

from typing import Any

from shapely.errors import GEOSException
from shapely.geometry import Polygon, mapping, shape

from app.changes.schemas import ChangeError
from app.feasibility.schemas import Brief, Site

Layers = dict[str, list[tuple[str, Polygon]]]


def layers(site: Site) -> Layers:
    """读取单地块及可选叠加面，拒绝混用经纬度或不同坐标系。"""
    result: Layers = {"parcel": [], "flood": [], "sensitive": [], "access": []}
    if not site.geojson:
        return result
    doc = site.geojson
    try:
        if (
            any(k in site.crs.lower() for k in ("4326", "经纬", "degree", "wgs84"))
            or doc.get("type") != "FeatureCollection"
            or doc.get("crs", site.crs) != site.crs
        ):
            raise ValueError
        features = doc["features"]
        if not isinstance(features, list) or not 1 <= len(features) <= 200:
            raise ValueError
        for item in features:
            props = item["properties"]
            if (
                props.get("crs", site.crs) != site.crs
                or item["type"] != "Feature"
                or item["geometry"]["type"] != "Polygon"
            ):
                raise ValueError
            rings = item["geometry"]["coordinates"]
            if (
                not isinstance(rings, list)
                or not rings
                or any(
                    not isinstance(ring, list)
                    or len(ring) < 4
                    or ring[0] != ring[-1]
                    or any(
                        not isinstance(pt, list)
                        or len(pt) != 2
                        or not all(type(n) in (int, float) and -1e9 <= n <= 1e9 for n in pt)
                        for pt in ring
                    )
                    for ring in rings
                )
            ):
                raise ValueError
            poly = shape(item["geometry"])
            if (
                not isinstance(poly, Polygon)
                or not poly.is_valid
                or poly.is_empty
                or poly.has_z
                or poly.length > 1e8
                or sum(len(r.coords) for r in [poly.exterior, *poly.interiors]) > 3000
            ):
                raise ValueError
            name = props["name"]
            if not isinstance(name, str) or not name.strip() or len(name) > 80:
                raise ValueError
            result[props["kind"]].append((name, poly))
        if len(result["parcel"]) != 1:
            raise ValueError
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, GEOSException) as exc:
        raise ChangeError("请提供同一米制坐标系的有效多边形，含一个地块及具名图层") from exc
    return result


def feasibility(brief: Brief, site: Site) -> dict[str, Any]:
    """按真实交叠和统计日分列风险。接触边界不等于有通行宽度。"""
    shapes = layers(site)
    risks = [
        v.model_dump(mode="json") for v in site.surveys if v.region in (brief.zone, "全地块")
    ]

    def flag(
        topic: str, region: str, status: str, advice: str, discipline: str, **facts: object
    ) -> None:
        """保留建议专业和地理对象编号。"""
        risks.append(
            dict(
                topic=topic,
                region=region,
                status=status,
                source=site.source,
                advice=advice,
                discipline=discipline,
                **facts,
            )
        )

    area = None
    if shapes["parcel"]:
        name, parcel = shapes["parcel"][0]
        area = round(parcel.area, 4)
        if abs(area - brief.area) > 0.01:
            flag("用地面积", name, "待论证", "复核任务书面积与地块面积", "测绘", value=area)
        for kind, topic, role in [
            ("flood", "洪水", "水务"),
            ("access", "后勤", "交通"),
            ("sensitive", "采光", "建筑"),
        ]:
            for label, poly in shapes[kind]:
                overlap = parcel.intersection(poly)
                value = round(overlap.area, 4)
                if kind == "sensitive":
                    flag(
                        topic,
                        label,
                        "待论证",
                        "逐方案核对距离及专项报告",
                        role,
                        distance=parcel.distance(poly),
                    )
                else:
                    warning = bool(overlap.area) if kind == "flood" else not overlap.area
                    flag(
                        topic,
                        label,
                        "待论证" if warning else "满足",
                        "核实防洪标高" if kind == "flood" else "核实接驳宽度和转弯半径",
                        role,
                        area=value,
                        intersection=mapping(overlap),
                    )
    for topic, role in [
        ("高度与体量", "规划"),
        ("采光", "建筑"),
        ("洪水", "水务"),
        ("后勤", "交通"),
    ]:
        if not any(r["topic"] == topic for r in risks):
            flag(topic, brief.zone, "缺证", "补充" + topic + "依据", role)
    cases = []
    for v in site.market:
        months = (
            (brief.as_of.year - v.date.year) * 12
            + brief.as_of.month
            - v.date.month
            - (brief.as_of.day < v.date.day)
        )
        status = (
            "未来"
            if v.date > brief.as_of
            else "过期"
            if months > brief.freshness_months
            or months == brief.freshness_months
            and brief.as_of.day > v.date.day
            else "近期"
        )
        cases.append({**v.model_dump(mode="json"), "status": status, "months": months})
    return dict(area=area, risks=risks, market=sorted(cases, key=lambda x: x["distance_km"]))
