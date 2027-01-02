"""规划方案规则、历史和变更集成回归。"""

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.core import Settings
from app.main import create_app

Data = dict[str, Any]
BRIEF = dict(
    name="东区",
    zone="地块一",
    area=10000,
    as_of="2026-04-08",
    basis="建筑面积",
    targets={"商务": 2000},
    storey=3,
    podium_height=4,
)
RULES = dict(
    name="规划依据",
    rules=[
        dict(metric="height", op="max", limit=16, mode="硬约束", source="规划条件第 5 条"),
        dict(metric="public", op="min", limit=100, mode="需论证", above=4, source="场地说明"),
    ],
)
SITE = dict(
    name="场地",
    source="勘察",
    crs="局部米制",
    surveys=[
        dict(
            topic=t,
            region="地块一",
            status="满足",
            source="专项报告",
            advice="归档",
            discipline="建筑",
        )
        for t in ["洪水", "采光", "后勤"]
    ],
)
SEED = dict(
    name="塔楼",
    width=20,
    depth=20,
    floors=5,
    core=20,
    internal_ratio=0.9,
    public=200,
    aligned=True,
    uses={"商务": 1200},
    daylight=10,
    daylight_source="专项报告",
)


def post(client: TestClient, path: str, data: Data) -> Data | int | list[Data]:
    """走真实服务路由并提供可定位的失败说明。"""
    response = client.post("/api/v1/" + path, json=data)
    assert response.is_success, (path, response.text[:600])
    return response.json()


def prepare(client: TestClient) -> int:
    """登记一组可复算的合成样例。"""
    return post(
        client,
        "feasibility/runs",
        dict(
            brief_id=post(client, "feasibility/briefs", BRIEF),
            rules_id=post(client, "feasibility/constraint-sets", RULES),
            site_id=post(client, "feasibility/sites/import", SITE),
        ),
    )["id"]


def test_roundtrip(tmp_path: Path) -> None:
    """冻结两个方向、变更草稿、重试与失效后回看。"""
    with TestClient(create_app(Settings(tmp_path / "study.db", demo=True))) as c:
        key = prepare(c)
        options = [{**SEED, "name": str(i), "floors": i} for i in [4, 5, 6]]
        batch = post(c, "design/batches", dict(run_id=key, options=options))
        result = post(c, "design/comparisons", dict(batch_id=batch["id"]))
        assert result["data"]["ranking"] == ["5", "4"], result["data"]["rows"][0]
        assert result["data"]["rows"][-1]["group"] == "冲突"
        selected = post(
            c,
            "design/selections",
            dict(comparison_id=result["id"], names=["4", "5"], reason="面积接近目标"),
        )
        link = f"design/selections/{selected['id']}/change-draft"
        pair = dict(before="4", after="5")
        change = post(c, link, pair)["id"]
        assert post(c, link, pair)["id"] == change
        run = post(c, f"changes/{change}/runs", dict(agents=["planning_risk"]))
        assert run["context"]["analyses"]["planning_risk"]["id"]
        case = post(
            c,
            "evaluation/cases",
            dict(
                workflow="design", source=result["id"], subject="5", expected={"status": "入围"}
            ),
        )
        trial = post(
            c,
            "evaluation/scenarios",
            dict(
                name="替换方向",
                change=change,
                run=run["id"],
                samples=[case["id"]],
                note="同批次比选",
            ),
        )
        evidence = post(c, f"evaluation/scenarios/{trial['id']}/runs", {})
        assert not any("方向" in issue for issue in evidence["stages"][0]["issues"])
        post(c, "feasibility/briefs", {**BRIEF, "area": 12000})
        old = c.get("/api/v1/design/comparisons/" + str(result["id"])).json()
        assert old["data"] == result["data"]
        assert set(old["stale"]) == {"4", "5", "6"}
        assert (
            c.post("/api/v1/design/comparisons", json={"batch_id": batch["id"]}).status_code
            == 409
        )


def test_money_and_evidence(tmp_path: Path) -> None:
    """专业台账、几何定位、资料版本和提取回读。"""
    from test_knowledge import pdf, upload
    from test_ledger import book

    with TestClient(create_app(Settings(tmp_path / "study.db", demo=True))) as c:
        key = prepare(c)
        estimate = post(c, "estimates", {**book(), "area": 2000})["id"]
        cost = post(c, f"estimates/{estimate}/cost", {})["id"]
        carbon = post(c, f"estimates/{estimate}/carbon", {})["id"]
        row = {**SEED, "cost_id": cost, "carbon_id": carbon}
        record = post(c, "design/batches", dict(run_id=key, options=[row]))
        data = record["data"]["rows"][0]
        assert float(data["cost"]["total"]) == 20000
        assert float(data["carbon"]["total"]) == 45
        ranked = post(
            c,
            "design/comparisons",
            dict(batch_id=record["id"], weights={"cost": 1, "carbon": 1}),
        )
        assert ranked["data"]["ranking"] == [SEED["name"]]
        version = upload(c, pdf("Height 18 m"), code="PV").json()["id"]
        candidate = post(c, "feasibility/constraints/extract", {"version": version})[0]
        assert candidate.pop("page") == 1
        assert candidate["limit"] == 18
        post(c, "feasibility/constraint-sets", dict(name="专项", rules=[candidate]))
        assert (
            c.post(
                "/api/v1/feasibility/constraint-sets",
                json=dict(name="专项", rules=[{**candidate, "limit": 8}]),
            ).status_code
            == 422
        )


