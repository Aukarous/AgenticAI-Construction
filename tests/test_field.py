"""用临时项目、真实楼板网格和独立采样验证现场链路。"""

import time
from collections.abc import Iterator
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.core import Settings
from app.main import create_app

ROOT = "/api/v1"
F = ROOT + "/field"
P = ROOT + "/progress"
DAY = date.today().isoformat()
TAG = dict(activity_id="浇筑", zone_id="北区", data_date=DAY)
PLAN = dict(**TAG, planned_pct=100, work_package="主体", revision="R1")
ACTUAL = dict(**TAG, observed_pct=60, verified=True, evidence_ref="日志 16 页")
DOC = dict(
    code="结构模型",
    revision="V1",
    discipline="结构",
    stage="施工",
    source="施工图",
    owner="总包",
    status="Approved",
    date=DAY,
)
INFO = dict(
    name="实测",
    collected=DAY,
    method="激光扫描",
    tier=1,
    system="项目原点",
    unit="m",
    aligned=True,
    rms=2,
    source="现场测量单",
)
RULES = dict(
    limit=10,
    radius=50,
    max_rms=4,
    density=100,
    coverage=0.6,
    grid=0.25,
    basis="both",
    reference="项目实测方案",
    system="项目原点",
    unit="m",
)
Data = dict[str, Any]


@pytest.fixture
def site_client(tmp_path: Path) -> Iterator[TestClient]:
    """服务启停与实际本机应用相同。"""
    with TestClient(create_app(Settings(tmp_path / "field.db", demo=True))) as c:
        yield c


def post(c: TestClient, url: str, **data: object) -> Data:
    """在断言中保留业务错误。"""
    res = c.post(url, json=data)
    assert res.is_success, res.text
    return res.json()


def progress(c: TestClient, pct: int = 100) -> int:
    """生成同一活动的独立核对版本。"""
    key = post(
        c,
        P + "/snapshots",
        name="周计划",
        plans=[PLAN],
        actuals=[dict(ACTUAL, observed_pct=pct)],
    )["id"]
    return post(c, P + "/comparisons", plan_id=key, actual_id=key, cutoff=DAY)["id"]


def test_progress_and_scenarios(site_client: TestClient) -> None:
    """进度缺证、重复键、跨版本、价格边界及 Excel 预览。"""
    c = site_client
    samples = [
        dict(ACTUAL, activity_id=f"X{n}", **v)
        for n, v in enumerate(
            [
                dict(verified=False),
                dict(evidence_ref=" "),
                dict(observed_pct=105),
                dict(observed_pct=None),
                dict(observed_pct=100),
                dict(observed_pct=101),
            ]
        )
    ]
    plans = [
        PLAN,
        *[dict(PLAN, activity_id=x["activity_id"]) for x in samples],
        dict(PLAN, activity_id="待填"),
    ]
    rows = [ACTUAL, *samples, dict(ACTUAL, activity_id="未编排")]
    assert (
        c.post(P + "/snapshots", json=dict(name="重复", plans=[PLAN, PLAN])).status_code == 422
    )
    a = post(c, P + "/snapshots", name="计划", plans=plans)["id"]
    b = post(c, P + "/snapshots", name="实测", actuals=rows)["id"]
    comp = post(c, P + "/comparisons", plan_id=a, actual_id=b, cutoff=DAY)
    lines = {x["activity_id"]: x for x in comp["data"]["rows"]}
    assert lines["浇筑"]["variance_pp"] == "-40"
    assert (
        lines["X4"]["variance_pp"] == "0"
        and sum(row["variance_pp"] is None for row in lines.values()) == 7
    )
    scenario = dict(
        comparison_id=comp["id"],
        activity_id="浇筑",
        zone_id="北区",
        crew=8,
        shifts=3,
        rate=240,
        move=5,
        capacity=5,
        fee=600,
        destination="南区",
        source="单价单",
        currency="GBP",
    )
    result = post(c, P + "/scenarios", **scenario)["data"]["result"]
    assert (
        result["hold"] == "5760"
        and result["transfer"] == "2760"
        and result["saving"] == "3000"
        and result["conditions"]
    )
    assert c.post(P + "/scenarios", json={**scenario, "move": 6}).status_code == 422
    assert (
        post(c, P + "/scenarios", **{**scenario, "move": 0})["data"]["result"]["saving"] == "0"
    )
    wb = load_workbook(BytesIO(c.get(P + "/template").content))
    for sheet, data in [("plans", PLAN), ("actuals", ACTUAL)]:
        ws = wb[sheet]
        ws.append([data.get(v.value) for v in ws[1]])
    buf = BytesIO()
    wb.save(buf)
    preview = c.post(P + "/import", files={"file": ("a.xlsx", buf.getvalue())})
    assert preview.is_success, preview.text
    assert preview.json()["plans"][0]["activity_id"] == "浇筑"
    report = post(c, F + "/reports", comparison_id=comp["id"], as_of=DAY)
    path = F + f"/reports/{report['id']}"
    assert c.get(path + "/export").json() == report
    assert (
        len(load_workbook(BytesIO(c.get(path + "/export?format=xlsx").content)).sheetnames) == 4
    )


