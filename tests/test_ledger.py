"""临时项目验证清单、报价、不可变明细和设计变更的端到端契约。"""

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core import Settings
from app.main import create_app

BASE = "/api/v1"
BOOKS = BASE + "/estimates"
PACKS = BASE + "/procurement/packages"
MATCH = dict(spec="M", unit="kg", basis="净重")
CHANGE = dict(title="幕墙选型", zone="南区", requested_by="业主", option_a="甲", option_b="乙")


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """启动独立库，测算不依赖模型。"""
    with TestClient(create_app(Settings(tmp_path / "ledger.db", demo=True))) as c:
        yield c


def book(q: int = 100, p: int | None = 200) -> dict[str, Any]:
    """基准清单，明确两份来源及必需构件。"""
    return dict(
        name="南立面",
        area=100,
        lines=[
            dict(
                **MATCH,
                component="面板",
                quantity=q,
                code="P1",
                source="图纸 V1 行1",
                factor_id="F",
            )
        ],
        rates=[dict(**MATCH, price=p, quoted="2026-01-02", source="报价单 A")],
        factors=[
            dict(
                factor_id="F",
                component="面板",
                unit="kg",
                value="0.45",
                verified=True,
                source="产品声明",
            )
        ],
        required=["面板"],
    )


def post(c: TestClient, path: str, **body: object) -> dict[str, Any]:
    """断言请求成功，便于直接定位接口错误。"""
    r = c.post(path, json=body)
    assert r.is_success, r.text
    return r.json()


def test_cost_and_changes(client: TestClient) -> None:
    """价差和量差守恒；修订、导出和绑定均读取同一次测算。"""
    c = client
    post(c, BASE + "/changes", **CHANGE)
    post(c, BOOKS, **book())
    post(c, BOOKS, **book(120, 210), change_id=1)
    result = post(c, BOOKS + "/2/cost", baseline_id=1)
    data = result["data"]["result"]
    assert data["delta"] == "5200.00"
    assert data["movement"][0]["quantity_effect"] == "4000.00"
    assert data["movement"][0]["price_effect"] == "1200.00"
    carbon = post(c, BOOKS + "/2/carbon", baseline_id=1)
    assert carbon["data"]["result"]["delta"] == "9.00"
    assert c.post(BASE + "/changes", json=dict(CHANGE, analysis_ids=[3])).status_code == 422
    detail = c.patch(
        BASE + "/changes/1",
        json={"analysis_ids": [3, 4], "specialists": ["cost", "sustainability"]},
    )
    assert detail.is_success, detail.text
    run = post(c, BASE + "/changes/1/runs")
    report = c.get(BASE + "/runs/" + run["id"]).json()
    assert "5200" in report["findings"]["cost"]["finding"]
    for flow, source in [("cost", 3), ("carbon", 4)]:
        sample = post(
            c,
            BASE + "/evaluation/cases",
            workflow=flow,
            source=source,
            expected={"status": "超支" if flow == "cost" else "增加"},
        )
        assert sample["baseline"]["delta"] == ("5200.00" if flow == "cost" else "9.00")
        assert sample["baseline"]["movement"] or flow == "carbon"
    local = c.get(BASE + "/local/facade-cost-movement?version=3&code=P1")
    assert local.is_success and float(local.json()["total"]) == 5200, local.text
    sim = post(
        c,
        BASE + "/evaluation/scenarios",
        name="幕墙材料替代",
        change=1,
        run=report["id"],
        samples=[1, 2],
        note="比较材料变动",
    )
    before = c.get(BASE + "/runs/" + report["id"]).json()
    root = BASE + f"/evaluation/scenarios/{sim['id']}"
    first = post(c, root + "/runs")
    assert len(first["stages"]) == 2 and first["problems"]
    other = post(c, root + "/runs")
    delta = c.get(root + f"/evidence?run={other['id']}&previous={first['id']}")
    assert delta.is_success and not delta.json()["changes"], delta.text
    assert c.get(BASE + "/runs/" + report["id"]).json() == before
    assert "9.00" in report["findings"]["sustainability"]["finding"]
    post(c, BOOKS, **book(120, 999))
    assert c.get(BASE + "/analyses/3/export").json() == result
    assert c.get(BASE + "/analyses").json()[0]["estimate_id"] == 2


