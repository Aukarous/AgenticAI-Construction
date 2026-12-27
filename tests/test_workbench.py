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
        # 即使连接的是演示库，实际调用接口的入口仍然可用。
        expect(page.locator(".tile")).to_have_count(8)
        expect(page.locator(".tile .demo-mark")).to_have_count(1)
        expect(page.locator(".tile:has(.demo-mark)")).to_contain_text("进度与质量")
        expect(page.locator('.tile[data-agent="0"] .demo-mark')).to_have_count(0)
        expect(page.locator(".nav .demo-mark,#notify .demo-mark")).to_have_count(0)
        expect(page.locator('.hero [data-action="new"] .demo-mark')).to_have_count(0)
        expect(page.locator(".name-line .demo-mark")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=tmp_path / "markers.png", full_page=True)
        page.locator(".tile:has(.demo-mark)").click()
        expect(page.locator("#dtitle .demo-mark")).to_contain_text("未接入后端")
        expect(page.locator("#detail [data-start]")).to_have_count(0)
        page.keyboard.press("Escape")
        page.locator('.user [data-action="search"]').click()
        expect(page.locator("#results [data-agent] .demo-mark")).to_have_count(1)
        expect(page.locator("#results [data-task]")).to_have_count(0)
        page.locator("#query").fill("资料检索")
        expect(page.locator("#results [data-agent]")).to_have_count(1)
        expect(page.locator("#results [data-agent] .demo-mark")).to_have_count(0)
        page.locator('.dialog-top [data-action="close"]').click()
        page.locator('.nav [data-page="tasks"]').click()
        expect(page.locator("h1 .demo-mark")).to_have_count(0)
        expect(page.locator(".wide .empty")).to_contain_text("还没有变更申请")
        # 普通 Uvicorn 没有负责接替的父进程，点击时只显示启用说明。
        page.locator("#service-restart").click()
        expect(page.locator("#detail")).to_contain_text("uv run python -m app.server")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="设计协调", exact=True).click()
        expect(page.locator(".co-metrics b")).to_have_text(["5", "5", "2", "3"])
        expect(page.locator("#app .demo-mark")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=tmp_path / "overview.png")
        page.locator('[data-ledger="rfis"]').click()
        expect(page.locator("#co-items .co-line")).to_have_count(3)
        page.locator("#co-generate").click()
        expect(page.locator(".co-report")).to_contain_text("待复核")
        expect(page.locator("#detail .demo-mark")).to_have_count(0)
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