def floor_model() -> tuple[bytes, list[str]]:
    """制作三个分离的平板，独立验证毫米建模及米制扫描。"""
    import ifcopenshell.api as api

    model = api.run("project.create_file", version="IFC4")
    api.run("root.create_entity", model, ifc_class="IfcProject", name="测试工程")
    api.run("unit.assign_unit", model)
    ctx = api.run("context.add_context", model, context_type="Model")
    body = api.run(
        "context.add_context",
        model,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=ctx,
    )
    ids = []
    for i in range(3):
        slab = api.run("root.create_entity", model, ifc_class="IfcSlab", name=f"Plate {i}")
        rep = api.run(
            "geometry.add_slab_representation",
            model,
            context=body,
            depth=0.25,
            polyline=[(i * 2, 0), (i * 2 + 1, 0), (i * 2 + 1, 1), (i * 2, 1)],
        )
        api.run("geometry.assign_representation", model, product=slab, representation=rep)
        api.run("geometry.edit_object_placement", model, product=slab)
        ids.append(slab.GlobalId)
    return model.to_string().encode(), ids


def cloud(gap: float = 0.0216) -> bytes:
    """十乘十网格只采第一块的一小条，第二块带偏差，第三块在容差内。"""
    rows = [
        f"{i * 2 + x / 10 + 0.05} {y / 10 + 0.05} {0.25 + (gap if i == 1 else 0.002)}"
        for i in range(3)
        for x in range(1 if i == 0 else 10)
        for y in range(10)
    ]
    return (
        f"ply\nformat ascii 1.0\nelement vertex {len(rows)}\nproperty double x\nproperty double y\nproperty double z\nend_header\n"
        + "\n".join(rows)
        + "\n"
    ).encode()


def upload(c: TestClient, raw: bytes) -> int:
    """模拟断点续传和偏移冲突。"""
    url = F + "/captures/uploads"
    token = post(c, url, total=len(raw))["token"]
    head = {"Content-Type": "application/octet-stream"}
    path = url + "/" + token
    assert c.put(path + "?offset=0", content=raw[:50], headers=head).is_success
    assert c.get(path).json()["offset"] == 50
    assert c.put(path + "?offset=0", content=raw[:50], headers=head).status_code == 409
    r = c.put(path + "?offset=50", content=raw[50:], headers=head)
    assert r.is_success, r.text
    return post(c, F + "/captures", **INFO, token=token)["id"]


def mapping(c: TestClient) -> int:
    """从资料服务取得带版本号的楼板，关联本地活动。"""
    model, ids = floor_model()
    result = c.post(ROOT + "/documents/upload", files={"file": ("floor.ifc", model)}, data=DOC)
    assert result.is_success, result.text
    version = result.json()["id"]
    scanned = c.get(F + f"/slabs/{version}")
    assert scanned.is_success, scanned.text
    assert len(scanned.json()["slabs"]) == 3
    links = [dict(guid=g, activity_id="浇筑", zone_id="北区", work_package="主体") for g in ids]
    return post(c, F + "/mappings", version_id=version, links=links)["id"]


def run_job(c: TestClient, request: Data) -> Data:
    """等待真实子进程提交最终结果。"""
    key = post(c, F + "/runs", **request)["id"]
    assert post(c, F + "/runs", **request)["id"] == key
    for _ in range(240):
        state = c.get(F + f"/runs/{key}").json()
        if state["status"] in ("done", "failed"):
            assert state["status"] == "done", state["message"]
            return state
        time.sleep(0.25)
    pytest.fail("未收到几何结论")


