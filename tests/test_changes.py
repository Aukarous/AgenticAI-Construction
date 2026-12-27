"""用真实工作流和临时项目库核对专业结果、审批与恢复。"""

import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.changes.repository import ChangeStore
from app.changes.schemas import Change, Decision, Launch
from app.core import Settings
from app.main import create_app
from app.repository import Repository

BASE = "/api/v1"
CHANGES = BASE + "/changes"
PATH = CHANGES + "/1"
REQUEST = {
    "title": "入口遮阳板换材",
    "zone": "A 座",
    "requested_by": "陈工",
    "option_a": "铝板",
    "option_b": "复合板",
}
DATA = {
    "area": 200,
    "price_a": 300,
    "price_b": 315,
    "cost_source": "预算单",
    "carbon_a": 20,
    "carbon_b": 12,
    "life_a": 25,
    "life_b": 40,
    "carbon_scope": "原料与生产",
    "base_weeks": 6,
    "suppliers": [
        {"name": "供方甲", "weeks": 9, "confirmed": True},
        {"name": "供方乙", "weeks": 5},
    ],
    "planning_ref": "规划文本",
    "planning_note": "颜色变化",
    "operations_note": "复核检修空间",
}
APPROVE = {"decision": "approved", "reviewer": "钱工", "comment": "完成复核"}
RETURN = {"decision": "rejected", "reviewer": "钱工", "comment": "补充证明"}


def start(client: TestClient, **options: object) -> str:
    """返回独立批次路径，测试客户端等待后台分析结束。"""
    result = client.post(PATH + "/runs", json=options)
    assert result.status_code == 202, result.text
    return BASE + "/runs/" + result.json()["id"]


def test_all_disciplines(tmp_path: Path) -> None:
    """比较串并行的完整专业输出，校验真实数据、分歧、缺证和事件回放。"""
    with TestClient(create_app(Settings(tmp_path / "test.db", demo=True))) as c:
        assert len(c.get(BASE + "/agents").json()) == 6
        assert c.post(CHANGES, json={**REQUEST, "inputs": DATA}).status_code == 201
        url = start(c, parallel=False)
        report = c.get(url + "/report").json()
        assert report["status"] == "pending" and report["assessment"]["route"] == "human_review"
        f = c.get(url + "/findings").json()
        assert len(f) == 6 and f["bim"]["metrics"]["open"] == 2
        assert f["cost"]["metrics"]["delta"] == "3000.00"
        assert f["cost"]["metrics"]["percent"] == "5.0"
        assert f["sustainability"]["metrics"]["total_kg"] == "-1600"
        assert f["sustainability"]["confidence"] == "Low"
        assert f["procurement"]["metrics"]["count"] == 2
        assert f["planning_risk"]["missing"] and f["operations"]["missing"]
        gate = c.get(url + "/conflicts").json()
        assert gate["conflicts"] and any("EPD" in a for a in gate["missing_evidence"])
        assert any("产能" in a for a in gate["missing_evidence"])
        assert c.post(PATH + "/runs", json={}).status_code == 409
        assert c.patch(PATH, json={"title": "不可修改"}).status_code == 409
        assert c.post(url + "/review", json={**APPROVE, "comment": ""}).status_code == 422
        assert c.post(url + "/review", json=RETURN).json()["status"] == "rejected"
        second = start(c, parallel=True)
        assert second != url and c.get(second + "/findings").json() == f
        assert len(c.get(PATH).json()["runs"]) == 2
        assert c.get(CHANGES).json()[0]["current"] == second.split("/")[-1]
        events = c.get(second + "/events").text
        assert "event: settled" in events and events.count('"action":"finding"') == 6
        logs = c.get(second + "/audit").json()
        assert (
            "id: "
            not in c.get(
                second + "/events", headers={"Last-Event-ID": str(logs[-1]["id"])}
            ).text
        )
        assert c.get(url).json()["decision"]["comment"] == RETURN["comment"]


def test_restart_and_concurrent_review(tmp_path: Path) -> None:
    """常规路径也要人工签署，重启后两个并发请求只能成功一个。"""
    settings = Settings(tmp_path / "project.db")
    with TestClient(create_app(settings)) as c:
        c.post(
            CHANGES,
            json={**REQUEST, "inputs": {**DATA, "price_b": 240, "rate_confirmed": True}},
        )
        url = start(c, agents=["cost"])
        report = c.get(url).json()
        assert report["status"] == "ready" and report["decision"] is None
        assert report["assessment"]["route"] == "prepare_summary"
    with TestClient(create_app(settings)) as c, ThreadPoolExecutor(2) as pool:
        assert c.get(url).json() == report
        results = [
            pool.submit(c.post, url + "/review", json=vote) for vote in (APPROVE, RETURN)
        ]
        assert sorted(r.result().status_code for r in results) == [200, 409]
        saved = c.get(url).json()
        assert saved["status"] == saved["decision"]["decision"]
        assert saved["findings"] == report["findings"] and len(saved["audit"]) == 5
        assert c.post(url + "/review", json=APPROVE).status_code == 409


