"""用真实原件验证审查快照、计量比较和权限边界。"""

from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from authorization import accounts, classify, login
from fastapi.testclient import TestClient
from openpyxl import Workbook
from test_knowledge import BASE, KB, VERSIONS, pdf, response, upload

from app.core import Settings
from app.main import create_app

API = BASE + "/checks"
GOV = BASE + "/governance"


def sheet(*rows: tuple[str, ...]) -> bytes:
    """生成项目属性清单，数值与计量单位分别存储。"""
    w = Workbook()
    page = w.active
    assert page
    page.title = "properties"
    page.append(["object_id", "category", "parameter", "value", "unit"])
    for row in rows:
        page.append(row)
    buf = BytesIO()
    w.save(buf)
    return buf.getvalue()


def test_group_and_version(tmp_path: Path) -> None:
    """按组复核，换版清除有效性并用同范围复查完成关闭。"""
    s = Settings(tmp_path / "test.db")
    with TestClient(create_app(s)) as c:
        accounts(s, c)
        rows = [(key, "门", "耐火等级", "TBD", "") for key in ("M1", "M2", "M3")]
        item = upload(c, sheet(*rows), "door.xlsx").json()
        assert item["ready"]
        launch = {"versions": [item["id"]], "rules": [1]}
        assert c.post(API + "/runs", json=launch).status_code == 202
        path = API + "/runs/1"
        report = c.get(path).json()
        assert report["valid"] and report["status"] == "done", report.get("error")
        findings = c.get(path + "/findings?severity=high").json()
        assert len(findings) == 1 and len(findings[0]["evidence"]) == 3
        frozen = c.post(
            "/api/v1/evaluation/cases",
            json=dict(workflow="bim", source=1, expected=dict(status="发现")),
        )
        assert frozen.is_success, frozen.text
        proof = frozen.json()
        assert proof["baseline"]["objects"] == ["M1", "M2", "M3"]
        snap = c.post("/api/v1/evaluation/runs", json=dict(cases=[proof["id"]])).json()
        assert c.get(f"/api/v1/evaluation/runs/{snap['id']}").json()["summary"]["passed"] == 1
        assert len(c.get(path + "/findings").json()) == 1
        assert len(c.get(path + "/events").json()) == 4
        url = API + "/findings/1/review"
        assert (
            c.post(url, json={"action": "resolved", "reason": "不能跳过复查"}).status_code
            == 409
        )
        assert (
            c.post(url, json={"action": "confirmed", "reason": "设计人核对"}).status_code == 200
        )
        from test_changes import CHANGES, REQUEST, start

        c.post(CHANGES, json=REQUEST).raise_for_status()
        c.post(API + "/findings/1/link", json={"change_id": 1}).raise_for_status()
        batch = start(c, parallel=False)
        assert "M1" in str(c.get(batch + "/findings").json()["bim"]["risks"])
        updated = upload(
            c,
            sheet(*[(r[0], "门", "耐火等级", "A", "") for r in rows]),
            "v2.xlsx",
            url=BASE + "/documents/1/versions",
            revision="V2",
        ).json()
        assert not c.get(path).json()["valid"]
        assert c.post(API + "/runs", json=launch).status_code == 409
        retry = c.post(API + "/runs", json={**launch, "versions": [updated["id"]], "parent": 1})
        assert retry.status_code == 202, retry.text
        resolved = c.post(
            url, json={"action": "resolved", "reason": "新版逐项核实", "child": 2}
        )
        assert resolved.status_code == 200, resolved.text
        assert len(c.get(path + "/export").json()["findings"][0]["history"]) == 3
    with TestClient(create_app(s)) as client:
        login(client, "manager")
        assert client.get(path + "/findings").json()[0]["status"] == "resolved"


