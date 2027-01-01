"""真实业务计算版本、本机回放隔离及个人试点端到端验证。"""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_design import SEED, prepare
from test_industry import ASSET, LOT, layers, samples, send
from test_knowledge import pdf, upload

from app.core import Settings
from app.evaluation import jobs
from app.main import create_app

Data = dict[str, Any]
ROOT = "/api/v1"


def test_all_workflows(tmp_path: Path) -> None:
    """从四种真实记录采集并重算，旧标注及历史输出均保留。"""
    with TestClient(create_app(Settings(tmp_path / "sample.db", demo=True))) as c:
        all_workflows(c)


def all_workflows(c: TestClient) -> None:
    """在临时项目内取得所有业务依据。"""
    catalog = c.get(ROOT + "/workflows")
    assert catalog.is_success and len(catalog.json()) >= 10, catalog.text
    send(c, "/operations/assets/import", rows=[ASSET])
    send(c, "/operations/readings/import", rows=samples())
    asset = send(c, "/operations/diagnoses", asset=ASSET["code"])
    batch = send(c, "/fabrication/batches", **LOT)
    log = send(c, "/fabrication/logs/import", batch_id=batch["id"], rows=layers())
    run = send(c, "/fabrication/runs", log_id=log["id"])
    key = prepare(c)
    design = send(c, "/design/batches", run_id=key, options=[SEED])
    doc = upload(c, pdf("Height 18 m"), code="PLAN").json()
    line = send(c, "/feasibility/constraints/extract", version=doc["id"])[0]
    sources = c.get(ROOT + "/evaluation/sources")
    assert {s["workflow"] for s in sources.json()} == {
        "planning",
        "equipment",
        "design",
        "manufacturing",
    }
    cases = []
    for flow, source, subject, status in [
        ("planning", line["chunk"], line["excerpt"], "已识别"),
        ("design", design["id"], SEED["name"], design["data"]["rows"][0]["group"]),
        ("equipment", asset["id"], "", "异常"),
        ("manufacturing", run["id"], "", "异常"),
    ]:
        item = send(
            c,
            "/evaluation/cases",
            workflow=flow,
            source=source,
            subject=subject,
            expected=dict(status=status),
        )
        assert item["baseline"]["status"] == status, item
        cases.append(item["id"])
    history = c.get(ROOT + "/industry/options").json()["index"]
    job = send(c, "/evaluation/runs", cases=cases)
    path = ROOT + "/evaluation/runs/" + str(job["id"])
    out = c.get(path).json()
    assert out["summary"]["passed"] == 4, out
    assert all(not r["changes"] for r in c.get(path + "/diff").json()["rows"])
    assert c.get(ROOT + "/industry/options").json()["index"] == history
    assert c.get(path + "/export").json()["report"]["id"] == job["id"]
    updated = send(
        c,
        "/evaluation/cases",
        workflow="equipment",
        source=asset["id"],
        parent=cases[2],
        expected=dict(status="正常"),
    )
    assert (
        c.post(
            ROOT + "/evaluation/runs", json=dict(cases=[cases[2], updated["id"]])
        ).status_code
        == 422
    )
    assert c.get(ROOT + f"/evaluation/cases/{cases[2]}").json()["expected"]["status"] == "异常"
    other = send(c, "/evaluation/runs", cases=[updated["id"]])
    diff = c.get(ROOT + f"/evaluation/runs/{other['id']}/diff?previous={job['id']}").json()
    assert diff["rows"][0]["delta"] and len(diff["removed"]) == 3
    args = dict(workflow="equipment", run=job["id"], monthly=6, review=5, risk_ok=True)
    pilot = send(c, "/pilots", **args)
    assert pilot["reduction"] is None
    fresh = send(c, f"/pilots/{pilot['id']}/assess", **args, manual=10, minimum=1)
    assert fresh["decision"] == "继续使用" and fresh["minutes_month"] == 30
    assert len(c.get(ROOT + "/roadmap").json()["history"]) == 2
    assert c.get(ROOT + f"/traces/{fresh['trace']}").json()["run"] == job["id"]


def test_recompute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """规则迭代后实际重跑，失败重启不产生工单；缺证误放不能靠平均成绩抵消。"""
    cfg = Settings(tmp_path / "suite.db", demo=True)
    with TestClient(create_app(cfg)) as c:
        send(c, "/operations/assets/import", rows=[ASSET])
        send(c, "/operations/readings/import", rows=samples())
        asset = send(c, "/operations/diagnoses", asset=ASSET["code"])
        x = send(
            c,
            "/evaluation/cases",
            workflow="equipment",
            source=asset["id"],
            expected=dict(status="异常"),
        )

        def changed(kind: str, snapshot: Data) -> Data:
            """模拟版本变动后正常标签被错误放行。"""
            return dict(status="正常", missing=[], sources=[], metrics=dict(flow=0))

        monkeypatch.setattr(jobs, "calculate", changed)
        run = send(c, "/evaluation/runs", cases=[x["id"]])
        job = c.get(ROOT + f"/evaluation/runs/{run['id']}").json()
        assert job["summary"]["critical"] == 1
        assert (
            send(
                c,
                "/pilots",
                workflow="equipment",
                run=run["id"],
                manual=30,
                review=1,
                monthly=9,
                risk_ok=True,
            )["decision"]
            == "停用"
        )
    with TestClient(create_app(cfg)) as c:
        assert c.get(ROOT + f"/evaluation/runs/{run['id']}/diff").json()["rows"][0]["changes"]


