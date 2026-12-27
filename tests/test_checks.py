"""用真实原件验证审查快照、计量比较和权限边界。"""

from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from authorization import accounts, approve, classify, login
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


def test_permit_binding_and_restart(tmp_path: Path) -> None:
    """未核定、自签、未批准、重复领取和撤销都不能发送；独立签署可跨重启。"""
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
            task = c.get(GOV + "/approvals").json()[0]["id"]
            path = f"{GOV}/approvals/{task}"
            assert (
                c.post(
                    path + "/decision", json={"decision": "approve", "reason": "自行批准"}
                ).status_code
                == 403
            )
            assert (
                c.post(
                    path + "/decision",
                    json={"decision": "approve", "reason": "代签", "reviewer": "checker"},
                ).status_code
                == 422
            )
            mock.assert_not_called()
            approve(c)
        with TestClient(create_app(cfg)) as c:
            login(c, "manager")
            assert c.get(GOV + "/approvals").json()[0]["can_resume"]
            c.post(KB + "/ask", json=dict(q, query="车库净高是多少"))
            mock.assert_not_called()
            answer = c.post(path + "/resume")
            assert answer.status_code == 200, answer.text
            assert mock.call_count == 1, answer.text
            assert c.post(path + "/resume").status_code == 409
            classify(c, vid, "restricted")
            c.post(KB + "/ask", json=q)
            assert mock.call_count == 1
            assert c.get(GOV + "/events?source=" + str(vid)).json()
            login(c, "checker")
            assert c.get(BASE + "/documents").status_code == 403
            assert c.get(GOV + "/events").status_code == 403
            assert c.post(BASE + "/knowledge/ask", json=q).status_code == 403
            assert mock.call_count == 1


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


def test_disabled_reviewer(tmp_path: Path) -> None:
    """账号停用使已签署的许可失效。"""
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
        task = approve(c)
        c.post(GOV + "/members/checker/disable").raise_for_status()
        c.post(GOV + f"/approvals/{task}/resume")
        mock.assert_not_called()
