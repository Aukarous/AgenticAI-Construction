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
def site(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[str]:
    """绑定系统分配的回环端口，测试结束时关闭临时服务。"""
    config = Settings(tmp_path / "test.sqlite3", demo=True, **getattr(request, "param", {}))
    app = create_app(config)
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
        expect(page.locator(".tile .demo-mark")).to_have_count(0)
        expect(page.locator('.tile[data-agent="0"] .demo-mark')).to_have_count(0)
        expect(page.locator(".nav .demo-mark,#notify .demo-mark")).to_have_count(0)
        expect(page.locator('.hero [data-action="new"] .demo-mark')).to_have_count(0)
        expect(page.locator(".name-line .demo-mark")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(timeout=30000, path=tmp_path / "markers.png", full_page=True)
        page.locator(".tile").filter(has_text="进度与质量").click()
        expect(page.locator("#site")).to_be_visible()
        page.keyboard.press("Escape")
        page.locator('.user [data-action="search"]').click()
        expect(page.locator("#results [data-agent] .demo-mark")).to_have_count(0)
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
        page.screenshot(timeout=30000, path=tmp_path / "overview.png")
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
        page.screenshot(timeout=30000, path=tmp_path / "review.png")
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
        page.screenshot(timeout=30000, path=tmp_path / "library.png")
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
        page.screenshot(timeout=30000, path=tmp_path / "search.png")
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
        page.screenshot(timeout=30000, path=tmp_path / "change-edit.png")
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
        page.screenshot(timeout=30000, path=tmp_path / "change-results.png")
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


@pytest.mark.parametrize("width", [1440, 390])
def test_review_desk(site: str, width: int) -> None:
    """从资料目录发起实际审查并检查证据、版本和账号提示。"""
    from playwright.sync_api import expect, sync_playwright
    from test_checks import sheet
    from test_knowledge import META

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.set_default_timeout(10000)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        response = page.request.post(
            site + "/api/v1/documents/upload",
            multipart={
                **META,
                "file": {
                    "name": "doors.xlsx",
                    "mimeType": "application/octet-stream",
                    "buffer": sheet(("D7", "门", "耐火等级", "TBD", "")),
                },
            },
        )
        assert response.ok, response.text()
        page.goto(site)
        page.locator('.nav [data-page="docs"]').click()
        page.locator("[data-checks]").click()
        desk = page.locator("#review-desk")
        expect(desk.locator("[name=versions]")).to_have_count(1)
        desk.locator("[name=versions]").check()
        desk.locator('[name=rules][value="1"]').check()
        desk.locator("#rd-launch button[type=submit]").click()
        expect(desk.locator("#rd-list article")).to_have_count(1, timeout=15000)
        desk.locator("#rd-list summary").first.click()
        expect(desk.locator("#rd-list")).to_contain_text("D7")
        assert desk.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        desk.locator("[data-r=rules]").click()
        expect(desk.locator("form[data-form=rule]")).to_be_visible()
        desk.locator("[data-r=access]").click()
        expect(desk).to_contain_text("初始化")
        assert not errors
        browser.close()


def _review_account(tmp_path: Path) -> None:
    """为浏览器使用的临时项目添加本机管理员。"""
    from app.governance.access import Member, add
    from app.repository import Repository

    db = Repository(Settings(tmp_path / "test.sqlite3", demo=True))
    with db.transaction(write=True) as tx:
        add(
            tx,
            Member(name="manager", password="test-fixture-password", role="admin"),
            first=True,
        )


def test_review_closure(site: str, tmp_path: Path) -> None:
    """从发现问题到换版复查、关闭并下载报告，检查同一账号下的完整历史。"""
    from playwright.sync_api import expect, sync_playwright
    from test_checks import sheet
    from test_knowledge import META

    _review_account(tmp_path)
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(15000)
        page.goto(site)
        desk = page.locator("#review-desk")
        form = desk.locator('[data-form="login"]')
        form.locator("[name=name]").fill("manager")
        form.locator("[name=password]").fill("test-fixture-password")
        with page.expect_navigation():
            form.locator("button").click()
        response = page.request.post(
            site + "/api/v1/documents/upload",
            multipart={
                **META,
                "file": {
                    "name": "doors.xlsx",
                    "mimeType": "application/octet-stream",
                    "buffer": sheet(("D7", "门", "耐火等级", "TBD", "")),
                },
            },
        )
        assert response.ok, response.text()
        page.locator('.nav [data-page="docs"]').click()
        page.locator("[data-checks]").click()
        # 同一用户发布规则后可直接执行，报告应沿用核准人。
        desk.locator("[data-r=rules]").click()
        desk.locator('[data-r=copy][data-id="1"]').click()
        rule = desk.locator('[data-form="rule"]')
        rule.locator("[name=name]").fill("本地门检查")
        with page.expect_response(
            lambda r: r.url.endswith("/checks/rules") and r.request.method == "POST"
        ) as published:
            rule.locator("button").click()
        assert published.value.ok, published.value.text()
        key = str(published.value.json()["id"])
        expect(desk.locator(".rd-item").filter(has_text="本地门检查")).to_contain_text(
            "核准人 · manager"
        )
        desk.locator('[data-r=launch][data-id=""]').click()
        expect(desk.locator("[name=versions]")).to_have_count(1)
        desk.locator("[name=versions]").check()
        desk.locator(f'[name=rules][value="{key}"]').check()
        desk.locator("#rd-launch button[type=submit]").click()
        expect(desk.locator("#rd-list article")).to_have_count(1, timeout=15000)
        desk.locator("#rd-list summary").first.click()
        expect(desk.locator("#rd-list")).to_contain_text("D7")

        review = desk.locator('[data-form="review"]')
        review.locator("[name=action]").select_option("confirmed")
        review.locator("[name=reason]").fill("核对原件缺项")
        review.locator("button").click()
        expect(desk.locator("#rd-list")).to_contain_text("核对原件缺项")
        # 只通过接口准备新版原件，其余操作均走工作台。
        updated = page.request.post(
            site + f"/api/v1/documents/{response.json()['document_id']}/versions",
            multipart={
                **{k: v for k, v in META.items() if k != "code"},
                "revision": "V2",
                "file": {
                    "name": "doors-v2.xlsx",
                    "mimeType": "application/octet-stream",
                    "buffer": sheet(("D7", "门", "耐火等级", "A", "")),
                },
            },
        )
        assert updated.ok, updated.text()
        desk.locator('[data-r=launch][data-id="1"]').click()
        expect(desk.locator("[name=versions]:checked")).to_have_value(str(updated.json()["id"]))
        expect(desk.locator("[name=rules]:checked")).to_have_value(key)
        desk.locator("#rd-launch button[type=submit]").click()
        expect(desk.locator("#rd-report h3").first).to_have_text("审查 #2")
        expect(desk.locator('[data-r=export][data-id="2"]')).to_be_visible()
        expect(desk.locator("#rd-list article")).to_have_count(0)
        desk.locator('[data-r=runs][data-id="1"]').click()
        desk.locator("#rd-list summary").click()
        review.locator("[name=action]").select_option("resolved")
        review.locator("[name=child]").fill("2")
        review.locator("[name=reason]").fill("新版已补全")
        review.locator("button").click()
        expect(desk.locator("#rd-list")).to_contain_text("新版已补全")
        with page.expect_download() as download:
            desk.locator('[data-r=export][data-id="1"]').click()
        file = download.value
        assert file.suggested_filename.endswith("-1.json")
        evidence = json.loads(file.path().read_text(encoding="utf8"))
        assert evidence["report"]["snapshot"][0]["revision"] == "V1"
        assert evidence["report"]["coverage"][0]["approver"] == "manager"
        finding = evidence["findings"][0]
        assert finding["status"] == "resolved" and finding["evidence"][0]["object_id"] == "D7"
        assert [(h["actor"], h["action"], h["child"]) for h in finding["history"]] == [
            ("manager", "confirmed", None),
            ("manager", "resolved", 2),
        ]
        browser.close()


@pytest.mark.parametrize(
    "site",
    [
        dict(
            knowledge_ai=True,
            internal_external=True,
            model_key="test",
            model_url="https://example.invalid",
        )
    ],
    indirect=True,
)
def test_review_login(site: str, tmp_path: Path) -> None:
    """初始化后从登录、分级、查看模型配置到退出，验证浏览器会话与实际权限。"""
    from unittest.mock import patch

    from playwright.sync_api import expect, sync_playwright
    from test_knowledge import META, pdf, response

    _review_account(tmp_path)

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(14000)
        page.goto(site)
        desk = page.locator("#review-desk")
        form = desk.locator('[data-form="login"]')
        form.locator("[name=name]").fill("manager")
        form.locator("[name=password]").fill("test-fixture-password")
        with page.expect_navigation():
            form.locator("button").click()
        result = page.request.post(
            site + "/api/v1/documents/upload",
            multipart={
                **META,
                "file": {
                    "name": "garage.pdf",
                    "mimeType": "application/pdf",
                    "buffer": pdf("车库净高 2.20 米"),
                },
            },
        )
        assert result.ok, result.text()
        page.locator(".person").click()
        expect(desk).to_contain_text("manager")
        level = desk.locator('[data-form="level"]').first
        level.locator("[name=reason]").fill("按测试资料目录核定")
        level.locator("button").click()
        expect(level).to_contain_text("内部")
        expect(level).not_to_contain_text("待分级")
        # 查看模型管理后可直接提问，并能查到两次调用结果。
        desk.locator("[data-r=close]").click()
        page.locator('.nav [data-page="docs"]').click()
        page.locator('[data-k="models"]').click()
        dialog = page.locator("#detail")
        expect(dialog).to_contain_text("example.invalid")
        expect(dialog.locator('[data-k="authorize-model"]')).to_have_count(0)
        expect(dialog).to_contain_text("配置并启用后可直接调用")
        # 连通测试失败和重试均应在当前弹窗反馈，并进入个人记录。
        import httpx

        with patch("app.knowledge.models.httpx.post") as probe:
            probe.side_effect = httpx.TimeoutException("测试超时")
            button = dialog.locator('[data-k="test-text"]')
            button.click()
            expect(dialog.locator("#kb-test-result")).to_contain_text("重试")
            probe.side_effect = None
            probe.return_value = response({"choices": [{"message": {"content": "OK"}}]})
            button.click()
            expect(dialog.locator("#kb-test-result")).to_contain_text("模型测试通过")
        page.keyboard.press("Escape")
        with patch("app.knowledge.models.httpx.post") as outbound:
            outbound.return_value = response(
                {"choices": [{"message": {"content": "车库净高 2.20 米 [1]"}}]}
            )
            page.locator('[data-k="search"]').click()
            form = page.locator("#kb-search")
            form.locator('[name="use_model"]').check()
            for query in ["车库净高", "车库"]:
                form.locator('[name="query"]').fill(query)
                with page.expect_response(lambda r: r.url.endswith("/knowledge/ask")) as answer:
                    form.locator('[value="ask"]').click()
                assert answer.value.ok, answer.value.text()
                expect(page.locator(".kb-answer")).to_contain_text("2.20")
            assert outbound.call_count == 2
            page.locator(".person").click()
            desk.locator("[data-r=calls]").click()
            expect(desk).to_contain_text("example.invalid")
            expect(desk.get_by_text("已完成", exact=True)).to_have_count(3)
            expect(desk.locator("[data-r=approve]")).to_have_count(0)
        desk.locator("[data-r=access]").click()
        # 用户在分级页选择受限后，周报仍可生成，但禁止发出网络请求。
        desk.locator('[name="declared"]').select_option("restricted")
        desk.locator("[data-r=close]").click()
        page.get_by_role("button", name="设计协调", exact=True).click()
        with patch("app.llm.httpx.post") as send:
            with page.expect_request(
                lambda req: req.url.endswith("/coordination/reports") and req.method == "POST"
            ) as report:
                page.locator("#co-generate").click()
            assert report.value.headers["x-data-level"] == "restricted"
            expect(page.locator(".co-report")).to_contain_text("本地模板")
            send.assert_not_called()
        page.keyboard.press("Escape")
        page.locator(".person").click()
        desk.locator("[data-r=calls]").click()
        expect(desk).to_contain_text("已拦截")
        expect(desk).to_contain_text("调用失败")
        expect(desk).to_contain_text("模型请求超时")
        desk.locator("[data-r=access]").click()
        desk.locator('[name="declared"]').select_option("internal")
        desk.locator("[data-r=close]").click()

        # 真实上传空白页，先模拟网络故障，再从同一个按钮重试并读取草稿。
        scanned = page.request.post(
            site + "/api/v1/documents/upload",
            multipart={
                **META,
                "code": "SCAN-05",
                "vision": "true",
                "file": {
                    "name": "scan-page.pdf",
                    "mimeType": "application/pdf",
                    "buffer": pdf(""),
                },
            },
        )
        assert scanned.ok, scanned.text()
        scan_id = scanned.json()["id"]
        assert page.request.patch(
            site + f"/api/v1/document-versions/{scan_id}/classification",
            data={"level": "internal", "reason": "测试扫描页"},
        ).ok
        page.locator('.nav [data-page="docs"]').click()
        page.locator(f'[data-k="detail"][data-id="{scan_id}"]').first.click()
        retry = dialog.locator('[data-k="recognize-page"]').first
        with patch("app.knowledge.models.httpx.post") as service:
            service.side_effect = httpx.TimeoutException("测试超时")
            retry.click()
            expect(dialog.locator("[data-scan-error]")).to_contain_text("重试")
            expect(retry).to_be_enabled()
            expect(retry).to_have_text("识别本页")
            service.side_effect = None
            service.return_value = response(
                {"choices": [{"message": {"content": "识别重试成功"}}]}
            )
            retry.click()
            expect(dialog).to_contain_text("识别重试成功")
            expect(dialog.locator("[data-scan-error]")).to_have_count(0)
            assert service.call_count == 2
        page.keyboard.press("Escape")
        page.locator(".person").click()
        desk.locator("[data-r=calls]").click()
        expect(desk.get_by_text("单页识别", exact=True)).to_have_count(2)
        desk.locator("[data-r=access]").click()
        with page.expect_navigation():
            desk.locator("[data-r=logout]").click()
        expect(desk.locator("[data-form=login]")).to_be_visible()
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_analysis_workbench(site: str, width: int) -> None:
    """从服务卡片录入两版、补价、复算、回看导出，并将快照写入审查。"""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 880})
        page.set_default_timeout(6000)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(site)
        page.locator(".tile").filter(has_text="造价分析").click()
        page.locator('[data-measure="cost"]').click()
        panel = page.locator("#ledger")

        def click(label: str) -> None:
            """按可见名称点击，避免依赖布局顺序。"""
            panel.get_by_role("button", name=label, exact=True).click()

        click("新建清单")
        for section, fields in {
            "#lg-head": {"name": "入口构件", "area": "100"},
            "lines": {
                "spec": "板材",
                "basis": "净重",
                "code": "P1",
                "component": "面板",
                "quantity": "100",
                "source": "图纸 A",
                "factor_id": "F",
            },
            "rates": {
                "spec": "板材",
                "basis": "净重",
                "quoted": "2026-02-03",
                "source": "报价依据 A",
            },
            "required": {"component": "面板"},
            "factors": {
                "factor_id": "F",
                "component": "面板",
                "value": "0.5",
                "source": "声明 A",
            },
        }.items():
            if section.startswith("#"):
                group = panel.locator(section)
            else:
                if section != "lines":
                    panel.locator(f'[data-led="add"][data-id="{section}"]').click()
                group = panel.locator(f'[data-list="{section}"]')
                if section != "required":
                    group.locator('[name="unit"]').select_option("kg")
            for field, value in fields.items():
                group.locator(f'[name="{field}"]').fill(value)
        click("保存清单新版本")
        click("计算造价")
        expect(panel).to_contain_text("未匹配单价")
        click("修订清单")
        panel.locator('[name="price"]').fill("200")
        click("保存清单新版本")
        click("补录依据")
        panel.locator('[name="quantity"]').fill("120")
        panel.locator('[name="price"]').fill("210")
        click("保存清单新版本")
        panel.locator("#lg-base").select_option("3")
        click("计算造价")
        expect(panel).to_contain_text("5200.00")
        expect(panel).to_contain_text("1200.00")
        panel.locator('[data-sample="cost"]').click()
        expect(page.locator("#ev-kind")).to_have_value("cost")
        expect(page.locator("#ev-source option:checked")).to_contain_text("#5")
        page.locator("#ev [data-ev=exit]").click()
        click("重新测算")
        panel.locator("#lg-base").select_option("3")
        click("核算隐含碳")
        expect(panel).to_contain_text("60.0")
        assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth")
        click("关闭测算")
        page.keyboard.press("Escape")
        page.reload()
        page.locator(".tile").filter(has_text="造价分析").click()
        page.locator('[data-measure="cost"]').click()
        click("测算记录")
        panel.locator(".lg-line").filter(has_text="#5 ·").get_by_role("button").click()
        with page.expect_download() as download:
            panel.get_by_text("导出 JSON").click()
        assert (
            json.loads(download.value.path().read_text(encoding="utf8"))["data"]["result"][
                "delta"
            ]
            == "5200.00"
        )
        click("关闭测算")
        page.locator('[data-specialist="cost"]').click()
        form = page.locator("#dc-create")
        for field, value in dict(
            title="清单复核", zone="一区", requested_by="林工", option_a="甲", option_b="乙"
        ).items():
            form.locator(f'[name="{field}"]').fill(value)
        form.locator("#dc-analyses summary").click()
        form.locator('[name="analysis"]').first.select_option("5")
        form.locator('[value="run"]').click()
        expect(page.locator('[data-result="cost"]')).to_contain_text("5200", timeout=30000)
        page.locator('[data-result="cost"] summary').click()
        page.locator('[data-analysis="5"]').click()
        expect(panel).to_contain_text("报价依据 A")
        assert not errors
        browser.close()


