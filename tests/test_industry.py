"""设备和工艺建议均以可回看的本地证据为准。"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core import Settings
from app.main import create_app

URL = "/api/v1"
ASSET = dict(
    code="AH-2",
    registry="REG-1",
    point="BMS-1",
    model="K1",
    region="南楼",
    warranty_end="2027-01-01",
    terms="原厂检修",
    source="竣工册",
)
LOT = dict(
    code="B-2",
    component="墙一",
    activity="A",
    zone="南楼",
    mix="M1",
    device="打印机",
    source="现场参数",
    open_minutes=40,
    target_mm=10,
    tolerance_mm=1,
    min_temp=5,
    max_slope=1,
    ratio=0.8,
    datum=-10,
    required=90,
    speed=100,
    accelerator=2,
    pause=1,
    speed_min=60,
    speed_max=140,
    speed_step=10,
    dose_min=1,
    dose_max=4,
)
Data = dict[str, Any]


def samples(hour: int = 0, bad: bool = True) -> list[Data]:
    """六小时内每半小时一条。"""
    return [
        dict(
            asset="REG-1",
            time=f"2026-04-05T{hour + i // 2:02}:{30 * (i % 2):02}:00+08:00",
            fan=90 if bad else 60,
            flow=7 if bad else 10,
            pressure=320 if bad else 140,
        )
        for i in range(12)
    ]


def layers() -> list[Data]:
    """合成压力趋势、分层时间和温度。"""
    return [
        dict(
            layer=i + 1,
            time=f"2026-04-05T0{i}:00:00Z",
            pump=10 + 2 * i,
            ambient=2,
            temperature=10,
            height=12,
            interval=36,
            source=f"记录{i}",
        )
        for i in range(6)
    ]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """独立演示数据库。"""
    with TestClient(create_app(Settings(tmp_path / "equipment.db", demo=True))) as c:
        yield c


def send(c: TestClient, path: str, **payload: object) -> Data:
    """统一校验接口契约。"""
    resp = c.post(URL + path, json=payload)
    assert resp.is_success, (path, resp.text[:360])
    return resp.json()


def test_operations(client: TestClient) -> None:
    """三信号、别名、手册缺失、重试、失败复查与冻结变更。"""
    c = client
    send(c, "/operations/assets/import", rows=[ASSET])
    url = "/operations/readings/import"
    first = send(c, url, rows=samples())
    assert send(c, url, rows=samples()[::-1])["id"] == first["id"]
    assert c.post(URL + url, json={"rows": [dict(samples()[0], fan=1)]}).status_code == 409
    report = send(c, "/operations/diagnoses", asset="BMS-1")
    assert len(report["signals"]) == 3 and report["missing"] and report["warranty"] == "在保"
    key = report["id"]
    base = f"/operations/diagnoses/{key}/tickets"
    ticket = send(c, base)["id"]
    assert send(c, base)["id"] == ticket
    begin = f"/operations/tickets/{ticket}/"
    assert c.post(URL + begin + "close", json={}).status_code == 409
    draft = send(c, begin + "change-draft")["id"]
    assert send(c, begin + "change-draft")["id"] == draft
    run = send(c, f"/changes/{draft}/runs", agents=["operations"])
    assert str(ticket) in str(run["context"]["maintenance"])
    send(c, begin + "repairs", note="检查滤网", time="2026-04-05T06:00:00+08:00")
    assert c.post(URL + begin + "recheck", json={}).status_code == 409
    send(c, url, rows=samples(6))
    assert send(c, begin + "recheck")["status"] == "复测未通过"
    assert c.post(URL + begin + "close", json={}).status_code == 409
    send(c, begin + "repairs", note="更换滤网", time="2026-04-05T12:00:00+08:00")
    send(c, url, rows=samples(12, False))
    assert send(c, begin + "recheck")["status"] == "复测通过"
    assert send(c, begin + "close")["status"] == "已关闭"
    assert c.get(URL + begin + "export").is_success


def test_monitor(client: TestClient) -> None:
    """按实际间隔积分并拦截超界或零基准建议。"""
    c = client
    key = send(c, "/fabrication/batches", **LOT)["id"]
    log = send(c, "/fabrication/logs/import", batch_id=key, rows=layers()[::-1])
    run = send(c, "/fabrication/runs", log_id=log["id"])
    assert len(run["flags"]) == 4 and run["maturity"] == 100
    item = dict(run_id=run["id"], parameter="speed", value=130, reason="检查")
    result = send(c, "/fabrication/proposals/check", **item)
    assert result["blocked"] and result["action"] == "未下发"
    ok = send(c, "/fabrication/proposals/check", **{**item, "value": 105})
    assert not ok["blocked"]
    issue = send(c, f"/fabrication/runs/{run['id']}/issues")
    assert issue["id"] == send(c, f"/fabrication/runs/{run['id']}/issues")["id"]


def test_missing(client: TestClient) -> None:
    """少量测点不能按健康处理，别名冲突与重复层号整批回滚。"""
    c = client
    send(c, "/operations/assets/import", rows=[ASSET])
    assert (
        c.post(
            URL + "/operations/assets/import", json=dict(rows=[{**ASSET, "code": "X"}])
        ).status_code
        == 409
    )
    send(c, "/operations/readings/import", rows=samples()[:3])
    assert send(c, "/operations/diagnoses", asset="AH-2")["status"] == "缺证"
    key = send(c, "/fabrication/batches", **LOT)["id"]
    assert (
        c.post(
            URL + "/fabrication/logs/import", json=dict(batch_id=key, rows=layers() + layers())
        ).status_code
        == 422
    )


def test_observation_lineage(client: TestClient) -> None:
    """混合量纲保持一致，导入输出及工单草稿可审计。"""
    c = client
    result = send(c, "/operations/assets/import", rows=[ASSET])
    assert c.get(URL + "/industry/options").json()["forms"]["Asset"]
    assert c.get(URL + "/operations/handbooks", params={"query": "滤网"}).is_success
    raw = [
        {**x, "flow": 25200, "flow_unit": "m3/h", "pressure": 0.32, "pressure_unit": "kPa"}
        for x in samples()
    ]
    path = "/operations/readings/import"
    first = send(c, path, rows=raw)
    second = send(c, path, rows=raw[:1] + samples(6))
    export = c.get(URL + f"/industry/records/{second['id']}/export").json()
    assert len(export["record"]["data"]["rows"]) == 13
    assert first["id"] != second["id"]
    history = c.get(URL + "/operations/assets/REG-1/trend").json()["rows"]
    assert len(history) == 24
    assert history[0]["flow_m3s"] == 7 and history[0]["pressure_pa"] == 320
    key = send(c, "/operations/diagnoses", asset=ASSET["point"])["id"]
    ticket = send(c, f"/operations/diagnoses/{key}/tickets")["id"]
    assert c.get(URL + f"/operations/tickets/{ticket}/export?format=xlsx").content[:2] == b"PK"
    assert c.post(URL + f"/industry/records/{key}/summary", json={}).status_code == 409
    assert send(c, "/industry/benchmark", **{str(key): "异常"})["false_pass"] == 0
    assert (
        c.post(
            URL + "/operations/assets/import", json=dict(rows=[dict(ASSET, version="2")])
        ).status_code
        == 409
    )
    assert result["id"] > 0


def test_lifecycle(client: TestClient) -> None:
    """建议及停歇零点、版本更新、整改和复核顺序。"""
    c = client
    batch = send(c, "/fabrication/batches", **LOT)["id"]

    def analyze(rows: list[Data]) -> Data:
        """复用同一批次的限值。"""
        log = send(c, "/fabrication/logs/import", batch_id=batch, rows=rows)
        return send(c, "/fabrication/runs", log_id=log["id"])

    run = analyze(layers())
    root = "/fabrication/proposals/"
    allowed = send(
        c, root + "check", run_id=run["id"], parameter="speed", value=110, reason="复查"
    )
    assert not allowed["blocked"]
    blocked = send(
        c, root + "check", run_id=run["id"], parameter="speed", value=110.001, reason="超出"
    )
    assert blocked["blocked"]
    choice = dict(decision="采纳为草稿", note="留存")
    assert c.post(URL + root + str(blocked["id"]) + "/decision", json=choice).status_code == 409
    issue = send(c, f"/fabrication/runs/{run['id']}/issues")
    # 现场导出冻结当天依据，后续整改不得改写报告。
    from io import BytesIO

    from openpyxl import load_workbook
    from test_field import ACTUAL, DAY, PLAN

    keys = dict(activity_id=LOT["activity"], zone_id=LOT["zone"])
    plan = send(c, "/progress/snapshots", name="基准", plans=[{**PLAN, **keys}])
    actual = send(c, "/progress/snapshots", name="实测", actuals=[{**ACTUAL, **keys}])
    comparison = send(
        c, "/progress/comparisons", plan_id=plan["id"], actual_id=actual["id"], cutoff=DAY
    )
    report = send(c, "/field/reports", comparison_id=comparison["id"], as_of=DAY)
    assert report["data"]["rows"][0]["fabrication"] == [issue["id"]]
    export = f"/field/reports/{report['id']}/export"
    excel = c.get(URL + export + "?format=xlsx")
    assert "制造异常" in load_workbook(BytesIO(excel.content)).sheetnames
    endpoint = f"/fabrication/issues/{issue['id']}/events"

    assert c.post(URL + endpoint, json=dict(action="close", note="关闭")).status_code == 409
    healthy = [
        {
            **v,
            "pump": 10,
            "height": 10,
            "interval": 20,
            "ambient": 10,
            "time": v["time"].replace("04-05", "04-06"),
        }
        for v in layers()
    ]
    previous = analyze(healthy)
    send(c, endpoint, action="repair", note="检查记录", repaired_at="2026-04-07T00:00:00Z")

    def rejected(key: int) -> None:
        """不允许将旧日志冒充新依据。"""
        res = c.post(URL + endpoint, json=dict(action="recheck", note="复核", run_id=key))
        assert res.status_code == 409, res.text

    rejected(previous["id"])
    from datetime import datetime, timedelta, timezone

    def measured(offset: int) -> Data:
        """用相对登记时间构造连续分层观测。"""
        start = datetime(2026, 4, 8, tzinfo=timezone.utc) + timedelta(seconds=offset)
        return analyze(
            [
                dict(row, time=(start + timedelta(hours=n)).isoformat())
                for n, row in enumerate(healthy)
            ]
        )

    rejected(measured(-172800)["id"])
    new = measured(1)
    assert new["status"] == "未触发", new
    assert c.post(URL + root + str(allowed["id"]) + "/decision", json=choice).status_code == 409
    assert (
        send(c, endpoint, action="recheck", note="核对", run_id=new["id"])["status"]
        == "复核通过"
    )
    send(c, "/fabrication/batches", **{**LOT, "revision": "2"})
    assert c.post(URL + endpoint, json=dict(action="close", note="归档")).status_code == 409
    rejected(measured(2)["id"])
    batch = send(c, "/fabrication/batches", **{**LOT, "revision": "2"})["id"]
    latest = measured(3)
    assert (
        send(c, endpoint, action="recheck", note="换版复算", run_id=latest["id"])["status"]
        == "复核通过"
    )
    assert send(c, endpoint, action="close", note="归档")["status"] == "已关闭"
    assert c.get(URL + export).json() == report


def test_data_gaps(client: TestClient) -> None:
    """漏层、无效温度和冲突均不得放行。"""
    c = client
    batch = send(c, "/fabrication/batches", **dict(LOT, required=150))["id"]
    for rows in [
        layers(),
        layers()[:2] + layers()[3:],
        [{**v, "valid": False} for v in layers()],
    ]:
        log = send(c, "/fabrication/logs/import", batch_id=batch, rows=rows)
        run = send(c, "/fabrication/runs", log_id=log["id"])
        assert run["conflict"] or run["missing"]
        assert send(
            c,
            "/fabrication/proposals/check",
            run_id=run["id"],
            parameter="speed",
            value=105,
            reason="复盘",
        )["blocked"]


def test_csv(client: TestClient) -> None:
    """预览无副作用，不适用单位与错误时区均明确提示。"""
    c = client
    path = URL + "/industry/preview/readings"
    assert c.get(URL + "/industry/template/readings").is_success
    for stamp, unit, status in [
        ("2026-04-05T10:00Z", "m3/s", 200),
        ("2026-04-05T10:00", "m3/s", 422),
        ("2026-04-05T10:00Z", "未知", 422),
    ]:
        res = c.post(
            path,
            files=dict(
                file=("x.csv", f"asset,time,flow,flow_unit\nD,{stamp},3,{unit}\n".encode())
            ),
        )
        assert res.status_code == status, res.text
    assert c.get(URL + "/industry/options").json()["index"] == []


def test_active_manual(client: TestClient) -> None:
    """只引用本机可定位的获批手册；换版后旧引用保留，不能继续据其改写。"""
    from test_knowledge import DOCS, pdf, upload

    c = client
    old = upload(c, pdf("Airflow filter pressure inspection"), code="FM-11").json()
    send(c, "/operations/assets/import", rows=[dict(ASSET, manual_id=old["id"])])
    send(c, "/operations/readings/import", rows=samples())
    report = send(c, "/operations/diagnoses", asset=ASSET["code"])
    assert report["citations"][0]["page"] == 1
    assert report["citations"][0]["version_id"] == old["id"]
    assert upload(
        c,
        pdf("Replacement pressure manual"),
        code="FM-11",
        revision="V2",
        url=f"{DOCS}/{old['document_id']}/versions",
    ).is_success
    current = send(c, "/operations/diagnoses", asset=ASSET["code"])
    assert not current["citations"] and current["id"] != report["id"]
    assert c.post(URL + f"/industry/records/{report['id']}/summary").status_code == 409
    assert (
        c.get(URL + f"/operations/diagnoses/{report['id']}").json()["citations"]
        == report["citations"]
    )


def test_duplicate_versions(client: TestClient) -> None:
    """版本号不可循环覆盖，旧采样不得拼接到新设备。"""
    c = client
    send(c, "/operations/assets/import", rows=[ASSET])
    send(c, "/operations/assets/import", rows=[dict(ASSET, version="2")])
    assert c.post(URL + "/operations/assets/import", json={"rows": [ASSET]}).status_code == 409
    assert (
        c.post(
            URL + "/operations/readings/import",
            json={"rows": [dict(samples()[0], time="1693008000")]},
        ).status_code
        == 422
    )
    data = samples()
    data[-1]["valid"] = False
    send(c, "/operations/readings/import", rows=data)
    result = send(c, "/operations/diagnoses", asset=ASSET["point"])
    assert result["status"] == "缺证"
    assert (
        c.post(URL + f"/operations/diagnoses/{result['id']}/tickets", json={}).status_code
        == 409
    )
    assert c.get(URL + "/operations/assets/REG-1/model").status_code == 422


def test_blocked_when_stale(client: TestClient) -> None:
    """历史复盘不作为当前参数调节依据。"""
    c = client
    batch = send(c, "/fabrication/batches", **LOT)["id"]
    logs = send(c, "/fabrication/logs/import", batch_id=batch, rows=layers())
    assert (
        c.post(URL + "/fabrication/runs", json=dict(log_id=logs["id"], until=25)).status_code
        == 422
    )
    run = send(c, "/fabrication/runs", log_id=logs["id"])
    url = "/fabrication/proposals/check"
    opts = dict(run_id=run["id"], parameter="speed", reason="检查")
    a = send(c, url, **opts, value=101)
    b = send(c, url, **opts, value=102)
    assert not a["blocked"]
    save = dict(decision="采纳为草稿", note="仅留档")
    assert send(c, f"/fabrication/proposals/{a['id']}/decision", **save)["id"]
    assert (
        c.post(URL + f"/fabrication/proposals/{b['id']}/decision", json=save).status_code == 409
    )
    assert c.get(URL + f"/industry/records/{run['id']}/export?format=xlsx").content[:2] == b"PK"
    send(c, "/fabrication/batches", **{**LOT, "revision": "2"})
    assert send(c, url, **opts, value=103)["blocked"]