def test_gaps(client: TestClient) -> None:
    """缺价、换算、缺构件、跨币种和基准为零时禁止产生误导数值。"""
    c = client
    post(c, BOOKS, **book(100, 0))
    bad = book(120, None)
    bad["required"].append("支架")
    bad["lines"][0]["unit"] = "m²"
    post(c, BOOKS, **bad)
    for kind in ("cost", "carbon"):
        r = post(c, BOOKS + "/2/" + kind, baseline_id=1)["data"]["result"]
        assert r["missing"] and r["current"]["total"] is None and r["delta"] is None
    assert "支架" in str(r["missing"]) and "单位" in str(r["missing"])
    bad["lines"][0].update(mass_per_m2=2, conversion_ref="密度清单")
    bad["required"].pop()
    key = post(c, BOOKS, **bad, currency="EUR")["id"]
    assert post(c, f"{BOOKS}/{key}/carbon")["data"]["result"]["current"]["total"] == "108.00"
    assert c.post(f"{BOOKS}/{key}/cost", json={"baseline_id": 1}).status_code == 422
    k = post(c, BOOKS, **book())["id"]
    assert post(c, f"{BOOKS}/{k}/cost", baseline_id=1)["data"]["result"]["percent"] is None


def test_bids(client: TestClient) -> None:
    """核验跨批次、五项计分、并列、全部未入围和资格标识。"""
    c = client
    post(c, BOOKS, **book())
    package = dict(
        name="面板",
        estimate_id=1,
        line_code="P1",
        quantity=100,
        unit="kg",
        budget=1000,
        weeks=10,
        scope="含运输",
    )
    assert c.post(PACKS, json={**package, "quantity": 99}).status_code == 422
    assert c.post(PACKS, json={**package, "criteria": {"cost": 41}}).status_code == 422
    key = post(c, PACKS, **package)["id"]
    url = PACKS + f"/{key}"
    bid = dict(
        package_id=key,
        price=4,
        extras=100,
        weeks=5,
        carbon=50,
        carbon_ref="声明",
        accepted=True,
        review_ref="范围表",
        quote_ref="报价单",
        reliability=5,
        supply=1,
    )
    bad = [
        dict(bid, vendor="乙", price=15, weeks=12),
        dict(bid, vendor="丙", carbon=None, accepted=False, package_id=66),
    ]
    batch = post(c, url + "/bids", bids=bad)["id"]
    assert (
        post(c, url + "/evaluate", bids_id=batch)["data"]["result"]["summary"] == "全部未入围"
    )
    quotes = post(c, url + "/bids", bids=[dict(bid, vendor="丁"), dict(bid, vendor="甲"), *bad])
    result = post(c, url + "/evaluate", bids_id=quotes["id"])
    rows = result["data"]["result"]["rows"]
    assert [r["rank"] for r in rows] == [1, 1, None, None]
    assert rows[0]["score"] == "57.50"
    sample = post(
        c,
        BASE + "/evaluation/cases",
        workflow="procurement",
        source=result["id"],
        expected=dict(status="缺证"),
    )
    assert set(sample["baseline"]["shortlist"]) == {"丁", "甲"}
    assert sample["baseline"]["suppliers"] == rows
    assert rows[0]["cost_delta"] == "-19500.00"
    ref = c.get(BOOKS + "/1/reference", params={"code": "P1"}).json()
    assert ref["budget"] == "20000.00" and ref["carbon_per_unit"] == "0.45"
    assert len(rows[2]["issues"]) == 2 and len(rows[3]["issues"]) == 3
    assert c.get(BASE + f"/analyses/{result['id']}/export").json() == result
    other = post(c, PACKS, **package)["id"]
    assert c.post(PACKS + f"/{other}/evaluate", json={"bids_id": batch}).status_code == 422


def test_ledger_preview(client: TestClient) -> None:
    """实际下载模板再填入重复记录，验证预览不写库。"""
    stream = BytesIO(client.get(BOOKS + "/template").content)
    wb = load_workbook(stream)
    for sheet, data in [("方案", {"name": "门窗"}), ("清单", book()["lines"][0])]:
        ws = wb[sheet]
        ws.append([data.get(cell.value) for cell in ws[1]])
    output = BytesIO()
    wb.save(output)
    preview = client.post(
        BOOKS + "/import", files={"file": ("a.xlsx", output.getvalue())}
    ).json()
    assert not preview["errors"]
    assert client.get(BOOKS).json() == []
    ws.append([data.get(cell.value) for cell in ws[1]])
    output = BytesIO()
    wb.save(output)
    preview = client.post(
        BOOKS + "/import", files={"file": ("a.xlsx", output.getvalue())}
    ).json()
    assert "重复" in preview["errors"][0]
    assert client.post(BOOKS, json=preview["data"]).status_code == 422