def test_supplier_workbench(site: str) -> None:
    """真实录入独立采购包和报价，核实入围、修订及历史回读。"""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(7000)
        page.goto(site)
        page.locator(".tile").filter(has_text="采购评估").click()
        page.locator('[data-measure="procurement"]').click()
        panel = page.locator("#ledger")
        panel.get_by_text("新建采购包").click()
        for k, v in dict(
            name="装配板", quantity="100", budget="500", weeks="8", scope="含包装"
        ).items():
            panel.locator(f'#lg-head [name="{k}"]').fill(v)
        panel.get_by_text("保存采购包").click()
        for k, v in dict(
            vendor="甲厂",
            price="8",
            weeks="6",
            carbon="10",
            carbon_ref="环境声明",
            review_ref="同范围",
            quote_ref="询价单",
            reliability="4",
            supply="2",
        ).items():
            panel.locator(f'#lg-bids [name="{k}"]').fill(v)
        panel.locator('[name="accepted"]').check()
        panel.get_by_text("另存报价版本").click()
        panel.locator('[data-led="score"]').click()
        expect(panel).to_contain_text("超预算")
        panel.get_by_text("修订报价").click()
        panel.locator('[name="price"]').fill("4")
        panel.get_by_text("另存报价版本").click()
        panel.locator('[data-led="score"]').click()
        expect(panel).to_contain_text("首位：甲厂")
        panel.get_by_text("测算记录").click()
        expect(panel.locator('[data-led="report"]')).to_have_count(2)
        panel.locator('[data-led="report"]').last.click()
        expect(panel).to_contain_text("超预算")
        browser.close()