def test_restart_and_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """恢复中断的本机任务，外部整理不得静默重发；新旧标签使用同一输入。"""
    import sqlite3

    cfg = Settings(tmp_path / "queue.db", demo=True)
    with TestClient(create_app(cfg)) as c:
        send(c, "/operations/assets/import", rows=[ASSET])
        send(c, "/operations/readings/import", rows=samples())
        first = send(c, "/operations/diagnoses", asset=ASSET["code"])
        args = dict(workflow="equipment", source=first["id"], expected=dict(status="异常"))
        x = send(c, "/evaluation/cases", **args)
        assert c.post(ROOT + "/evaluation/cases", json=args).status_code == 409
        assert (
            c.post(
                ROOT + "/evaluation/cases", json={**args, "expected": {"status": []}}
            ).status_code
            == 422
        )
        assert c.get(ROOT + "/traces/999999").status_code == 404
        assert c.get(ROOT + "/workflows/equipment").json()["cases"] == 1
        assert c.get(ROOT + "/workflows/fake").status_code == 404
        send(c, "/operations/readings/import", rows=samples(6, False))
        later = send(c, "/operations/diagnoses", asset=ASSET["code"])
        second = send(
            c,
            "/evaluation/cases",
            **{**args, "source": later["id"], "expected": {"status": "缺证"}},
        )
        run = send(c, "/evaluation/runs", cases=[x["id"], second["id"]])
        key = run["id"]
        url = ROOT + f"/evaluation/runs/{key}"
        data = c.get(url).json()
        assert data["results"][0]["actual"]["status"] == "异常"
        assert data["summary"]["critical"] == 1
        stats = dict(
            workflow="equipment",
            run=key,
            monthly=9,
            risk_ok=True,
            manual=12,
            review=1,
            minimum=1,
            pass_rate=20,
        )
        assert send(c, "/pilots", **stats)["decision"] == "停用"
        with sqlite3.connect(cfg.database) as db:
            db.execute("DELETE FROM evaluation_results WHERE sample=?", (second["id"],))
            db.execute("UPDATE evaluation_runs SET status='running' WHERE id=?", (key,))
            db.execute(
                "INSERT INTO evaluation_runs(created,author,ids,status,trace,version,explain) SELECT created,author,ids,'running',trace,version,1 FROM evaluation_runs WHERE id=?",
                (key,),
            )
    with TestClient(create_app(cfg)) as c:
        assert len(c.get(url).json()["results"]) == 2
        assert c.get(ROOT + "/evaluation/runs").json()[0]["status"] == "failed"

        def broken(kind: str, snapshot: Data) -> Data:
            """单个计算异常不暴露原文。"""
            raise ValueError("sample-private-text")

        monkeypatch.setattr(jobs, "calculate", broken)
        failed = send(c, "/evaluation/runs", cases=[x["id"]])
        detail = c.get(ROOT + f"/evaluation/runs/{failed['id']}")
        assert "sample-private-text" not in detail.text
        assert detail.json()["summary"]["errors"] == 1
        assert send(c, "/pilots", **{**stats, "run": failed["id"]})["decision"] == "补测"


def test_tolerance_and_labels() -> None:
    """数值容差仅对数值生效，状态和引用的变化需要准确显示。"""
    from app.evaluation.replay import differences, version_diff

    assert not differences(dict(limit=10), dict(limit=10.01), 0.02)
    assert differences(dict(limit=10), dict(limit=10.1), 0.02)
    assert differences(["原页"], ["新版"], 100)
    assert len(version_diff({"a": 1}, {"b": 2})) == 2


def test_model_audit_stays_optional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """演示身份受原服务限制；模型拒绝记录可定位且不改变本机判定。"""
    from app.knowledge import models

    def forbid(*args: object, **kwargs: object) -> str:
        """任何触及真实传输层的调用都应使测试失败。"""
        pytest.fail("严禁在评测回归中访问模型服务")

    monkeypatch.setattr(models, "_chat", forbid)
    cfg = Settings(
        tmp_path / "model.db",
        demo=True,
        knowledge_ai=True,
        model_url="https://example.invalid/v1",
        model_key="fixture",
    )
    with TestClient(create_app(cfg)) as c:
        send(c, "/operations/assets/import", rows=[ASSET])
        send(c, "/operations/readings/import", rows=samples())
        asset = send(c, "/operations/diagnoses", asset=ASSET["code"])
        x = send(
            c,
            "/evaluation/cases",
            workflow="equipment",
            source=asset["id"],
            expected=dict(status="异常"),
        )
        run = send(c, "/evaluation/runs", cases=[x["id"]], explain=True)
        result = c.get(ROOT + f"/evaluation/runs/{run['id']}").json()
        assert result["summary"]["passed"] == 1
        timeline = c.get(ROOT + f"/traces/{result['trace']}")
        assert timeline.is_success, timeline.text
        assert any(e.get("call") for e in timeline.json()["events"]), timeline.text
        assert "fixture" not in timeline.text
        assert c.get(ROOT + "/traces?workflow=equipment").json()
