"""在临时项目中验证原件、索引、版本发布和报告引用的一致性。"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.core import Settings
from app.main import create_app

BASE = "/api/v1"
DOCS = BASE + "/documents"
VERSIONS = BASE + "/document-versions"
KB = BASE + "/knowledge"
REPORTS = BASE + "/coordination/reports"
LINKS = BASE + "/issues/SJ-002/documents"
META = {
    "code": "A-100",
    "discipline": "建筑",
    "date": "2025-01-01",
    "revision": "V1",
    "owner": "李工",
    "stage": "施工图",
    "status": "Approved",
    "source": "资料室",
}


def pdf(*pages: str) -> bytes:
    """在内存中生成含真实文字层或空白页的测试原件。"""
    with pymupdf.open() as doc:
        for body in pages:
            page = doc.new_page()
            if body:
                page.insert_text(
                    (40, 80), body, fontname="china-s" if not body.isascii() else "helv"
                )
        return doc.tobytes()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """隔离样例台账，默认不允许任何外部请求。"""
    with TestClient(create_app(Settings(tmp_path / "library.sqlite3", demo=True))) as session:
        yield session


def upload(
    client: TestClient,
    data: bytes,
    filename: str = "建筑 设计.pdf",
    url: str = DOCS + "/upload",
    **changes: str,
) -> httpx.Response:
    """发送真实的 multipart 上传，避免直接调用解析器绕过 FastAPI 校验。"""
    return client.post(url, data={**META, **changes}, files={"file": (filename, data)})


def test_pdf_and_lookup(client: TestClient) -> None:
    """逐页抽取并检索，验证中英文检索、状态过滤和原件下载。"""
    data = pdf(
        "入口雨棚采用铝板",
        "地下车库净高不得小于 2.20 米",
        "Building height respects the skyline.",
    )
    response = upload(client, data)
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["ready"] and item["current"] and item["chunk_count"] == 3
    assert item["date"] == META["date"]
    path = f"{VERSIONS}/{item['id']}"
    assert client.get(path + "/preview").content == data
    parts = client.get(path + "/chunks").json()
    assert [p["page"] for p in parts] == [1, 2, 3]
    assert parts[-1]["topic"] == "建筑高度"
    assert client.get(path + "/chunks?offset=1&limit=1").json() == parts[1:2]
    for mode in ["keyword", "tfidf", "hybrid"]:
        hits = client.post(
            KB + "/search",
            json={"query": "地下车库的净高要求是多少？", "mode": mode, "top_k": 1},
        ).json()
        assert len(hits) == 1 and hits[0]["page"] == 2
        assert hits[0]["sha256"] == item["sha256"] and "2.20" in hits[0]["excerpt"]
        assert hits[0]["score"] > 0 and hits[0]["source"] == "资料室"
    assert client.post(KB + "/search", json={"query": "建筑限高"}).json()[0]["page"] == 3
    assert (
        client.post(
            KB + "/search", json={"query": "净高", "status_in": ["For Coordination"]}
        ).json()
        == []
    )
    assert (
        client.post(KB + "/search", json={"query": "净高", "discipline": "给排水"}).json() == []
    )
    assert client.post(KB + "/reindex").json() == {"chunks": 3, "vectors": 0}
    result = client.post(KB + "/ask", json={"query": "车库净高"}).json()
    assert "2.20" in result["answer"] and result["citations"][0]["page"] == 2
    assert (
        client.post(KB + "/ask", json={"query": "未知词汇海底隧道"}).json()["citations"] == []
    )
    assert client.post(KB + "/search", json={"query": "   "}).status_code == 422
    assert (
        client.post(
            KB + "/search", json={"query": '") * OR ; DROP TABLE ', "top_k": 31}
        ).status_code
        == 422
    )
    assert (
        client.post(KB + "/search", json={"query": '") * OR ; DROP TABLE '}).status_code == 200
    )


def test_title_and_bilingual_terms(client: TestClient) -> None:
    """标题主旨优先于正文引用，英文停车空间也可以通过中文找到。"""
    from app.knowledge.parsers.pdf import topic

    assert topic("Setback\nBuilding height and skyline limits apply.") == "建筑退界"
    raw = b'[{"ifc_id":"S-01","name":"P1","type":"Car Park","storey":"B1"}]'
    assert upload(client, raw, "spaces.json").status_code == 201
    assert client.post(KB + "/search", json={"query": "地下车库"}).json()[0]["ifc_id"] == "S-01"


def test_readiness_and_duplicates(client: TestClient) -> None:
    """不合格的资料可追查，但不得出现在检索、问题依据中。"""
    raw = pdf("消防设计说明")
    item = upload(client, raw, status="Draft", owner=" ", revision="", source="").json()
    assert len(item["problems"]) >= 4 and not item["current"]
    assert upload(client, raw).status_code == 409
    path = f"{VERSIONS}/{item['id']}"
    assert client.get(path + "/readiness").json()["ready"] is False
    assert client.post(KB + "/search", json={"query": "消防"}).json() == []
    chunk = client.get(path + "/chunks").json()[0]
    assert client.post(LINKS, json={"chunk_id": chunk["id"]}).status_code == 409
    fixed = {k: v for k, v in META.items() if k != "code"}
    fixed["status"] = "For Coordination"
    assert client.patch(path, json=fixed).json()["current"]
    assert client.post(path + "/parse").json()["current"]
    assert (
        client.post(KB + "/search", json={"query": "消防"}).json()[0]["chunk_id"] == chunk["id"]
    )
    assert upload(client, raw, url=DOCS + "/1/versions").status_code == 409
    assert client.patch(path, json={**fixed, "revision": "V2"}).status_code == 409
    assert client.patch(path, json={**fixed, "status": "Archived"}).json()["current"] is False
    assert client.post(KB + "/search", json={"query": "消防"}).json() == []
    assert not upload(client, pdf(""), code="blank").json()["ready"]
    assert upload(client, b"bad").status_code == 422
    assert upload(client, b"bad", filename="a.exe").status_code == 415
    assert upload(client, b"bad", filename="a.ifc").status_code == 422
    assert upload(client, b"{}", filename="a.json").status_code == 422
    assert client.get(VERSIONS + "/9999/preview").status_code == 404
    assert len(client.get(DOCS).json()) == 2


def test_versioned_evidence(tmp_path: Path) -> None:
    """新版草稿不挤掉在用版，切换后旧链接需复核，历史报告仍指向原件。"""
    settings = Settings(tmp_path / "project.sqlite3", demo=True)
    with TestClient(create_app(settings)) as session:
        old = pdf("风管净高为 2.20 米")
        first = upload(session, old).json()
        versions = f"{DOCS}/{first['document_id']}/versions"
        link = {"chunk_id": session.get(VERSIONS + "/1/chunks").json()[0]["id"]}
        for _ in range(2):
            assert session.post(LINKS, json=link).status_code == 201
        assert len(session.get(LINKS).json()) == 1
        draft = upload(
            session, pdf("新方案为 2.40 米"), url=versions, revision="V2", status="Draft"
        ).json()
        assert not draft["current"]
        assert session.get(DOCS + "/1").json()["id"] == first["id"]
        report = session.post(REPORTS, json={}).json()
        citations = report["result"]["statistics"]["citations"]
        assert len(citations) == 1 and citations[0]["issue_id"] == "SJ-002"
        assert report["result"]["statistics"]["unlinked_issues"] == 1
        assert "document:1#1" in report["audit"][0]["sources"]
        assert session.patch(
            VERSIONS + "/2",
            json={**{k: v for k, v in META.items() if k != "code"}, "revision": "V2"},
        ).json()["current"]
        assert sum(item["current"] for item in session.get(versions).json()) == 1
        assert not session.post(VERSIONS + "/1/parse").json()["current"]
        assert session.post(KB + "/search", json={"query": "风管"}).json() == []
        assert session.post(LINKS, json=link).status_code == 409
        current = session.post(REPORTS, json={}).json()["result"]["statistics"]
        assert current["outdated"] == ["SJ-002"] and not current["citations"]
        assert session.delete(LINKS + "/1").status_code == 200
    with TestClient(create_app(settings)) as session:
        assert session.get(REPORTS + "/1/citations").json() == citations
        assert session.get(REPORTS + "/1").json() == report
        assert session.get(VERSIONS + "/1/preview").content == old
        assert session.get(KB + "/statistics").json()["versions"] == 2
        assert (
            session.post(KB + "/search", json={"query": "新方案"}).json()[0]["revision"] == "V2"
        )


def test_excerpt_and_original_integrity(tmp_path: Path) -> None:
    """长页命中位置与用户确认一致，原件损坏后当前检索失效而历史引用保留。"""
    config = Settings(tmp_path / "integrity.sqlite3", demo=True)
    with pymupdf.open() as document:
        page = document.new_page()
        for line in range(35):
            page.insert_text((40, 45 + line * 16), f"Design notes for the entrance {line}.")
        page.insert_text((40, 650), "Ventilation clearance shall be 2.40 m.")
        raw = document.tobytes()
    with TestClient(create_app(config)) as session:
        item = upload(session, raw).json()
        query = {"query": "ventilation"}
        hit = session.post(KB + "/search", json=query).json()[0]
        assert hit["excerpt_start"] > 0 and "2.40" in hit["excerpt"]
        link = {"chunk_id": hit["chunk_id"], "excerpt_start": hit["excerpt_start"]}
        assert session.post(LINKS, json=link).status_code == 201
        report = session.post(REPORTS, json={}).json()
        snapshot = report["result"]["statistics"]["citations"][0]
        assert snapshot["excerpt"] == hit["excerpt"]
        path = tmp_path / "documents" / config.database.name / item["sha256"]
        path.write_bytes(b"unavailable")
        assert session.get(VERSIONS + "/1/preview").status_code == 409
        assert session.post(KB + "/search", json=query).json() == []
        assert session.post(LINKS, json=link).status_code == 409
        latest = session.get(BASE + "/coordination/statistics").json()
        assert latest["outdated"] == ["SJ-002"] and latest["citations"] == []
        assert session.get(REPORTS + "/1/citations").json() == [snapshot]


def test_ifc_and_space_list(client: TestClient) -> None:
    """生成带聚合关系的模型，确认楼层取自空间层级而非空间长名称。"""
    import ifcopenshell
    from ifcopenshell.guid import new

    model = ifcopenshell.file(schema="IFC4")
    level = model.create_entity("IfcBuildingStorey", GlobalId=new(), Name="地下二层")
    guid = new()
    room = model.create_entity(
        "IfcSpace", GlobalId=guid, Name="水泵房", LongName="消防泵房", ObjectType="设备房"
    )
    model.create_entity(
        "IfcRelAggregates", GlobalId=new(), RelatingObject=level, RelatedObjects=[room]
    )
    result = upload(client, model.to_string().encode(), "建筑模型.ifc")
    assert result.status_code == 201, result.text
    hit = client.post(KB + "/search", json={"query": "水泵房"}).json()[0]
    assert hit["ifc_id"] == guid and hit["storey"] == "地下二层" and hit["page"] is None
    assert client.post(KB + "/search", json={"query": guid}).json()[0]["ifc_id"] == guid
    raw = b'[{"ifc_id":"GID1","name":"Plant Room","type":"Mechanical","storey":"B1"}]'
    assert upload(client, raw, "spaces.json", code="B-01").json()["current"]
    assert (
        client.post(KB + "/search", json={"query": "GID1", "kind": "json"}).json()[0]["ifc_id"]
        == "GID1"
    )


def response(body: dict[str, object]) -> httpx.Response:
    """构造本地模拟响应，验证分支但不向外发送真实资料。"""
    return httpx.Response(
        200, request=httpx.Request("POST", "https://example.invalid"), json=body
    )


def test_optional_models_and_embeddings(tmp_path: Path) -> None:
    """外部服务必须显式启用，扫描识别先进入人工核验，错误回答回退。"""
    config = Settings(
        tmp_path / "ai.sqlite3",
        knowledge_ai=True,
        model_url="https://example.invalid",
        model_key="testing",
        embedding_url="https://example.invalid",
        embedding_model="demo",
        embedding_key="test",
        internal_external=True,
    )
    with (
        TestClient(create_app(config)) as session,
        patch("app.knowledge.models.httpx.post") as send,
    ):
        from authorization import accounts, classify

        accounts(config, session)
        classify(session, upload(session, pdf("车库净高为 2.20 米")).json()["id"])
        session.post(KB + "/ask", json={"query": "车库"})
        send.assert_not_called()
        send.return_value = response(
            {"choices": [{"message": {"content": "车库净高为 2.20 米 [1]"}}]}
        )

        def ask() -> httpx.Response:
            """配置启用后可连续调用。"""
            return session.post(KB + "/ask", json={"query": "车库", "use_model": True})

        result = ask().json()
        assert result["method"] == "gpt-6-luna"
        send.return_value = response(
            {"choices": [{"message": {"content": "车库净高为 2.20 毫米 [1]"}}]}
        )
        assert ask().json()["method"].startswith("原文摘录")
        send.return_value = response({"choices": [{"message": {"content": "错误 99 米 [5]"}}]})
        assert ask().json()["method"].startswith("原文摘录")
        send.return_value = response(
            {"choices": [{"message": {"content": "识别得到的扫描文字"}}]}
        )
        scanned = upload(session, pdf(""), code="scan", vision="true").json()
        assert not scanned["ready"] and scanned["status"] == "Draft"
        classify(session, scanned["id"], "public")
        session.headers.update({"x-data-level": "public"})
        session.post(f"{VERSIONS}/{scanned['id']}/parse?vision=true").raise_for_status()
        assert send.call_args.kwargs["json"]["model"] == "gpt-6.1-terra"
        scan_path = f"{VERSIONS}/{scanned['id']}"
        part_id = session.get(scan_path + "/chunks").json()[0]["id"]
        retried = session.post(scan_path + f"/chunks/{part_id}/recognize")
        assert retried.status_code == 200 and retried.json()["status"] == "Draft"
        assert session.get(scan_path + "/chunks").json()[0]["extraction"] == "gpt-6.1-terra"
        send.return_value = response({"data": [{"index": 0, "embedding": [1, 0]}]})
        assert session.post(KB + "/reindex?vectors=true").json()["vectors"] == 1
        assert (
            session.post(KB + "/search", json={"query": "语义匹配", "mode": "semantic"}).json()[
                0
            ]["code"]
            == "A-100"
        )


def test_system_model_key_keeps_summary_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """系统密钥只发往官方地址，零散自定义配置不能混用系统密钥。"""
    monkeypatch.delenv("PROJECT_PRIVATE_URL", raising=False)
    monkeypatch.delenv("PROJECT_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.delenv("COORDINATION_MODEL_URL", raising=False)
    monkeypatch.delenv("COORDINATION_MODEL_KEY", raising=False)
    monkeypatch.delenv("KNOWLEDGE_AI", raising=False)
    settings = Settings.from_env()
    assert settings.model_available and not settings.summary_ai
    assert settings.openai_native
    assert settings.model_url == "https://api.openai.com/v1/chat/completions"
    monkeypatch.setenv("COORDINATION_MODEL_URL", "https://example.invalid")
    settings = Settings.from_env()
    assert (
        settings.model_key == "" and not settings.model_available and not settings.openai_native
    )


def test_official_client_uses_fixed_openai_address(tmp_path: Path) -> None:
    """官方客户端固定连接地址，测试不访问外部服务。"""
    from openai import APIStatusError, APITimeoutError

    config = Settings(
        tmp_path / "official.sqlite3",
        knowledge_ai=True,
        model_url="https://api.openai.com/v1/chat/completions",
        model_key="test-key",
        openai_native=True,
    )
    with TestClient(create_app(config)) as session, patch("app.knowledge.models.OpenAI") as sdk:
        mocked = sdk.return_value.__enter__.return_value
        mocked.chat.completions.create.return_value.choices[0].message.content = "OK"
        result = session.post(BASE + "/models/text/test")
        assert result.status_code == 200 and result.json()["success"]
        assert sdk.call_args.kwargs["base_url"] == "https://api.openai.com/v1"
        assert mocked.chat.completions.create.call_args.kwargs["model"] == "gpt-6-luna"

        # 官方客户端异常可包含响应原文或访问地址，审计中只保留错误类别。
        request = httpx.Request("POST", "https://example.invalid/?key=private-trace")
        create = mocked.chat.completions.create
        create.side_effect = APIStatusError(
            "private-body", response=httpx.Response(429, request=request), body=None
        )
        assert session.post(BASE + "/models/text/test").status_code == 502
        create.side_effect = APITimeoutError(request=request)
        assert session.post(BASE + "/models/vision/test").status_code == 502
        history = session.get(BASE + "/governance/calls")
        assert history.json()[0]["detail"]["reason"] == "模型请求超时"
        assert history.json()[1]["detail"]["reason"] == "模型服务返回 HTTP 429"
        assert "private-trace" not in history.text and "private-body" not in history.text


def test_human_edit_requires_reapproval(client: TestClient) -> None:
    """人工核对会使原版本立即退出可检索范围，重新批准后使用修正文本。"""
    version = upload(client, pdf("车库净高为 2.20 米")).json()
    path = f"{VERSIONS}/{version['id']}"
    piece = client.get(path + "/chunks").json()[0]
    changed = client.patch(path + f"/chunks/{piece['id']}", json={"text": "车库净高为 2.30 米"})
    assert changed.status_code == 200
    assert changed.json()["status"] == "Draft" and not changed.json()["current"]
    assert client.post(KB + "/search", json={"query": "车库净高"}).json() == []
    meta = {k: v for k, v in META.items() if k != "code"}
    assert client.patch(path, json=meta).json()["current"]
    hits = client.post(KB + "/search", json={"query": "车库净高"}).json()
    assert "2.30" in hits[0]["excerpt"]


def test_local_vectors_and_invalidated_version(tmp_path: Path) -> None:
    """用本地真实模型和 Qdrant 验证语义命中及失效版本隔离。"""
    from app.knowledge.local_embedding import MODEL_HOME
    from app.knowledge.vectorstore import _close_clients

    if not (MODEL_HOME / "model.onnx").is_file():
        pytest.skip("未下载可选的本地模型")
    config = Settings(tmp_path / "local.sqlite3", local_embedding=True)
    with TestClient(create_app(config)) as session:
        first = upload(session, pdf("地库底板渗漏，安排防水班组注浆堵缝。")).json()
        result = session.post(KB + "/reindex?vectors=true")
        assert result.status_code == 200, result.text
        result = session.post(
            KB + "/search", json={"query": "地下室漏水如何处理", "mode": "vector"}
        )
        assert result.status_code == 200, result.text
        assert result.json()[0]["version_id"] == first["id"]
    _close_clients()
    with TestClient(create_app(config)) as session:
        # 重新打开本地数据库后，索引仍可查询，无需重新向量化。
        result = session.post(
            KB + "/search", json={"query": "地下室漏水如何处理", "mode": "vector"}
        )
        assert result.status_code == 200, result.text
        assert result.json()[0]["version_id"] == first["id"]
        path = f"{VERSIONS}/{first['id']}"
        changed = {k: v for k, v in META.items() if k != "code"}
        changed["status"] = "Archived"
        assert session.patch(path, json=changed).status_code == 200
        # 向量清理可能尚未执行，SQLite 仍必须阻止历史版本进入结果。
        result = session.post(KB + "/search", json={"query": "地下室漏水", "mode": "vector"})
        assert result.status_code == 409 or result.json() == []
    _close_clients()


def test_private_only_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """仅配置私有服务时，样例、问答、图文识别和周报均只访问指定端点。"""
    from dataclasses import replace

    from authorization import accounts, classify

    for key in (
        "COORDINATION_MODEL_URL",
        "COORDINATION_MODEL_KEY",
        "OPENAI_API_KEY",
        "KNOWLEDGE_AI",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PROJECT_PRIVATE_URL", "https://private.invalid/chat?token=hidden")
    monkeypatch.setenv("PROJECT_PRIVATE_KEY", "fixture-secret")
    # 即使内部允许外发，也不得把私有密钥交给缺少凭据的外部服务。
    monkeypatch.setenv("PROJECT_ALLOW_INTERNAL", "1")
    cfg = replace(
        Settings.from_env(), database=tmp_path / "private.db", demo=False, local_embedding=False
    )
    assert cfg.model_available and cfg.summary_ai and not cfg.external_available
    monkeypatch.setenv("KNOWLEDGE_AI", "0")
    assert not Settings.from_env().model_available
    monkeypatch.delenv("PROJECT_PRIVATE_KEY")
    assert not Settings.from_env().private_available
    with (
        TestClient(create_app(cfg)) as client,
        patch("app.knowledge.models.httpx.post") as send,
        patch("app.knowledge.models.OpenAI") as sdk,
    ):
        accounts(cfg, client)
        headers = {"X-Data-Level": "restricted"}
        state = client.get(BASE + "/models/status")
        assert state.json()["text"]["configured"] and state.json()["vision"]["configured"]
        assert state.json()["probe"] == "private" and "hidden" not in state.text
        assert "本机" in client.get(BASE + "/models/status", headers=headers).json()["guidance"]
        send.return_value = response(
            {"choices": [{"message": {"content": "车库净高 2.20 米 [1]"}}]}
        )
        for kind in ["text", "vision"]:
            assert client.post(BASE + "/models/" + kind + "/test").json()["success"]
        vid = upload(client, pdf("车库净高 2.20 米")).json()["id"]
        classify(client, vid)
        query = {"query": "车库净高", "use_model": True}
        assert client.post(KB + "/ask", json=query).json()["method"] == cfg.text_model
        scan = upload(client, pdf(""), code="scan", vision="true").json()["id"]
        classify(client, scan, "confidential")
        client.post(f"{VERSIONS}/{scan}/parse?vision=true").raise_for_status()
        assert send.call_args.kwargs["json"]["model"] == cfg.vision_model
        send.return_value = response({"choices": [{"message": {"content": "错误 999 项"}}]})
        client.post(
            BASE + "/coordination/reports", json={"as_of": "2026-01-01"}
        ).raise_for_status()
        assert send.call_count == 5
        for attempt in send.call_args_list:
            assert attempt.args[0] == cfg.private_url
            assert attempt.kwargs["headers"]["Authorization"] == "Bearer fixture-secret"
        sdk.assert_not_called()
        records = client.get(BASE + "/governance/calls")
        assert len(records.json()) == 5
        assert all("private.invalid" in r["detail"]["target"] for r in records.json())
        assert "hidden" not in records.text and "fixture-secret" not in records.text
        client.post(KB + "/ask", json=query, headers=headers)
        assert send.call_count == 5


def test_probe_history_and_retry(tmp_path: Path) -> None:
    """固定样例失败后可直接重试，各次测试按账号和请求编号独立展示。"""
    from authorization import accounts, login

    cfg = Settings(
        tmp_path / "probe.db",
        knowledge_ai=True,
        model_url="https://example.invalid",
        model_key="fixture",
    )
    path = BASE + "/models"
    calls = BASE + "/governance/calls"
    with TestClient(create_app(Settings(tmp_path / "missing.db"))) as demo:
        assert demo.get(path + "/status").json()["probe"] is None
        assert demo.post(path + "/text/test").status_code == 409
        assert demo.get(calls).json()[0]["status"] == "denied"
    with (
        TestClient(create_app(cfg)) as client,
        patch("app.knowledge.models.httpx.post") as send,
    ):
        accounts(cfg, client)
        assert "缺少" in client.get(path + "/status").json()["guidance"]
        send.side_effect = httpx.TimeoutException("secret-trace")
        assert client.post(path + "/text/test").status_code == 502
        send.side_effect = None
        send.return_value = response({"choices": [{"message": {"content": " "}}]})
        assert client.post(path + "/vision/test").status_code == 502
        send.return_value = response({"choices": [{"message": {"content": "OK"}}]})
        assert client.post(path + "/text/test").json()["success"]
        with patch("app.models.api.embed_local", side_effect=[[[1.0]], [[0.0] * 512]]):
            assert client.post(path + "/embedding/test").status_code == 502
            assert client.post(path + "/embedding/test").json()["success"]
        records = client.get(calls)
        assert [r["status"] for r in records.json()] == [
            "success",
            "failed",
            "success",
            "failed",
            "failed",
        ]
        assert len({r["task"] for r in records.json()}) == 5
        assert records.json()[4]["detail"]["reason"] == "模型请求超时"
        assert records.json()[3]["detail"]["reason"] == "模型返回空内容"
        assert records.json()[1]["detail"]["reason"] == "本地向量维度异常"
        assert "reason" not in records.json()[0]["detail"]
        assert "secret-trace" not in records.text and "base64" not in records.text
        login(client, "checker")
        assert client.get(calls).json() == []
