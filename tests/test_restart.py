"""验证本机重启接口和真实进程更换，所有操作使用临时库及自动分配的端口。"""

import multiprocessing as mp
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import Settings
from app.main import create_app
from app.server import supervise

HEALTH = "/api/v1/health"
RESTART = "/api/v1/service/restart"
INSTANCE = "X-Workbench-Instance"


def test_restart_guards(tmp_path: Path) -> None:
    """拒绝外站、远端、旧实例和重复请求，调用方不能指定进程。"""
    callback = Mock()
    app = create_app(Settings(tmp_path / "guards.sqlite3"), restart=callback)
    origin = "http://127.0.0.1:8010"
    with TestClient(app, base_url=origin, client=("127.0.0.1", 50200)) as client:
        assert "restart.js" in client.get("/").text
        token = client.get(HEALTH).headers[INSTANCE]
        headers = {"Origin": origin, INSTANCE: token}
        assert client.get(RESTART).status_code == 405
        assert client.post(RESTART).status_code == 403
        for forbidden in [
            {**headers, "Origin": "http://localhost:8999"},
            {**headers, "Host": "outside.invalid", "Origin": "http://outside.invalid"},
        ]:
            assert client.post(RESTART, headers=forbidden).status_code == 403
        stale = {**headers, INSTANCE: "old"}
        assert client.post(RESTART, headers=stale).status_code == 409
        callback.assert_not_called()
        assert client.post(RESTART, headers=headers).status_code == 202
        assert client.post(RESTART, headers=headers).status_code == 409
        callback.assert_called_once_with()
    with TestClient(app, base_url=origin, client=("192.0.2.1", 50200)) as remote:
        assert remote.post(RESTART, headers=headers).status_code == 403
    with TestClient(
        create_app(Settings(tmp_path / "plain.sqlite3")),
        base_url=origin,
        client=("127.0.0.1", 50200),
    ) as plain:
        assert INSTANCE not in plain.get(HEALTH).headers
        assert plain.post(RESTART, headers=headers).status_code == 409


@pytest.fixture
def managed_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """在测试私有端口运行父进程循环，退出时只关闭本次测试的服务。"""
    monkeypatch.setenv("COORDINATION_DB", str(tmp_path / "service.sqlite3"))
    monkeypatch.delenv("COORDINATION_MODEL_URL", raising=False)
    monkeypatch.delenv("COORDINATION_MODEL_KEY", raising=False)
    stop = mp.get_context("spawn").Event()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        site = f"http://127.0.0.1:{listener.getsockname()[1]}"
        runner = threading.Thread(target=supervise, args=(listener, stop), daemon=True)
        runner.start()
        try:
            with httpx.Client(base_url=site, trust_env=False, timeout=12) as client:
                assert client.get(HEALTH).status_code == 200
            yield site
        finally:
            stop.set()
            runner.join(timeout=10)
            assert not runner.is_alive()


def test_replacement_keeps_database(managed_site: str) -> None:
    """新进程使用原端口与数据库，旧实例请求不能再次触发重启。"""
    reports = "/api/v1/coordination/reports"
    with httpx.Client(base_url=managed_site, trust_env=False, timeout=10) as client:
        previous = client.get(HEALTH).headers[INSTANCE]
        before = {child.pid for child in mp.active_children()}
        report = client.post(reports, json={}).json()
        # 工作流必须在实际进程替换后从原检查点继续，不能重新执行专业节点。
        change = client.post(
            "/api/v1/changes",
            json={
                "title": "屋面材料调整",
                "zone": "主楼",
                "requested_by": "设计组",
                "option_a": "铝板",
                "option_b": "陶板",
            },
        ).json()
        run = client.post(
            f"/api/v1/changes/{change['id']}/runs", json={"agents": ["cost"]}
        ).json()
        path = f"/api/v1/runs/{run['id']}"
        assert "event: settled" in client.get(path + "/events", timeout=40).text
        paused = client.get(path).json()
        assert paused["status"] == "pending"
        headers = {"Origin": managed_site, INSTANCE: previous}
        assert client.post(RESTART, headers=headers).status_code == 202
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            time.sleep(0.25)
            try:
                current = client.get(HEALTH)
                if current.status_code == 200 and current.headers[INSTANCE] != previous:
                    break
            except httpx.TransportError:
                continue
        else:
            pytest.fail("未检测到新的工作进程")
        after = {child.pid for child in mp.active_children()}
        assert before - after and after - before
        assert client.get(f"{reports}/{report['id']}").json() == report
        assert client.get(path).json() == paused
        signed = client.post(
            path + "/review",
            json={"reviewer": "审查人", "decision": "rejected", "comment": "补充单价"},
            timeout=40,
        ).json()
        assert signed["status"] == "rejected" and signed["findings"] == paused["findings"]
        assert sum(e["action"] == "finding" for e in signed["audit"]) == 1
        assert client.post(RESTART, headers=headers).status_code == 409


@pytest.mark.skipif(os.getenv("RUN_BROWSER") != "1", reason="按需启动本机浏览器")
def test_restart_button(managed_site: str, tmp_path: Path) -> None:
    """在桌面和手机宽度下，实际点击两次重启并核对页面恢复情况。"""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(locale="zh-CN")
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(managed_site)
        button = page.get_by_role("button", name="重启服务", exact=True)
        for width in (320, 390, 761, 820, 910, 1060, 1210, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            expect(button).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            if width == 390:
                page.get_by_role("button", name="设计协调", exact=True).click()
                expect(page.locator(".co-metrics b")).to_have_count(4)
                page.locator("#co-date").fill("2025-05-21")
            page.screenshot(path=tmp_path / f"restart-{width}.png")
            before = page.request.get(managed_site + HEALTH).headers[INSTANCE.lower()]
            with page.expect_response(
                lambda response: response.url.endswith(RESTART)
            ) as response:
                button.click()
            assert response.value.status == 202
            expect(page.locator("#service-restart")).to_be_disabled()
            expect(page.locator("#toast")).to_have_text("服务已重启，连接已恢复", timeout=20000)
            expect(button).to_be_enabled()
            assert page.request.get(managed_site + HEALTH).headers[INSTANCE.lower()] != before
            if width == 390:
                expect(page.locator("#co-date")).to_have_value("2025-05-21")
                expect(page.locator("#co-results")).not_to_have_attribute("aria-busy", "true")
        assert not errors
        browser.close()
