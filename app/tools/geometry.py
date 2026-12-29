"""实测几何内核。所有表面先换算到米并平移到同一本地原点，再计算无符号最近距离。"""

import importlib.util
from pathlib import Path
from typing import Any, Iterator

import numpy as np
from numpy.typing import NDArray

Array = NDArray[Any]
Data = dict[str, Any]


def vertices(path: Path) -> Iterator[Array]:
    """按块读有界 PLY 顶点，拒绝缺列、损坏的二进制记录和非有限数据。"""
    with path.open("rb") as stream:
        if stream.readline(16).strip() != b"ply":
            raise ValueError("不是有效的 PLY")
        formats = {
            "float": "f4",
            "double": "f8",
            "float32": "f4",
            "float64": "f8",
            "uchar": "u1",
            "uint8": "u1",
            "int": "i4",
            "ushort": "u2",
            "uint": "u4",
            "short": "i2",
            "char": "i1",
        }
        cols = []
        count = 0
        mode = ""
        for _ in range(256):
            tokens = stream.readline(2048).decode("ascii").strip().split()
            if not tokens:
                raise ValueError("点云文件头损坏")
            if tokens[0] == "format":
                mode = tokens[1]
            if tokens[0] == "element":
                if tokens[1] != "vertex" or count:
                    raise ValueError("请导出仅含顶点的 PLY")
                count = int(tokens[2])
            if tokens[0] == "property":
                if len(tokens) != 3 or tokens[1] not in formats or len(cols) >= 64:
                    raise ValueError("不支持的点云属性")
                cols.append((tokens[2], formats[tokens[1]]))
            if tokens == ["end_header"]:
                break
        else:
            raise ValueError("点云头过长")
        if not 0 < count <= 100_000_000 or mode not in (
            "ascii",
            "binary_little_endian",
            "binary_big_endian",
        ):
            raise ValueError("点云为空、过大或格式不受支持")
        names = [x[0] for x in cols]
        if not {"x", "y", "z"} <= set(names):
            raise ValueError("缺少 XYZ")
        dtype = np.dtype(cols).newbyteorder(">" if mode == "binary_big_endian" else "<")
        for start in range(0, count, 32768):
            n = min(32768, count - start)
            if mode == "ascii":
                block = np.loadtxt(stream, max_rows=n, ndmin=2, comments=None)
                if block.shape != (n, len(cols)):
                    raise ValueError("点数或列数不符")
                pts = block[:, [names.index(c) for c in "xyz"]]
            else:
                raw = np.fromfile(stream, dtype=dtype, count=n)
                pts = np.column_stack([raw[c] for c in "xyz"]).astype(float)
            if len(pts) != n or not np.isfinite(pts).all():
                raise ValueError("顶点记录缺失或坐标无效")
            yield pts
        if stream.read(128).strip():
            raise ValueError("实际点数与文件头不一致")


def slabs(path: Path, guids: list[str]) -> list[Data]:
    """IfcOpenShell 默认输出米，使用完整世界变换和实际三角表面。"""
    import ifcopenshell
    import ifcopenshell.geom
    import ifcopenshell.util.unit

    model = ifcopenshell.file.from_string(path.read_text(encoding="utf-8-sig"))
    if not ifcopenshell.util.unit.get_project_unit(model, "LENGTHUNIT"):
        raise ValueError("缺少 IFC 长度单位")
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    targets = []
    for guid in guids:
        element = model.by_guid(guid)
        if not element.is_a("IfcSlab"):
            raise ValueError("范围中存在非楼板对象")
        shape = ifcopenshell.geom.create_shape(settings, element)
        xyz = np.asarray(shape.geometry.verts).reshape(-1, 3)
        indices = np.asarray(shape.geometry.faces).reshape(-1, 3)
        if not len(indices) or not np.isfinite(xyz).all():
            raise ValueError("楼板没有可核算表面")
        triangles = xyz[indices]
        normal = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        # 利用闭合网格向上投影面积消除旋转包围盒对覆盖率的放大。
        area = float(np.maximum(normal[:, 2], 0).sum() / 2)
        if area <= 0:
            raise ValueError("楼板投影面积为零")
        targets.append(
            dict(
                guid=guid,
                name=element.Name or guid,
                triangles=triangles,
                area=area,
                low=xyz.min(axis=0),
                high=xyz.max(axis=0),
            )
        )
    return targets


def squared(p: Array) -> Array:
    """计算逐行的平方长度，避免构造点数平方级的中间矩阵。"""
    return np.einsum("ij,ij->i", p, p)