def test_versions_and_carbon_boundaries(client: TestClient) -> None:
    """验证覆盖范围、单价口径、换算依据、暂列差及方案版本隔离。"""
    c = client
    first = book()
    first["allowances"] = [dict(name="运输", amount=50, source="合同")]
    post(c, BOOKS, **first)
    altered = book()
    altered["factors"][0]["scope"] = "A4"
    altered["lines"][0]["basis"] = "毛重"
    post(c, BOOKS, **altered)
    for mode in ["cost", "carbon"]:
        r = post(c, BOOKS + "/2/" + mode, baseline_id=1)["data"]["result"]
        assert r["missing"] and r["current"]["total"] is None
    b = book()
    b["exclusions"] = "支架"
    post(c, BOOKS, **b)
    result = post(c, BOOKS + "/5/carbon", baseline_id=1)["data"]["result"]
    assert result["missing"] and result["delta"] is None
    cost = post(c, BOOKS + "/5/cost", baseline_id=1)
    assert cost["data"]["result"]["current"]["allowance_delta"] == "-50.00"
    assert c.post(BASE + "/changes", json=dict(CHANGE, analysis_ids=[3, 6])).status_code == 422
    assert c.post(BASE + "/changes", json=dict(CHANGE, analysis_ids=[7, 7])).status_code == 422
    assert (
        c.post(
            BASE + "/changes", json=dict(CHANGE, analysis_ids=[7], specialists=["procurement"])
        ).status_code
        == 422
    )
    assert c.get(BASE + "/analyses/1").status_code == 404


def test_revision_binding(client: TestClient) -> None:
    """版本更新不会自动替换历史依据，缺价时也不会使用快速参数兜底。"""
    c = client
    post(c, BASE + "/changes", **CHANGE)
    post(c, BOOKS, **book(p=None), change_id=1)
    post(c, BOOKS + "/1/cost")
    change = dict(CHANGE, inputs=dict(area=10, price_a=20, price_b=30), analysis_ids=[2])
    saved = c.patch(BASE + "/changes/1", json=change)
    assert saved.is_success
    run = post(c, BASE + "/changes/1/runs", agents=["cost"])
    finding = c.get(BASE + "/runs/" + run["id"]).json()["findings"]["cost"]
    assert finding["missing"] and "待补证" in finding["finding"]
    assert c.get(BASE + "/analyses/2").json()["revision"] == 1
    assert c.get(BASE + "/changes/1").json()["revision"] == 2


def test_bid_preview(client: TestClient) -> None:
    """报价批次也可单独预览；模板批注与服务端字段同步。"""
    c = client
    wb = load_workbook(BytesIO(c.get(BOOKS + "/template?kind=bids").content))
    ws = wb.active
    assert ws is not None
    record = dict(
        vendor="丁",
        package_id=12,
        price=50,
        weeks=4,
        quote_ref="单据",
        reliability=4,
        supply=3,
        accepted=True,
    )
    ws.append([record.get(cell.value) for cell in ws[1]])
    output = BytesIO()
    wb.save(output)
    data = c.post(
        BOOKS + "/import?kind=bids", files={"file": ("b.xlsx", output.getvalue())}
    ).json()
    assert not data["errors"] and data["data"]["bids"][0]["accepted"] is True
    assert c.get(PACKS).json() == []


def test_weighted_price_and_boundary(client: TestClient) -> None:
    """满预算及满交期仍可入围，权重调整能改变名次，旧版规则可单独回看。"""
    c = client
    package = dict(
        name="采购对比", quantity=1, unit="kg", budget=1000, weeks=10, scope="含运费"
    )
    for criteria, first in [
        ({"cost": 100, "time": 0, "carbon": 0, "reliability": 0, "supply": 0}, "甲"),
        ({"cost": 0, "time": 100, "carbon": 0, "reliability": 0, "supply": 0}, "乙"),
    ]:
        key = post(c, PACKS, **package, criteria=criteria)["id"]
        path = PACKS + f"/{key}"
        bid = dict(
            package_id=key,
            carbon=50,
            carbon_ref="环境声明",
            accepted=True,
            review_ref="清单",
            quote_ref="原件",
            reliability=3,
            supply=1,
        )
        batch = post(
            c,
            path + "/bids",
            bids=[
                dict(bid, vendor="甲", price=500, weeks=10),
                dict(bid, vendor="乙", price=1000, weeks=1),
            ],
        )
        rows = post(c, path + "/evaluate", bids_id=batch["id"])["data"]["result"]["rows"]
        assert rows[0]["vendor"] == first and rows[1]["rank"] == 2
    assert (
        c.get(BASE + "/analyses/3").json()["data"]["package"]["data"]["criteria"]["cost"]
        == "100"
    )