def test_estimate_import_and_link(site: str) -> None:
    """下载真实清单模板，预览、保存，再从采购界面复用该行的数量与依据。"""
    from datetime import date
    from io import BytesIO

    from openpyxl import load_workbook
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(7000)
        page.goto(site)
        page.locator(".tile").filter(has_text="可持续性分析").click()
        page.locator('[data-measure="sustainability"]').click()
        panel = page.locator("#ledger")
        panel.get_by_text("新建清单").click()
        with page.expect_download() as download:
            panel.get_by_text("下载 Excel 模板").click()
        wb = load_workbook(BytesIO(download.value.path().read_bytes()))
        key = dict(spec="格栅", basis="净量", unit="kg")
        for name, values in {
            "方案": dict(name="遮阳板清单"),
            "清单": dict(
                **key, code="S1", component="格栅", quantity=50, source="材料表", factor_id="F1"
            ),
            "单价": dict(**key, price=25, quoted=date(2026, 1, 1), source="询价单"),
            "因子": dict(factor_id="F1", component="格栅", unit="kg", value=2, source="声明"),
            "必需构件": dict(component="格栅"),
        }.items():
            ws = wb[name]
            ws.append([values.get(cell.value) for cell in ws[1]])
        second = dict(
            **key, code="S2", component="格栅", quantity=10, source="材料表", factor_id="F1"
        )
        sheet = wb["清单"]
        sheet.append([second.get(cell.value) for cell in sheet[1]])
        buf = BytesIO()
        wb.save(buf)
        panel.locator("[data-upload]").set_input_files(
            {
                "name": "input.xlsx",
                "mimeType": "application/octet-stream",
                "buffer": buf.getvalue(),
            }
        )
        expect(panel.locator("#lg-note")).to_contain_text("预览")
        expect(panel.locator('[role="alert"]')).to_be_empty()
        expect(panel.locator('[name="quoted"]')).to_have_value("2026-01-01")
        panel.get_by_text("保存清单新版本").click()
        panel.get_by_text("核算隐含碳", exact=True).click()
        expect(panel.locator(".lg-summary")).to_contain_text("120")
        panel.get_by_text("采购评估", exact=True).click()
        panel.get_by_text("新建采购包").click()
        panel.locator("#lg-link").select_option("1")
        panel.locator("#lg-line").select_option("S1")
        expect(panel.locator("#lg-reference")).to_contain_text("1250.00")
        expect(panel.locator("#lg-reference")).to_contain_text("声明")
        expect(panel.locator('[name="quantity"]')).to_have_value("50")
        control = panel.locator('[name="budget"]')
        expect(control).to_have_value("1250.00")
        panel.locator("#lg-line").select_option("S2")
        expect(control).to_have_value("250.00")
        control.fill("400")
        panel.locator("#lg-line").select_option("S1")
        expect(panel.locator("#lg-reference")).to_contain_text("1250.00")
        expect(control).to_have_value("400")
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_site_panel(site: str, width: int) -> None:
    """在现场卡完成填报、费用测算、周报引用、历史回读和两个格式的导出。"""
    from playwright.sync_api import expect, sync_playwright
    from test_field import ACTUAL, PLAN

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 880})
        page.set_default_timeout(4500)
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(site)
        tile = page.locator(".tile").filter(has_text="进度与质量")
        tile.click()
        panel = page.locator("#site")

        def action(k: str) -> None:
            """从当前可见面板点击操作。"""
            panel.locator(f'[data-site="{k}"]').first.click()

        def submit(k: str) -> None:
            """按浏览器原生校验后等待页面跳转。"""
            panel.locator(f'[data-command="{k}"] button.primary').click()

        action("new")
        panel.locator("[name=name]").fill("结构记录")
        for section, values in [("plans", PLAN), ("actuals", ACTUAL)]:
            for k, v in values.items():
                control = panel.locator(f'#sf-{section} [name="{k}"]')
                if isinstance(v, bool):
                    control.set_checked(v)
                else:
                    control.fill(str(v))
        submit("save")
        submit("compare")
        expect(panel.locator("tbody")).to_contain_text("-40")
        action("scenario")
        for k, v in dict(
            crew=8,
            shifts=3,
            rate=240,
            move=5,
            capacity=5,
            fee=600,
            destination="南区",
            source="报价单",
        ).items():
            panel.locator(f'[name="{k}"]').fill(str(v))
        submit("scenario")
        expect(panel).to_contain_text("2760")
        expect(panel).to_contain_text("5760")
        action("record")
        action("reportNow")
        expect(panel).to_contain_text("3000")
        for fmt in ("xlsx", "json"):
            with page.expect_download() as export:
                panel.locator(f'a[href$="format={fmt}"]').click()
            assert export.value.path().stat().st_size > 100
        action("weekly")
        expect(panel).to_contain_text("联合报告 #")
        page.reload()
        tile.click()
        panel.locator('[data-id="report"]').first.click()
        panel.locator("article [data-site=record]").first.click()
        expect(panel).to_contain_text("-40")
        assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth")
        assert not errors
        browser.close()