def test_units_and_pdf_evidence(tmp_path: Path) -> None:
    """比较经过鉴别的 PDF 和清单数据，验证不同单位、缺证和真实定位。"""
    cfg = Settings(tmp_path / "facts.db")
    with TestClient(create_app(cfg)) as c:
        accounts(cfg, c)
        table = upload(c, sheet(("D1", "外墙", "净高", "2.3", "m")), "a.xlsx").json()
        other = upload(c, pdf("D1 净高 2200 mm"), code="F2").json()
        row = c.get(f"{VERSIONS}/{other['id']}/chunks").json()[0]
        rule = {
            "name": "核验净高",
            "category": "外墙",
            "parameter": "净高",
            "op": "max",
            "unit": "mm",
            "limit": "2250",
            "owner": "建筑",
            "reference": "虚构项目说明 A.1",
        }
        # 核准人只取登录会话，客户端不能署上其他成员的姓名。
        assert c.post(API + "/rules", json={**rule, "approver": "checker"}).status_code == 422
        ids = []
        for op in ["max", "same"]:
            reply = c.post(
                API + "/rules", json={**rule, "op": op, "name": str(rule["name"]) + op}
            )
            assert reply.status_code == 201, reply.text
            ids.append(reply.json()["id"])
        published = [r for r in c.get(API + "/rules").json() if r["id"] in ids]
        assert len(published) == 2
        assert all(r["approver"] == "manager" for r in published)
        login(c, "checker")
        fact = {
            "chunk_id": row["id"],
            "object_id": "D1",
            "category": "外墙",
            "parameter": "净高",
            "value": "2200",
            "unit": "mm",
            "excerpt": row["text"],
            "confirmed": True,
        }
        data = {"versions": [table["id"], other["id"]], "rules": ids, "facts": [fact]}
        reply = c.post(API + "/runs", json=data)
        assert reply.status_code == 202, reply.text
        case = reply.json()
        path = API + "/runs/" + str(case["id"])
        report = c.get(path).json()
        assert report["status"] == "done", report["error"]
        problems = c.get(path + "/findings").json()
        snapshot = c.get(path + "/export").json()["report"]["coverage"]
        assert [item["approver"] for item in snapshot] == ["manager", "manager"]
        assert len(problems) == 2, problems
        assert problems[0]["evidence"][0]["delta"] == "50.0"
        assert {e["page"] for e in problems[1]["evidence"]} == {None, 1}
        assert c.get(API + "/versions/2/candidates?parameter=净高").json()[0]["values"]
        assert (
            c.post(
                API + "/runs", json={**data, "facts": [{**fact, "value": "200"}]}
            ).status_code
            == 202
        )
        assert c.get(API + "/runs/2").json()["status"] == "failed"
        assert c.get(API + "/runs/2/findings").json() == []


def test_direct_calls_and_restart(tmp_path: Path) -> None:
    """一次配置支持连续调用和重启，账号之间相互隔离。"""
    cfg = Settings(
        tmp_path / "policy.db",
        knowledge_ai=True,
        internal_external=True,
        model_key="test",
        model_url="https://example.invalid",
    )
    q = {"query": "车库净高", "use_model": True}
    with patch("app.knowledge.models.httpx.post") as mock:
        mock.return_value = response(
            {"choices": [{"message": {"content": "车库净高 2.20 米 [1]"}}]}
        )
        with TestClient(create_app(cfg)) as c:
            vid = upload(c, pdf("车库净高 2.20 米")).json()["id"]
            accounts(cfg, c)
            c.post(KB + "/ask", json=q)
            mock.assert_not_called()
            assert c.get(GOV + "/calls").json()[0]["status"] == "denied"
            classify(c, vid)
            for _ in range(2):
                c.post(KB + "/ask", json=q).raise_for_status()
            assert mock.call_count == 2
            records = c.get(GOV + "/calls").json()
            assert [r["status"] for r in records[:2]] == ["success", "success"]
            assert "example.invalid" in records[0]["detail"]["target"]
            login(c, "checker")
            assert c.get(GOV + "/calls").json() == []
            c.post(KB + "/ask", json=q).raise_for_status()
            assert mock.call_count == 3
            assert len(c.get(GOV + "/calls").json()) == 1
        with TestClient(create_app(cfg)) as c:
            login(c, "manager")
            c.post(KB + "/ask", json=q).raise_for_status()
            assert mock.call_count == 4
            classify(c, vid, "restricted")
            c.post(KB + "/ask", json=q)
            assert mock.call_count == 4
            assert c.get(GOV + "/events?source=" + str(vid)).json()
            login(c, "checker")
            assert c.get(BASE + "/documents").status_code == 403
            assert c.get(GOV + "/events").status_code == 403
            assert c.post(BASE + "/knowledge/ask", json=q).status_code == 403
            assert mock.call_count == 4


def test_door_instance(tmp_path: Path) -> None:
    """用真实的 IFC 单值属性核实构件编号、属性集路径和来源。"""
    import ifcopenshell
    from ifcopenshell.guid import new

    model = ifcopenshell.file(schema="IFC4")
    door = model.create_entity("IfcDoor", GlobalId=new(), Name="D12")
    prop = model.create_entity(
        "IfcPropertySingleValue",
        Name="FireRating",
        NominalValue=model.create_entity("IfcLabel", "TBD"),
    )
    group = model.create_entity(
        "IfcPropertySet", GlobalId=new(), Name="Pset_DoorCommon", HasProperties=[prop]
    )
    model.create_entity(
        "IfcRelDefinesByProperties",
        GlobalId=new(),
        RelatedObjects=[door],
        RelatingPropertyDefinition=group,
    )
    with TestClient(create_app(Settings(tmp_path / "door.db"))) as c:
        version = upload(c, model.to_string().encode(), "door.ifc").json()
        assert version["ready"], version
        c.post(
            API + "/runs", json={"versions": [version["id"]], "rules": [1]}
        ).raise_for_status()
        fact = c.get(API + "/runs/1/findings").json()[0]["evidence"][0]
        assert fact["object_id"] == door.GlobalId
        assert fact["origin"] == "实例" and fact["path"] == "Pset_DoorCommon.FireRating"