def test_grid_and_screening(tmp_path: Path) -> None:
    """按合成金标准计数冲突漏判、缺证误判和引用覆盖，验证估算移交与版本隔离。"""
    from io import BytesIO

    from openpyxl import load_workbook

    with TestClient(create_app(Settings(tmp_path / "grid.db", demo=True))) as c:
        key = prepare(c)
        payload = dict(
            run_id=key, options=[{**SEED, "daylight": None}], grid={"floors": [4, 5, 6, 7]}
        )
        assert post(c, "design/options/preview", payload)["count"] == 4
        assert (
            c.post(
                "/api/v1/design/options/preview",
                json={**payload, "grid": {"floors": list(range(501))}},
            ).status_code
            == 422
        )
        batch = post(
            c,
            "design/batches",
            dict(
                run_id=key,
                options=[{**SEED, "name": str(i), "floors": i} for i in [4, 5, 6, 7]]
                + [{**SEED, "name": "待核", "public": None}],
            ),
        )
        rows = batch["data"]["rows"]
        assert [r["group"] for r in rows] == ["入围", "入围", "冲突", "冲突", "待补证"]
        assert all(v["source"] for r in rows for v in r["checks"])
        assert all(r["metrics"]["height"] == r["input"]["floors"] * 3 for r in rows)
        compare = post(
            c, "design/comparisons", dict(batch_id=batch["id"], weights={"carbon": 1})
        )
        assert compare["data"]["blocked"] and not compare["data"]["ranking"]
        labels = {str(i): "入围" if i <= 5 else "冲突" for i in [4, 5, 6, 7]}
        labels["待核"] = "待补证"
        report = post(c, f"design/batches/{batch['id']}/benchmark", dict(expected=labels))
        assert c.get(f"/api/v1/design/records/{report['id']}").is_success
        assert report["data"]["source_rate"] == 1
        assert report["data"]["unsafe_rate"] == report["data"]["miss_rate"] == 0
        path = f"design/batches/{batch['id']}/estimate?name=5"
        ledger = post(c, path, {})["id"]
        assert ledger == post(c, path, {})["id"]
        assert float(c.get(f"/api/v1/estimates/{ledger}").json()["data"]["area"]) == 2000
        book = load_workbook(BytesIO(c.get("/api/v1/design/template").content))
        sheet = book["方案"]
        sheet.append(
            [
                SEED.get(cell.value) if cell.value != "uses" else '{"商务":1200}'
                for cell in sheet[1]
            ]
        )
        buf = BytesIO()
        book.save(buf)
        imported = c.post("/api/v1/design/import", files={"file": ("a.xlsx", buf.getvalue())})
        assert imported.is_success, imported.text
        assert imported.json()["方案"][0]["uses"] == SEED["uses"]


def test_polygons_and_net_area(tmp_path: Path) -> None:
    """投影地块内的洪水重叠、退界距离、裙房单算及报告缺证。"""

    def polygon(kind: str, x: int, y: int, w: int) -> Data:
        """小型米制功能区。"""
        return dict(
            type="Feature",
            properties=dict(kind=kind, name=kind),
            geometry=dict(
                type="Polygon",
                coordinates=[[[x, y], [x + w, y], [x + w, y + w], [x, y + w], [x, y]]],
            ),
        )

    with TestClient(create_app(Settings(tmp_path / "map.db", demo=True))) as c:
        doc = dict(
            type="FeatureCollection",
            features=[
                polygon("parcel", 0, 0, 100),
                polygon("flood", 90, 90, 20),
                polygon("sensitive", 120, 20, 10),
            ],
        )
        site = {**SITE, "geojson": doc}
        assert (
            c.post(
                "/api/v1/feasibility/sites/import", json={**site, "crs": "EPSG:4326"}
            ).status_code
            == 422
        )
        run = post(
            c,
            "feasibility/runs",
            dict(
                brief_id=post(c, "feasibility/briefs", BRIEF),
                rules_id=post(c, "feasibility/constraint-sets", RULES),
                site_id=post(c, "feasibility/sites/import", site),
            ),
        )
        assert any(x.get("area") == 100 for x in run["data"]["risks"])
        seed = {
            **SEED,
            "x": 20,
            "y": 20,
            "podium": 2,
            "base_width": 30,
            "base_depth": 30,
            "base_core": 30,
        }
        row = post(c, "design/batches", dict(run_id=run["id"], options=[seed]))["data"]["rows"][
            0
        ]
        assert [row[k] for k in ["gross", "gia", "net"]] == [3000, 2700, 2580]
        assert row["metrics"]["setback"] == 15
        assert row["group"] == "冲突"
        assert row["receptors"][0]["margin"] is None
