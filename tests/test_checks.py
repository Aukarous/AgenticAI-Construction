"""用真实原件验证审查快照、计量比较和权限边界。"""

from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from authorization import accounts, classify, enable, login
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
        ids = []
        for op in ["max", "same"]:
            reply = c.post(
                API + "/rules", json={**rule, "op": op, "name": str(rule["name"]) + op}
            )
            assert reply.status_code == 201, reply.text
            ids.append(reply.json()["id"])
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


def test_model_authorization_and_restart(tmp_path: Path) -> None:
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
            classify(c, vid)
            c.post(KB + "/ask", json=q)
            mock.assert_not_called()
            enable(c)
            for _ in range(2):
                c.post(KB + "/ask", json=q).raise_for_status()
            assert mock.call_count == 2
            records = c.get(GOV + "/calls").json()
            assert [r["status"] for r in records[:2]] == ["success", "success"]
            assert "example.invalid" in records[0]["detail"]["target"]
            login(c, "checker")
            assert c.get(GOV + "/calls").json() == []
            c.post(KB + "/ask", json=q)
            assert mock.call_count == 2
        with TestClient(create_app(cfg)) as c:
            login(c, "manager")
            c.post(KB + "/ask", json=q).raise_for_status()
            assert mock.call_count == 3
            classify(c, vid, "restricted")
            c.post(KB + "/ask", json=q)
            assert mock.call_count == 3
            assert c.get(GOV + "/events?source=" + str(vid)).json()
            login(c, "checker")
            assert c.get(BASE + "/documents").status_code == 403
            assert c.get(GOV + "/events").status_code == 403
            assert c.post(BASE + "/knowledge/ask", json=q).status_code == 403
            assert mock.call_count == 3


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
    """账号停用使模型授权失效。"""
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
        c.post(KB + "/ask", json={"query": "车库净高", "use_model": True})
        login(c, "checker")
        c.post(KB + "/ask", json={"query": "车库净高", "use_model": True})
        enable(c)
        login(c, "manager")
        c.post(GOV + "/members/checker/disable").raise_for_status()
        from app.repository import Repository

        with Repository(cfg).transaction() as db:
            assert not db.execute(
                "SELECT 1 FROM model_authorizations WHERE name='checker'"
            ).fetchone()
        mock.assert_not_called()


def test_revoke_and_configuration_change(tmp_path: Path) -> None:
    """新地址不能沿用旧授权，撤销后立即停止发送，历史记录仍可查。"""
    from dataclasses import replace

    cfg = Settings(
        tmp_path / "upgrade.db",
        knowledge_ai=True,
        internal_external=True,
        model_key="test",
        model_url="https://example.invalid",
    )
    path = BASE + "/models/authorization"
    with TestClient(create_app(cfg)) as c:
        accounts(cfg, c)
        enable(c)
        old = c.get(path).json()
    with TestClient(create_app(replace(cfg, model_url="https://new.invalid"))) as c:
        login(c, "manager")
        assert not c.get(path).json()["enabled"]
        assert (
            c.post(
                path, json={"configuration": old["configuration"], "enabled": True}
            ).status_code
            == 409
        )
        enable(c)
        config = c.get(path).json()["configuration"]
        c.post(path, json={"configuration": config, "enabled": False}).raise_for_status()
        assert not c.get(path).json()["enabled"]
        vid = upload(c, pdf("车库净高 2.20 米")).json()["id"]
        classify(c, vid)
        with patch("app.knowledge.models.httpx.post") as external:
            c.post(KB + "/ask", json={"query": "车库净高", "use_model": True})
            external.assert_not_called()
        assert c.get(GOV + "/calls").json()[0]["status"] == "denied"
        assert c.post(GOV + "/approvals/old/resume").status_code == 404


def test_migrate_old_requests(tmp_path: Path) -> None:
    """旧待办不会获得自动授权，历史记录在升级后仍可查询。"""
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
        assert not client.get(BASE + "/models/authorization").json()["enabled"]
        with repo.transaction() as db:
            assert [
                r[0] for r in db.execute("SELECT status FROM approval_requests ORDER BY rowid")
            ] == ["revoked", "revoked", "interrupted", "success"]