def test_disabled_sender(tmp_path: Path) -> None:
    """停用账号后立即拦截旧会话。"""
    cfg = Settings(
        tmp_path / "deny.db",
        knowledge_ai=True,
        internal_external=True,
        model_key="test",
        model_url="https://example.invalid",
    )
    with TestClient(create_app(cfg)) as c, patch("app.knowledge.models.httpx.post") as mock:
        invalid = c.post(GOV + "/login", json={"name": "manager", "password": "secret123"})
        assert invalid.status_code == 422 and "secret123" not in invalid.text
        accounts(cfg, c)
        vid = upload(c, pdf("车库净高 2.20 米")).json()["id"]
        classify(c, vid)
        # 保留另一浏览器的身份，验证停用账号后旧会话无法继续发送。
        login(c, "checker")
        old_session = dict(c.cookies)
        login(c, "manager")
        c.post(GOV + "/members/checker/disable").raise_for_status()
        c.cookies.clear()
        c.cookies.update(old_session)
        result = c.post(KB + "/ask", json={"query": "车库净高", "use_model": True})
        assert result.status_code == 401
        mock.assert_not_called()


def test_direct_call_after_configuration_change(tmp_path: Path) -> None:
    """新配置直接生效，状态和记录仅展示服务主机。"""
    from dataclasses import replace

    cfg = Settings(
        tmp_path / "upgrade.db",
        knowledge_ai=True,
        internal_external=True,
        model_key="test",
        model_url="https://example.invalid",
    )
    with TestClient(create_app(cfg)) as c:
        accounts(cfg, c)
        vid = upload(c, pdf("车库净高 2.20 米")).json()["id"]
        classify(c, vid)
    updated = replace(cfg, model_url="https://new.invalid/path?token=hidden")
    with (
        TestClient(create_app(updated)) as c,
        patch("app.knowledge.models.httpx.post") as external,
    ):
        login(c, "manager")
        path = BASE + "/models/authorization"
        assert c.get(path).status_code == 404
        assert c.post(path, json={"enabled": True}).status_code == 404
        status = c.get(BASE + "/models/status")
        assert status.json()["external"] == "new.invalid" and "hidden" not in status.text
        external.return_value = response(
            {"choices": [{"message": {"content": "车库净高 2.20 米 [1]"}}]}
        )
        c.post(KB + "/ask", json={"query": "车库净高", "use_model": True}).raise_for_status()
        external.assert_called_once()
        assert external.call_args.args[0] == updated.model_url
        history = c.get(GOV + "/calls")
        assert history.json()[0]["status"] == "success" and "hidden" not in history.text
        assert c.post(GOV + "/approvals/old/resume").status_code == 404


def test_migrate_old_requests(tmp_path: Path) -> None:
    """迁移旧待办时保留历史状态，禁止重放。"""
    from app.repository import Repository

    cfg = Settings(tmp_path / "legacy.db")
    repo = Repository(cfg)
    repo.initialize()
    with repo.transaction(write=True) as db:
        db.execute("CREATE TABLE approval_requests(status TEXT)")
        db.executemany(
            "INSERT INTO approval_requests VALUES(?)",
            [("approved",), ("pending",), ("used",), ("success",)],
        )
    with TestClient(create_app(cfg)) as client:
        accounts(cfg, client)
        with repo.transaction() as db:
            assert [
                r[0] for r in db.execute("SELECT status FROM approval_requests ORDER BY rowid")
            ] == ["revoked", "revoked", "interrupted", "success"]


def test_legacy_rules_keep_original_author(tmp_path: Path) -> None:
    """升级旧库两次仍保留原发布人，内置及历史规则不会被当前账号补签。"""
    import sqlite3

    cfg = Settings(tmp_path / "rules.db")
    with TestClient(create_app(cfg)) as client:
        original = client.get(API + "/rules").json()[0]
    with sqlite3.connect(cfg.database) as db:
        db.execute("ALTER TABLE check_rules DROP COLUMN approver")
        db.execute("UPDATE check_rules SET author='原用户' WHERE id=?", (original["id"],))
    for _ in range(2):
        with TestClient(create_app(cfg)) as client:
            rows = client.get(API + "/rules").json()
            legacy = next(row for row in rows if row["id"] == original["id"])
            assert legacy["author"] == "原用户" and legacy["name"] == original["name"]
            assert all(row["approver"] is None for row in rows)