@pytest.mark.parametrize("width", [1440, 390])
def test_knowledge_workbench(site: str, width: int, tmp_path: Path) -> None:
    """在本机浏览器验证上传、核验、检索、证据关联、周报和旧版本导航。"""
    import pymupdf
    from playwright.sync_api import expect, sync_playwright

    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 80), "地下车库净高要求为 2.20 米", fontname="china-s")
        data = pdf.tobytes()
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900}, locale="zh-CN")
        page.set_default_timeout(12000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(site)
        page.locator('.nav [data-page="docs"]').click()
        expect(page.locator("#app .demo-mark")).to_have_count(0)
        page.locator('[data-k="models"]').click()
        expect(page.locator("#detail")).to_contain_text("模型管理")
        expect(page.locator("#detail")).to_contain_text("Qdrant 本地模式")
        page.keyboard.press("Escape")
        page.locator('.page-top [data-k="new"]').click()
        form = page.locator("#kb-upload")
        form.locator("input[type=file]").set_input_files(
            {"name": "车库设计说明.pdf", "mimeType": "application/pdf", "buffer": data}
        )
        for key, value in {
            "code": "A-100",
            "revision": "V1",
            "discipline": "建筑",
            "stage": "施工图",
            "owner": "吴工",
            "source": "项目资料室",
        }.items():
            form.locator(f'[name="{key}"]').fill(value)
        form.locator("button[type=submit]").click()
        expect(page.locator(".kb-detail")).to_contain_text("待检查", timeout=20000)
        page.locator('[data-k="edit-text"]').click()
        expect(page.locator('#detail iframe[title="原始 PDF 第 1 页"]')).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator('#detail textarea[name="text"]').fill("地下车库净高要求为 2.20 米")
        page.get_by_role("button", name="保存核对结果").click()
        expect(page.locator(".kb-detail")).to_contain_text("人工核验")
        page.locator('[data-k="edit"]').click()
        form.locator("select[name=status]").select_option("Approved")
        form.locator("button[type=submit]").click()
        expect(page.locator(".kb-detail")).to_contain_text("已纳入检索")
        page.keyboard.press("Escape")
        expect(page.locator(".kb-file")).to_contain_text("在用")
        page.screenshot(path=tmp_path / "library.png")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator('.nav [data-page="home"]').click()
        page.locator('[data-agent="0"]').first.click()
        search = page.locator("#kb-search")
        expect(page.locator("#app .demo-mark")).to_have_count(0)
        expect(page.locator(".kb-panel")).to_contain_text("语义检索未配置")
        search.locator("input[name=query]").fill("车库净高")
        search.locator('button[value="ask"]').click()
        expect(page.locator("#kb-hits .kb-answer")).to_contain_text("2.20")
        expect(page.locator("#kb-hits .kb-result")).to_contain_text("第 1 页")
        page.screenshot(path=tmp_path / "search.png")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator('#kb-hits [data-k="link"]').click()
        page.locator("#kb-associate select").select_option("SJ-002")
        page.locator("#kb-associate button").click()
        expect(page.locator("#detail")).not_to_be_visible()
        page.get_by_role("button", name="设计协调", exact=True).click()
        expect(page.locator("#co-items .co-cite")).to_contain_text("车库设计说明.pdf")
        page.locator("#co-generate").click()
        expect(page.locator(".co-report")).to_contain_text("车库设计说明.pdf")
        page.locator(".co-report summary").first.click()
        expect(page.locator(".co-report .co-cite")).to_contain_text("2.20")
        page.keyboard.press("Escape")
        page.locator('[data-issue="SJ-002"]').click()
        page.locator("[data-unlink]").click()
        expect(page.locator("#kb-manage")).to_contain_text("尚未关联片段")
        page.locator("#kb-manage input").fill("净高")
        page.locator("#kb-manage form button").click()
        page.locator("[data-attach]").first.click()
        expect(page.locator("[data-unlink]")).to_be_visible()
        # 搜索框获得焦点时，浏览器会先用 Esc 清空文本，使用明确的关闭按钮。
        page.locator('#detail [data-action="close"]').click()
        expect(page.locator("#detail")).not_to_be_visible()
        page.locator('.user [data-action="search"]').click()
        page.locator("#query").fill("净高")
        expect(page.locator('#results [data-k="detail"]')).to_contain_text("车库设计说明.pdf")
        page.locator('#results [data-k="detail"]').first.click()
        page.locator('.kb-detail [data-k="versions"]').click()
        expect(page.locator(".kb-version")).to_have_count(1)
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_change_workbench(site: str, width: int, tmp_path: Path) -> None:
    """从真实工作台发起审查、导入数据、查看进度、签署和回看历史。"""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900}, locale="zh-CN")
        page.set_default_timeout(12000)
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(site)
        expect(page.locator(".tile")).to_have_count(8)
        page.locator(".tile").filter(has_text="造价分析").click()
        page.locator('[data-specialist="cost"]').click()
        expect(page.locator("[name=specialist]:checked")).to_have_count(1)
        page.keyboard.press("Escape")
        page.locator('.hero [data-action="new"]').click()
        form = page.locator("#dc-create")
        expect(form.locator("[name=specialist]:checked")).to_have_count(6)
        for k, v in {
            "title": "幕墙 <审查>",
            "requested_by": "杨工",
            "zone": "A 座",
            "option_a": "原饰面",
            "option_b": "新饰面",
        }.items():
            form.locator(f'[name="{k}"]').fill(v)
        form.locator("#dc-file").set_input_files(
            {
                "name": "inputs.json",
                "mimeType": "application/json",
                "buffer": json.dumps(
                    {
                        "area": 150,
                        "price_a": 40,
                        "price_b": 50,
                        "suppliers": [{"name": "甲", "weeks": 12}],
                    }
                ).encode(),
            }
        )
        expect(form.locator("#dc-import-note")).to_contain_text("已读取")
        page.screenshot(path=tmp_path / "change-edit.png")
        assert page.evaluate(
            "document.querySelector('#detail').scrollWidth<=document.querySelector('#detail').clientWidth"
        )
        form.locator('[value="save"]').click()
        expect(page.locator(".task")).to_contain_text("幕墙 <审查>")
        page.reload()
        page.locator(".task").first.click()
        page.locator("#dc-edit").click()
        expect(form.locator('[name="price_b"]')).to_have_value("50")
        with page.expect_request(lambda r: r.url.endswith("/events"), timeout=30000):
            form.locator('[value="run"]').click()
        expect(page.locator("#dc-status")).to_have_text("待专项复核", timeout=35000)
        expect(page.locator("[data-result]")).to_have_count(6)
        expect(page.locator(".dc-assessment")).to_contain_text("1500.00")
        expect(page.locator("#detail .demo-mark")).to_have_count(0)
        page.screenshot(path=tmp_path / "change-results.png")
        assert page.evaluate(
            "document.querySelector('#detail').scrollWidth<=document.querySelector('#detail').clientWidth"
        )
        page.keyboard.press("Escape")
        page.locator("#notify").click()
        page.locator(".task").first.click()
        page.locator("#dc-review [name=reviewer]").fill("黄工")
        page.locator("#dc-review [name=comment]").fill("请补齐报价")
        page.locator("#dc-review [value=rejected]").click()
        expect(page.locator("#dc-status")).to_have_text("已退回")
        page.keyboard.press("Escape")
        page.reload()
        page.locator(".task").first.click()
        expect(page.locator("#dc-detail .note")).to_contain_text("请补齐报价")
        page.keyboard.press("Escape")
        page.get_by_role("button", name="设计协调", exact=True).click()
        page.locator("[data-from-issue]").first.click()
        expect(form.locator("[name=zone]")).not_to_have_value("")
        assert not errors
        browser.close()