def nearest(points: Array, targets: list[Data], radius: float) -> tuple[Array, Array]:
    """对包围盒内候选点做平面投影，投影在外时取三条边上的最近点。"""
    best = np.full(len(points), np.inf)
    owner = np.full(len(points), -1)
    for idx, t in enumerate(targets):
        mask = np.flatnonzero(
            ((points >= t["low"] - radius) & (points <= t["high"] + radius)).all(axis=1)
        )
        if not len(mask):
            continue
        group = points[mask]
        for a, b, c in t["triangles"]:
            n = np.cross(b - a, c - a)
            norm = n @ n
            if norm <= 1e-24:
                continue
            delta = group - a
            gap = (delta @ n) ** 2 / norm
            inside = np.ones(len(group), dtype=bool)
            edge = np.full(len(group), np.inf)
            for u, v in ((a, b), (b, c), (c, a)):
                vec = v - u
                rel = group - u
                inside &= rel @ np.cross(n, vec) >= 0
                x = np.clip((rel @ vec) / (vec @ vec), 0, 1)
                edge = np.minimum(edge, squared(rel - x[:, None] * vec))
            value = np.where(inside, gap, edge)
            better = value < best[mask]
            best[mask[better]] = value[better]
            owner[mask[better]] = idx
    return owner, np.sqrt(best)


def inspect(model: Path, scan: Path, job: Data) -> Data:
    """一次构建全局索引，逐块归属；分位数使用原始距离，展示值最后舍入。"""
    rules = job["rules"]
    targets = slabs(model, job["guids"])
    engine = job["engine"]
    fast = engine == "open3d" or (engine == "auto" and importlib.util.find_spec("open3d"))
    origin = targets[0]["low"]
    ids = {}
    if fast:
        import open3d as o3d

        scene = o3d.t.geometry.RaycastingScene(nthreads=2)
        for i, target in enumerate(targets):
            tri = target["triangles"] - origin
            tag = scene.add_triangles(
                tri.reshape(-1, 3).astype("float32"),
                np.arange(tri.size // 3, dtype="uint32").reshape(-1, 3),
            )
            ids[tag] = i
    elif sum(len(t["triangles"]) for t in targets) > 5000:
        raise ValueError("大模型请安装几何扩展或缩小范围")
    radius = rules["radius"] / 1000
    cell = rules["grid"]
    count = ignored = 0
    for t in targets:
        t.update(samples=[], cells={}, hot={}, extreme=-1.0)
    for pts in vertices(scan):
        if job["unit"] == "mm":
            pts /= 1000
        count += len(pts)
        if fast:
            local = (pts - origin).astype("float32")
            result = scene.compute_closest_points(local, nthreads=2)
            tags = result["geometry_ids"].numpy()
            owner = np.asarray([ids.get(x, -1) for x in tags])
            distances = np.linalg.norm(local - result["points"].numpy(), axis=1).astype(float)
        else:
            owner, distances = nearest(pts, targets, radius)
        keep = (distances < radius) & (owner >= 0)
        ignored += int((~keep).sum())
        for i in np.unique(owner[keep]):
            t = targets[i]
            hit = keep & (owner == i)
            values = distances[hit] * 1000
            cloud = pts[hit]
            t["samples"].append(values)
            worst = int(values.argmax())
            if values[worst] > t["extreme"]:
                t.update(extreme=float(values[worst]), focus=cloud[worst].tolist())
            coords = np.floor((cloud[:, :2] - t["low"][:2]) / cell).astype(int)
            end = np.ceil((t["high"][:2] - t["low"][:2]) / cell).astype(int) - 1
            coords = np.clip(coords, 0, np.maximum(end, 0))
            for (x, y), d in zip(coords, values, strict=True):
                slot = (int(x), int(y))
                t["cells"][slot] = max(t["cells"].get(slot, 0), float(d))
                if len(t["cells"]) > 200000:
                    raise ValueError("网格过密，请增大网格尺寸")
    if ignored == count:
        raise ValueError("全部点落在归属范围外，请核对坐标、单位及配准")
    rows = []
    for t in targets:
        values = np.concatenate(t["samples"]) if t["samples"] else np.empty(0)
        density = len(values) / (t["area"] * rules["density"])
        # 边缘网格按与外包矩形的实际交集计量，避免不足整格时高估覆盖。
        extent = t["high"] - t["low"]
        filled = sum(
            min(cell, extent[0] - x * cell) * min(cell, extent[1] - y * cell)
            for x, y in t["cells"]
        )
        grid = min(1, float(filled / t["area"]))
        cov = {"grid": grid, "density": density, "both": min(grid, density)}[rules["basis"]]
        q = float(np.quantile(values, 0.98)) if len(values) else None
        status = (
            "insufficient"
            if not len(values) or cov < rules["coverage"]
            else "breach"
            if q > rules["limit"]
            else "within"
        )
        focus = t.get("focus", ((t["low"] + t["high"]) / 2).tolist())
        rows.append(
            dict(
                guid=t["guid"],
                component=t["name"],
                area=t["area"],
                points=len(values),
                coverage=cov,
                density=density,
                grid=grid,
                p98=round(q, 1) if q is not None else None,
                raw_p98=q,
                status=status,
                view={"target": focus, "eye": [focus[0], focus[1] - 6, focus[2] + 4]},
                extent=extent.tolist(),
                cells=[[x, y, round(d, 2)] for (x, y), d in sorted(t["cells"].items())],
            )
        )
    return {
        "engine": "open3d" if fast else "numpy",
        "points": count,
        "excluded": ignored,
        "elements": rows,
    }