def test_site_measurement(site: str) -> None:
    """通过浏览器登记模型、点云及规则，定位真实偏差、登记工单并关联复测关闭。"""
    from playwright.sync_api import expect, sync_playwright
    from test_field import DAY, DOC, INFO, ROOT, RULES, cloud, floor_model

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 390, "height": 860})
        page.set_default_timeout(5000)
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(site)
        raw, ids = floor_model()
        upload = page.request.post(
            site + ROOT + "/documents/upload",
            multipart={
                **DOC,
                "file": {
                    "name": "site.ifc",
                    "mimeType": "application/octet-stream",
                    "buffer": raw,
                },
            },
        )
        assert upload.ok, upload.text()
        page.locator(".tile").filter(has_text="进度与质量").click()
        panel = page.locator("#site")

        def click(key: str) -> None:
            """选择当前操作按钮。"""
            panel.locator('[data-site="' + key + '"]').first.click()

        def send(key: str, **values: object) -> None:
            """按表单类型填写数字、枚举和日期。"""
            target = panel.locator('[data-command="' + key + '"]')
            for name, value in values.items():
                control = target.locator('[name="' + name + '"]')
                if isinstance(value, bool):
                    control.set_checked(value)
                elif control.evaluate("el=>el.tagName") == "SELECT":
                    control.select_option(str(value))
                else:
                    control.fill(str(value))
            target.locator("button.primary").click()

        def scan(gap: float) -> None:
            """真实 PLY 经工作台分块上传。"""
            click("scan")
            panel.locator("#sf-ply").set_input_files(
                {
                    "name": f"x{gap}.ply",
                    "mimeType": "application/octet-stream",
                    "buffer": cloud(gap),
                }
            )
            send("capture", **INFO)
            expect(panel.locator("[role=alert]")).to_contain_text("点云已登记")

        panel.locator("[data-site=tab][data-id=measure]").click()
        click("mapping")
        send("slabs", version_id=upload.json()["id"])
        send("map", guid=ids[1], activity_id="浇筑", zone_id="北区", work_package="主体")
        expect(panel.locator("[role=alert]")).to_contain_text("待匹配 2")
        scan(0.0216)
        click("launch")
        send("run", engine="numpy", **RULES)
        expect(panel.locator("#sf-elements")).to_contain_text("21.6", timeout=25000)
        panel.locator("#sf-elements summary").first.click()
        expect(panel.locator("canvas")).to_be_visible()
        click("inspect")
        click("issue")
        send("review", action="confirm", owner="总包", note="已核实")
        expect(panel).to_contain_text("未下发")
        send("repair", owner="总包", action="重新定位", date_done=DAY, reference="整改单")
        expect(panel.locator('[data-command="recheck"]')).to_be_visible()
        panel.locator("[data-site=tab][data-id=measure]").click()
        scan(0.003)
        panel.locator("[data-site=tab][data-id=inspect]").click()
        click("issue")
        click("retest")
        send("run")
        expect(panel.locator("#sf-elements")).to_contain_text("容差内", timeout=25000)
        click("inspect")
        click("issue")
        send("recheck", note="同一构件复核")
        send("close", note="复测已通过")
        expect(panel.locator("h2")).to_contain_text("已关闭")
        with page.expect_download() as d:
            panel.locator("a[download]").click()
        assert json.loads(d.value.path().read_bytes())["components"] == [ids[1]]
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1366, 390])
def test_design_workbench(site: str, width: int) -> None:
    """两个视口完整经过录入、方案筛查、选择和变更详情。"""
    from playwright.sync_api import expect, sync_playwright
    from test_design import BRIEF, RULES, SEED, SITE

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 860})
        page.set_default_timeout(4500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(site)
        page.locator(".tile").filter(has_text="规划风险").click()
        panel = page.locator("#design")

        def press(action: str) -> None:
            """使用稳定动作名，避免与底层弹窗同名按钮混淆。"""
            page.locator(f'[data-design="{action}"]').first.click()

        def fill(model: str, data: dict[str, object]) -> None:
            """按表单原生控件写入合成输入。"""
            form = panel.locator(f'[data-model="{model}"]').last
            for name, value in data.items():
                field = form.locator(f'[name="{name}"]')
                if field.evaluate("el=>el.tagName") == "SELECT":
                    field.select_option(
                        str(value).lower() if isinstance(value, bool) else str(value)
                    )
                else:
                    field.fill(
                        json.dumps(value, ensure_ascii=False)
                        if isinstance(value, dict)
                        else str(value)
                    )

        press("home")
        from test_knowledge import DOCS, META, pdf

        doc = page.request.post(
            site + DOCS + "/upload",
            multipart={
                **META,
                "code": "LOCAL-PLAN",
                "file": {
                    "name": "check.pdf",
                    "mimeType": "application/pdf",
                    "buffer": pdf("建筑高度不超过18米且退界不得小于5米。道路宽度不小于6米。"),
                },
            },
        )
        assert doc.ok, doc.text()
        panel.locator("#ds-doc").fill(str(doc.json()["id"]))
        press("extract")
        hints = panel.locator("#ds-candidates")
        expect(hints.locator("[data-design=candidate]")).to_have_count(2)
        expect(hints).to_contain_text("待核")
        expect(hints).to_contain_text("道路宽度")
        hints.locator("[data-sample=planning]").first.click()
        expect(page.locator("#ev-text textarea")).to_have_value(
            "建筑高度不超过18米且退界不得小于5米"
        )
        page.locator("#ev [data-ev=exit]").click()
        fill("Brief", BRIEF)
        press("brief")
        expect(panel.locator("[role=alert]")).to_contain_text("#1")
        panel.locator("#ds-rule").fill("依据")
        fill("Rule", RULES["rules"][0])
        press("rules")
        expect(panel.locator("[role=alert]")).to_contain_text("#2")
        press("site")
        for key in ["name", "source", "crs"]:
            panel.locator(f"#ds-site [name={key}]").fill(SITE[key])
        for survey in SITE["surveys"]:
            panel.locator("[data-design=add][data-key=Survey]").click()
            fill("Survey", survey)
        press("saveSite")
        expect(panel.locator("[role=alert]")).to_contain_text("#3")
        press("study")
        press("run")
        panel.locator('[data-design=options][data-key="4"]').click()
        for index in range(2):
            if index:
                press("add")
            fill("Option", {**SEED, "name": "方向" + str(index), "floors": 4 + index})
        press("preview")
        expect(panel.locator("#ds-preview")).to_contain_text("2")
        press("batch")
        press("overlay")
        expect(panel.locator("#ds-map svg")).to_have_count(2)
        press("compare")
        panel.locator("#ds-why").fill("保留复核")
        for box in panel.locator("[name=keep]").all():
            box.check()
        assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        press("keep")
        press("draft")
        expect(page.locator("#dc-detail")).to_contain_text("方向")
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_industry_panel(site: str, width: int) -> None:
    """两个视口均经真实设备卡、现场卡、维修复测、参数冲突和导出回看。"""
    from playwright.sync_api import expect, sync_playwright
    from test_industry import ASSET, LOT, layers, samples

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": width, "height": 860})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        # 强制复现目录未就绪时的首次操作；另一个视口继续走真实目录。
        if width == 1440:
            page.route("**/api/v1/agents", lambda route: route.abort())
        page.goto(site)
        panel = page.locator("#industry")

        def click(action: str) -> None:
            """用动作名区分工作台和底层弹窗。"""
            page.locator(f'[data-industry="{action}"]').first.click()

        def fill(values: dict[str, object]) -> None:
            """使用原生表单录入。"""
            for field, value in values.items():
                control = panel.locator(f'[name="{field}"]').first
                control.fill(str(value))

        def ingest(rows: list[dict[str, object]]) -> None:
            """通过文件控件预览和导入。"""
            panel.locator("input[type=file]").set_input_files(
                {
                    "name": "rows.json",
                    "mimeType": "application/json",
                    "buffer": json.dumps(rows).encode(),
                }
            )
            expect(panel.locator("#in-count")).to_contain_text(str(len(rows)))
            click("import")
            expect(panel.locator("[role=alert]")).to_contain_text("已导入")

        page.locator(".tile").filter(has_text="设施运维").click()
        click("operations")
        fill(ASSET)
        click("asset")
        expect(panel.locator("[role=alert]")).to_contain_text("已登记")
        click("readings")
        ingest(samples())
        click("diagnose")
        click("compute")
        expect(panel.locator("#in-result")).to_contain_text("异常")
        click("ticket")
        fill({"time": "2026-04-05T06:00:00+08:00", "note": "复查"})
        click("repair")
        expect(panel.locator("#in-result")).to_contain_text("待复测")
        click("readings")
        ingest(samples(6, False))
        click("tickets")
        click("view")
        expect(panel.locator("#in-result")).to_contain_text("待复测")
        click("recheck")
        expect(panel.locator("#in-result")).to_contain_text("复测通过")
        click("finish")
        expect(panel.locator("#in-result")).to_contain_text("已关闭")
        click("exit")
        page.keyboard.press("Escape")
        page.locator(".tile").filter(has_text="进度与质量").click()
        click("fabrication")
        fill(LOT)
        click("batch")
        expect(panel.locator("[role=alert]")).to_contain_text("已登记")
        click("logs")
        ingest(layers())
        click("inspect")
        click("calculate")
        expect(panel.locator("#in-result")).to_contain_text("100")
        fill(dict(value=130, reason="复核上限"))
        click("proposal")
        expect(panel.locator("#in-result")).to_contain_text("已拦截")
        click("issue")
        expect(panel.locator("#in-result")).to_contain_text("待整改")
        assert panel.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        with page.expect_download():
            panel.locator("a[download]").first.click()
        click("exit")
        page.reload()
        page.locator(".tile").filter(has_text="进度与质量").click()
        click("fabrication")
        expect(panel.locator('[data-industry="view"]').first).to_be_visible()
        # 慢响应时旧的批次按钮必须立即退出交互，下一次点击应落在整改记录上。
        from playwright.sync_api import Route

        def delay_catalog(route: Route) -> None:
            """只延迟一次目录读取，保留项目真实响应。"""
            time.sleep(0.35)
            route.continue_()

        page.route("**/api/v1/industry/options", delay_catalog, times=1)
        click("issues")
        click("view")
        expect(panel.locator("#in-result")).to_contain_text("待整改")
        # 复核对话框能拒绝历史依据并允许同一人按新版本直接重核。
        from datetime import datetime, timezone

        fill({"note": "校核", "repaired_at": "2026-04-07T00:00:00Z"})
        click("correct")
        expect(panel.locator("#in-result")).to_contain_text("待复核")

        def new_run(day: int, version: str) -> int:
            """生成同对象不同版本的复核日志。"""

            def send_form(path: str, **params: object) -> int:
                """登记隔离服务的来源记录。"""
                resp = page.request.post(site + "/api/v1/fabrication/" + path, data=params)
                assert resp.ok, resp.text()
                return int(resp.json()["id"])

            bid = send_form("batches", **{**LOT, "revision": version})
            log = send_form(
                "logs/import",
                batch_id=bid,
                rows=[
                    dict(
                        row,
                        pump=10,
                        height=10,
                        interval=20,
                        ambient=10,
                        time=datetime(2026, 4, day, i, tzinfo=timezone.utc).isoformat(),
                    )
                    for i, row in enumerate(layers())
                ],
            )
            rid = send_form("runs", log_id=log)
            click("issues")
            click("view")
            panel.locator("[name=run_id]").select_option(str(rid))
            fill({"note": "复核新证据"})
            return rid

        new_run(6, "1")
        click("verify")
        expect(panel.locator("[role=alert]")).to_contain_text("新日志")
        new_run(8, "1")
        click("verify")
        expect(panel.locator("#in-result")).to_contain_text("复核通过")
        newest = new_run(9, "2")
        click("archiveIssue")
        expect(panel.locator("[role=alert]")).to_contain_text("补录复核")
        click("verify")
        expect(panel.locator("#in-result tbody tr").last).to_contain_text(str(newest))
        expect(panel.locator("#in-result")).to_contain_text("复核通过")
        click("archiveIssue")
        expect(
            panel.locator("#in-result"), panel.locator("[role=alert]").inner_text()
        ).to_contain_text("已关闭")
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_evaluation_panel(site: str, width: int) -> None:
    """本机评测、版本比对、证据回查、复盘路线图和导出双尺寸验收。"""
    from playwright.sync_api import expect, sync_playwright
    from test_industry import ASSET, samples

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport=dict(width=width, height=860))
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(site)

        def send_ui(path: str, **values: object) -> None:
            """建立本轮浏览器独享的历史输入。"""
            response = page.request.post(site + "/api/v1" + path, data=values)
            assert response.ok, response.text()

        send_ui("/operations/assets/import", rows=[ASSET])
        send_ui("/operations/readings/import", rows=samples())
        send_ui("/operations/diagnoses", asset=ASSET["code"])
        page.locator("#ev-open").click()
        desk = page.locator("#ev")

        def press(action: str) -> None:
            """只在评测对话框操作，避免与业务台混淆。"""
            desk.locator(f'[data-ev="{action}"]').first.click()

        expect(desk).to_contain_text("设备运行诊断")
        desk.locator("[data-ev=add][data-id=equipment]").click()
        desk.locator("#ev-status").select_option(label="异常")
        press("save")
        press("launch")
        expect(desk).to_contain_text("100.0%")
        with page.expect_download():
            press("download")
        press("again")
        expect(desk).to_contain_text("回放 #2")
        desk.locator("#ev-prev").select_option("1")
        press("diff")
        expect(desk).to_contain_text("结果变化 0 项")
        expect(desk).to_contain_text("对照 · 回放 #1")
        expect(desk.locator("#ev-prev")).to_have_value("1")
        page.reload()
        expect(desk.locator("#ev-prev")).to_have_value("1")
        with page.expect_download() as file:
            press("download")
        assert json.loads(file.value.path().read_text(encoding="utf8"))["diff"]["previous"] == 1
        press("pilot")
        desk.locator("[name=review]").fill("6")
        desk.locator("[name=risk_ok]").check()
        press("measure")
        expect(desk).to_contain_text("缺少基线")
        press("revise")
        desk.locator("[name=manual]").fill("12")
        desk.locator("[name=minimum]").fill("1")
        press("measure")
        expect(desk).to_contain_text("继续使用")
        press("trace")
        expect(desk).to_contain_text("冻结样本")
        press("result")
        press("inspect")
        expect(desk).to_contain_text(ASSET["code"])
        press("cases")
        press("edit")
        desk.locator("#ev-status").select_option(label="正常")
        press("save")
        expect(desk.locator("[name=sample]")).to_have_count(2)
        assert desk.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        press("coverage")
        form = desk.locator("#ev-fit")
        form.locator("[name=name]").fill("复测台账")
        form.locator("[name=inputs]").fill("读数")
        form.locator("[name=purpose]").fill("诊断")
        form.locator("[name=measure]").fill("复核用时")
        form.locator("[name=manual]").fill("18")
        desk.locator("[data-proof=screen]").click()
        expect(desk).to_contain_text("优先分")
        expect(desk).to_contain_text("复测台账")
        press("local")
        desk.locator("[data-proof=open-issues]").click()
        expect(desk.locator("#ev-evidence-output")).to_contain_text("台账")
        press("scenarios")
        expect(desk).to_contain_text("推演历史")
        page.reload()
        page.locator("#ev-open").click()
        press("plan")
        expect(desk).to_contain_text("继续使用")
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_evidence_routes(site: str, width: int) -> None:
    """本地真实台账完成测算、冻结、变更证据导出、个人修订及本机查询。"""
    from playwright.sync_api import expect, sync_playwright
    from test_design import RULES
    from test_ledger import CHANGE, book

    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport=dict(width=width, height=870))
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(9000)
        page.goto(site)

        def submit(path: str, **payload: object) -> dict[str, object] | int:
            """从真实项目接口准备可回看的申请及资料。"""
            response = page.request.post(site + "/api/v1" + path, data=payload)
            assert response.ok, response.text()
            return response.json()

        submit("/feasibility/constraint-sets", **RULES)
        change = submit("/changes", **CHANGE)
        base = submit("/estimates", **book())
        selected = submit("/estimates", **book(120, 210), change_id=change["id"])
        cost = submit(f"/estimates/{selected['id']}/cost", baseline_id=base["id"])
        page.request.patch(
            site + "/api/v1/changes/1",
            data=dict(analysis_ids=[cost["id"]], specialists=["cost"]),
        )
        job = submit("/changes/1/runs")
        page.locator("#ev-open").click()
        pane = page.locator("#ev")

        def press(kind: str) -> None:
            """按已接入的业务动作选择入口。"""
            pane.locator(f'[data-ev="{kind}"]').first.click()

        def proof(kind: str) -> None:
            """检查表单动作和提示关联。"""
            pane.locator(f'[data-proof="{kind}"]').first.click()

        press("cases")
        expect(pane.get_by_role("button", name="新增样本")).to_be_visible()
        press("add")
        pane.locator("#ev-kind").select_option("cost")
        proof_area = pane.locator("#ev-preview")
        press("source-proof")
        expect(proof_area).to_contain_text("5200")
        pane.locator("#ev-status").select_option(index=3)
        press("save")
        expect(pane.locator("[name=sample]")).to_have_count(1)
        press("launch")
        expect(pane).to_contain_text("100.0%")
        press("exit")
        page.reload()
        page.locator('[data-change="1"]').first.click()
        page.locator('#dc-detail [data-ev="scenarios"]').click()
        expect(pane.locator("#ev-chain select")).to_have_value(job["id"])
        pane.locator("#ev-chain [name=name]").fill("外墙材料")
        pane.locator("#ev-chain [name=note]").fill("核算工程量及缺项")
        pane.locator("[name=sampleId]").check()
        proof("register")
        expect(pane).to_contain_text("已登记场景")
        proof("replay")
        expect(pane).to_contain_text("需核查")
        expect(pane).to_contain_text("不登记业务决定")
        pane.locator("[data-proof=replay]").last.click()
        expect(pane.locator("#ev-contrast option")).to_have_count(2)
        pane.locator("#ev-contrast").select_option("1")
        proof("compare")
        expect(pane.locator("#ev-contrast")).to_have_value("1")
        with page.expect_download() as dl:
            proof("save")
        assert json.loads(dl.value.path().read_text(encoding="utf8"))["previous"] == 1
        press("coverage")
        form = pane.locator("#ev-fit")
        form.locator("[name=name]").fill("核对外墙材料")
        form.locator("[name=inputs]").fill("设计依据")
        form.locator("[name=purpose]").fill("核算替代方案")
        form.locator("[name=measure]").fill("单次用时")
        form.locator("[name=manual]").fill("30")
        proof("screen")
        expect(pane).to_contain_text("优先分")
        expect(pane).to_contain_text("核对外墙材料")
        with page.expect_download():
            pane.locator('a[href$="roadmap/export"]').click()
        press("local")
        proof("open-issues")
        expect(pane.locator("#ev-evidence-output")).to_contain_text("台账")
        pane.locator("form").nth(1).locator("select").select_option(index=1)
        proof("planning-constraints")
        expect(pane.locator("#ev-evidence-output")).to_contain_text(RULES["name"])
        pane.locator("form").last.locator("select").select_option(index=1)
        pane.locator("[name=code]").fill("P1")
        proof("facade-cost-movement")
        expect(pane.locator("#ev-evidence-output")).to_contain_text("5200")
        assert pane.evaluate("el=>el.scrollWidth <= el.clientWidth+1")
        assert not errors
        browser.close()