def test_recover_incomplete_steps(tmp_path: Path) -> None:
    """模拟启动前和签署领取后进程中断。"""
    settings = Settings(tmp_path / "recover.db")
    project = Repository(settings)
    project.initialize()
    store = ChangeStore(project)
    store.initialize()
    draft = store.save(Change(**REQUEST))
    run = store.start(draft.id, Launch(agents=["operations"]))
    with TestClient(create_app(settings)):
        assert store.run(run.id).status == "pending"
    store.claim(run.id, Decision(**RETURN))
    with TestClient(create_app(settings)):
        assert store.run(run.id).status == "rejected"
        assert len(store.run(run.id).findings) == 1


def test_missing_and_unknown_inputs(tmp_path: Path) -> None:
    """覆盖无资料、零基准、补录、越权输入、重试及版本控制。"""
    with TestClient(create_app(Settings(tmp_path / "test.db"))) as c:
        assert c.post(CHANGES, json={**REQUEST, "approved": True}).status_code == 422
        assert c.post(CHANGES, json=REQUEST).status_code == 201
        for keys in ([], ["other"], ["cost", "cost"]):
            assert c.post(PATH + "/runs", json={"agents": keys}).status_code == 422
        assert c.post(PATH + "/runs", json={"use_model": True}).status_code == 409
        url = start(c)
        assert all(f["missing"] for f in c.get(url + "/findings").json().values())
        assert c.post(url + "/review", json=RETURN).status_code == 200
        assert c.post(PATH + "/inputs", json={**DATA, "price_a": 0}).status_code == 200
        assert c.patch(PATH + "?revision=1", json={"zone": "B"}).status_code == 409
        assert c.patch(PATH, json={"high_risk": True}).status_code == 200
        with patch("app.workflows.design_change.execute", side_effect=RuntimeError("internal")):
            failed = start(c)
            assert (
                c.get(failed).json()["status"] == "failed"
                and "internal" not in c.get(failed).text
            )
        retry = start(c, agents=["cost"])
        assert c.get(retry).json()["findings"]["cost"]["metrics"]["percent"] is None
        assert "申请标记为高风险" in c.get(retry).json()["assessment"]["reasons"]
        assert c.get(url).json()["context"]["change"]["inputs"]["area"] is None


def test_document_snapshot(tmp_path: Path) -> None:
    """旧版依据不能继续签署，但允许退回及查看历史。"""
    with TestClient(create_app(Settings(tmp_path / "doc.db"))) as c:
        meta = {
            "code": "F01",
            "revision": "V1",
            "discipline": "建筑",
            "stage": "施工",
            "owner": "李工",
            "date": "2020-01-01",
            "source": "资料室",
            "status": "Approved",
        }
        file = {
            "file": ("rooms.json", json.dumps([{"ifc_id": "S123", "name": "入口"}]).encode())
        }
        doc = c.post(BASE + "/documents/upload", data=meta, files=file).json()
        parts = c.get(BASE + f"/document-versions/{doc['id']}/chunks").json()
        c.post(CHANGES, json=REQUEST)
        refs = [{"chunk_id": parts[0]["id"], "agent": "bim"}]
        assert c.post(PATH + "/documents", json=refs).status_code == 200
        url = start(c, agents=["bim"])
        assert "S123" in c.get(url).json()["findings"]["bim"]["sources"][-1]
        assert (
            c.post(
                BASE + f"/documents/{doc['document_id']}/versions",
                data={**meta, "revision": "V2"},
                files=file,
            ).status_code
            == 201
        )
        assert c.post(url + "/review", json=APPROVE).status_code == 409
        assert c.post(url + "/review", json=RETURN).status_code == 200
        assert c.post(PATH + "/runs", json={}).status_code == 409
        assert c.get(url).json()["context"]["documents"][0]["revision"] == "V1"


def test_import_and_model(tmp_path: Path) -> None:
    """测试表格、JSON 预览以及模型数值越界时的回退。"""
    config = Settings(
        tmp_path / "model.db",
        internal_external=True,
        model_url="https://example.invalid",
        model_key="test",
        knowledge_ai=True,
    )
    with TestClient(create_app(config)) as c:
        from authorization import accounts, approve

        accounts(config, c)
        path = CHANGES + "/parse-inputs"
        assert (
            c.post(path, files={"file": ("data.json", json.dumps(DATA))}).json()["life_a"] == 25
        )
        book = Workbook()
        book.active.title = "inputs"
        book.active.append(["area", "price_a"])
        book.active.append([150, 350])
        sheet = book.create_sheet("suppliers")
        sheet.append(["name", "weeks"])
        sheet.append(["甲", 8])
        data = BytesIO()
        book.save(data)
        result = c.post(path, files={"file": ("params.xlsx", data.getvalue())}).json()
        assert result["suppliers"][0]["weeks"] == 8
        c.post(CHANGES, json=REQUEST)
        with patch("app.knowledge.models.httpx.post") as model:
            model.return_value = httpx.Response(
                200,
                request=httpx.Request("POST", config.model_url),
                json={"choices": [{"message": {"content": "总价 99999999"}}]},
            )
            url = start(c, use_model=True)
            model.assert_not_called()
            approve(c)
            c.post(url + "/summary").raise_for_status()
            assert not c.get(url).json()["assessment"]["narrative"]
            assert model.call_args.kwargs["json"]["model"] == "gpt-6-luna"
