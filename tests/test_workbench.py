"""用真实浏览器验证工作台跳转、复核持久化和移动端布局。"""

import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import pytest
import uvicorn

from app.core import ROOT, Settings
from app.main import create_app

pytestmark = pytest.mark.skipif(os.getenv("RUN_BROWSER") != "1", reason="按需启动本机浏览器")


@pytest.fixture
def site(tmp_path: Path) -> Iterator[str]:
    """绑定系统分配的回环端口，测试结束时关闭临时服务。"""
    app = create_app(Settings(tmp_path / "test.sqlite3", demo=True))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [listener]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


@pytest.mark.parametrize("width", [1440, 390])
def test_workbench(site: str, width: int, tmp_path: Path) -> None:
    """验证原离线页、服务版台账、复核弹窗及刷新后回读历史。"""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900}, locale="zh-CN")
        page.set_default_timeout(5000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((ROOT / "index.html").as_uri())
        expect(page.locator(".hero")).to_be_visible()
        expect(page.locator(".nav")).not_to_contain_text("设计协调")
        expect(page.locator("#service-restart")).to_have_count(0)
        page.goto(site)
        # 普通 Uvicorn 没有负责接替的父进程，点击时只显示启用说明。
        page.locator("#service-restart").click()
        expect(page.locator("#detail")).to_contain_text("uv run python -m app.server")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="设计协调", exact=True).click()
        expect(page.locator(".co-metrics b")).to_have_text(["5", "5", "2", "3"])
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=tmp_path / "overview.png")
        page.locator('[data-ledger="rfis"]').click()
        expect(page.locator("#co-items .co-line")).to_have_count(3)
        page.locator("#co-generate").click()
        expect(page.locator(".co-report")).to_contain_text("待复核")
        page.locator("#co-reviewer").fill("周工")
        page.locator("#co-comment").fill("已核对 <b>依据</b>")
        page.locator('#co-review button[value="approved"]').click()
        expect(page.locator(".co-report")).to_contain_text("已通过")
        expect(page.locator(".co-report")).to_contain_text("已核对 <b>依据</b>")
        page.screenshot(path=tmp_path / "review.png")
        page.reload()
        expect(page.locator(".co-history")).to_contain_text("已通过")
        page.locator(".co-history").click()
        expect(page.locator(".co-report")).to_contain_text("周工")
        expect(page.locator("#co-review")).to_have_count(0)
        page.keyboard.press("Escape")
        page.locator("#co-import").click()
        batch = {
            "issues": [
                {
                    "issue_id": "X-01",
                    "discipline": "电气",
                    "zone": "屋面",
                    "description": "<b>新增问题</b>",
                    "raised_date": date.today().isoformat(),
                    "due_date": date.today().isoformat(),
                    "status": "Open",
                }
            ]
        }
        page.locator("#co-file").set_input_files(
            {
                "name": "records.json",
                "mimeType": "application/json",
                "buffer": json.dumps(batch).encode(),
            }
        )
        page.get_by_role("button", name="确认导入").click()
        expect(page.locator("#co-items")).to_contain_text("<b>新增问题</b>")
        page.locator("#co-date").fill((date.today() - timedelta(days=30)).isoformat())
        expect(page.locator(".co-metrics b")).to_have_text(["0", "0", "0", "0"])
        page.locator('.nav [data-page="home"]').click()
        expect(page.locator(".hero")).to_be_visible()
        assert not errors
        browser.close()