def test_quality_lifecycle(site_client: TestClient) -> None:
    """本人复核、整改、同范围复测、旧版回看和两条协作入口均能闭环。"""
    c = site_client
    comp = progress(c)
    request = dict(comparison_id=comp, as_of=DAY)
    past = post(c, F + "/reports", **request)
    task = dict(
        mapping_id=mapping(c), capture_id=upload(c, cloud()), rules=RULES, engine="numpy"
    )
    current = run_job(c, task)
    items = current["result"]["elements"]
    assert {s["status"] for s in items} == {"insufficient", "breach", "within"}
    assert next(r for r in items if r["status"] == "breach")["p98"] == 21.6
    key = current["id"]
    assert c.get(F + f"/runs/{key}/elements?status=breach").json()["total"] == 1
    assert len(c.get(F + f"/runs/{key}/events").json()) >= 3
    issues = c.get(F + "/issues").json()
    low = next(r for r in issues if r["raw_p98"] < 10)
    bad = next(r for r in issues if r["raw_p98"] > 10)
    decision = dict(action="confirm", note="实测确认", owner="施工方")
    assert c.post(F + f"/issues/{low['id']}/review", json=decision).status_code == 422
    issue = F + f"/issues/{bad['id']}"
    draft = post(c, issue + "/review", **decision)
    assert post(c, issue + "/review", **decision) == draft
    assert c.get(issue + "/export").json()["components"] == [bad["guid"]]
    report = post(c, F + "/reports", **request)
    line = report["data"]["rows"][0]
    assert line["observed_pct"] == "100" and len(line["quality"]) == 1
    assert not c.get(F + f"/reports/{past['id']}").json()["data"]["issues"]
    refs = dict(report_refs=[report["id"]], issue_refs=[bad["id"]])
    weekly = post(c, ROOT + "/coordination/reports", **refs, as_of=DAY)
    assert "#" + str(report["id"]) in str(weekly)
    change = post(
        c,
        ROOT + "/changes",
        title="复核支承",
        zone="北区",
        requested_by="现场",
        option_a="甲",
        option_b="乙",
        **refs,
    )
    run = post(c, ROOT + f"/changes/{change['id']}/runs", agents=["bim"])
    info = c.get(ROOT + "/runs/" + run["id"]).json()
    assert str(bad["component"]) in str(info["findings"]["bim"])
    path = F + f"/tickets/{bad['id']}"
    post(
        c, path + "/repairs", action="调整", owner="施工方", reference="现场记录", date_done=DAY
    )
    assert c.post(path + "/close", json=dict(run_id=key, note="原扫描")).status_code == 409
    follow = run_job(c, dict(task, capture_id=upload(c, cloud(0.003)), parent=key))
    ref = dict(run_id=follow["id"], note="同部位复测")
    assert c.post(path + "/close", json=ref).status_code == 409
    post(c, path + "/recheck", **ref)
    assert post(c, path + "/close", **ref)["status"] == "close"
    assert not post(c, F + "/reports", **request)["data"]["issues"]
    assert c.get(F + f"/reports/{report['id']}").json() == report
    assert c.get(F + f"/reports/{report['id']}/latest").json()["later"]


def test_comparison_revisions(site_client: TestClient) -> None:
    """同活动跨日期独立匹配；旧快照、来源和成本编码保持可回看。"""
    from datetime import timedelta

    c = site_client
    earlier = (date.today() - timedelta(days=14)).isoformat()
    oldplan = dict(PLAN, data_date=earlier, planned_pct=25)
    old = dict(ACTUAL, data_date=earlier, observed_pct=20)
    snap = post(c, P + "/snapshots", name="中期", plans=[PLAN, oldplan], actuals=[ACTUAL, old])
    x = post(c, P + "/comparisons", plan_id=snap["id"], actual_id=snap["id"], cutoff=DAY)
    report = post(c, F + "/reports", comparison_id=x["id"], as_of=DAY)
    assert report["data"]["rows"][1]["period_change"] == "40"
    assert (
        c.post(F + "/reports", json=dict(comparison_id=x["id"], as_of=earlier)).status_code
        == 422
    )
    csv = (
        "activity_id,zone_id,data_date,observed_pct,evidence_ref,verified\nA,B,"
        + DAY
        + ",35,D1,true\n"
    )
    preview = c.post(P + "/import?kind=actuals", files={"file": ("daily.csv", csv.encode())})
    assert preview.json()["actuals"][0]["verified"] is True
    bad = csv + csv.splitlines()[1] + "\n"
    assert (
        c.post(
            P + "/import?kind=actuals", files={"file": ("dup.csv", bad.encode())}
        ).status_code
        == 422
    )
    assert (
        c.post(P + "/import?kind=actuals", files={"file": ("empty.csv", b"")}).status_code
        == 422
    )
    assert (
        c.post(
            ROOT + "/coordination/reports", json=dict(as_of=earlier, report_refs=[report["id"]])
        ).status_code
        == 422
    )


def test_rule_boundaries_and_recovery(site_client: TestClient) -> None:
    """并发提交、崩溃恢复、模型版本和相同扫描换名均不得改写认定。"""
    c = site_client
    uid = mapping(c)
    capture = upload(c, cloud())
    req = dict(mapping_id=uid, capture_id=capture, rules=RULES, engine="numpy")
    for delta in (
        dict(radius=10),
        dict(max_rms=12),
        dict(system="异地"),
        dict(unit="mm"),
        dict(coverage=1.01),
    ):
        assert c.post(F + "/runs", json={**req, "rules": {**RULES, **delta}}).status_code == 422
    assert not c.get(F + "/runs").json()
    job = run_job(c, req)
    assert post(c, F + "/runs", **req)["id"] == job["id"]
    assert c.post(F + "/runs", json={**req, "parent": job["id"]}).status_code == 422
    assert not c.get(F + f"/runs/{job['id']}?summary=true").json()["result"].get("elements")
    assert len(c.get(F + f"/runs/{job['id']}/elements?limit=2").json()["items"]) == 2
    assert c.get(F + f"/runs/{job['id']}/elements?offset=-3").status_code == 422
    evidence = c.get(F + "/issues").json()
    assert len(evidence) == 2
    item = next(q for q in evidence if q["measurement"] == "breach")
    assert c.get(F + f"/issues/{item['id']}").json()["status"] == "draft"
    assert not post(c, F + "/reports", comparison_id=progress(c), as_of=DAY)["data"]["issues"]
    info = c.get(ROOT + "/documents").json()[0]
    model, _ = floor_model()
    new = c.post(
        ROOT + f"/documents/{info['document_id']}/versions",
        files={"file": ("new.ifc", model)},
        data={**DOC, "revision": "V2"},
    )
    assert new.is_success, new.text
    assert not c.get(F + f"/runs/{job['id']}").json()["valid"]
    assert (
        c.post(
            F + f"/issues/{item['id']}/review",
            json=dict(action="confirm", owner="施工方", note="旧版本"),
        ).status_code
        == 409
    )
    assert c.post(F + "/runs", json=req).status_code == 409


def test_preflight_geometry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """顶点型二进制点云、破损头、空点云、坐标错误、加速模块缺失均有确定结论。"""
    import struct
    import sys

    from app.tools.geometry import inspect, vertices

    path = tmp_path / "evidence.ply"
    header = b"ply\nformat binary_little_endian 1.0\nelement vertex 1\nproperty float x\nproperty float y\nproperty float z\nend_header\n"
    path.write_bytes(header + struct.pack("<fff", 0.1, 0.2, 0.3))
    assert list(vertices(path))[0][0, 2] == pytest.approx(0.3)
    for raw in (
        b"",
        header,
        header + struct.pack("<fff", 0.1, float("inf"), 0.4),
        header.replace(b"vertex 1", b"vertex 0"),
    ):
        path.write_bytes(raw)
        with pytest.raises(ValueError):
            list(vertices(path))
    model, ids = floor_model()
    fixed = tmp_path / "plate.ifc"
    fixed.write_bytes(model)
    task = dict(guids=ids, unit="m", engine="numpy", rules=RULES)
    path.write_bytes(header + struct.pack("<fff", 1000, 1000, 1000))
    with pytest.raises(ValueError, match="坐标"):
        inspect(fixed, path, task)
    path.write_bytes(cloud())
    # 可选几何索引存在时对照基础算法；显式选择缺失引擎仍须有失败提示。
    import importlib.util

    if importlib.util.find_spec("open3d"):
        alt = inspect(fixed, path, dict(task, engine="open3d"))
        assert {s["status"] for s in alt["elements"]} == {"insufficient", "breach", "within"}
        assert next(s["p98"] for s in alt["elements"] if s["status"] == "breach") == 21.6
    monkeypatch.setitem(sys.modules, "open3d", None)
    with pytest.raises(ImportError):
        inspect(fixed, path, dict(task, engine="open3d"))


def test_service_restart(tmp_path: Path) -> None:
    """重启前的执行标记不会导致重复工单或遗失任务。"""
    from app.inspections.jobs import claim
    from app.repository import Repository

    cfg = Settings(tmp_path / "resume.db", demo=True)
    repo = Repository(cfg)
    repo.initialize()
    with repo.transaction(write=True) as db:
        from app.progress.store import save

        key = save(db, "run", "中断测试", dict(mapping=dict(version_id=42)))
        db.execute(
            "INSERT INTO scan_jobs(id,digest,status,message) VALUES(?,?,'queued','恢复')",
            (key, "queue-test"),
        )
    assert claim(repo)["id"] == key
    with TestClient(create_app(cfg)) as c:
        for _ in range(60):
            state = c.get(F + "/runs").json()[0]
            if state["status"] == "failed":
                break
            time.sleep(0.15)
        assert state["attempt"] == 2 and state["status"] == "failed"
        assert "恢复" in str(c.get(F + f"/runs/{key}/events").json())
