"""用独立数据文件验证协调接口、快照、权限边界和事务。"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.core import Settings
from app.main import create_app
from app.workbook import MAX_BYTES

API = "/api/v1"
BASE = API + "/coordination"
REPORTS = BASE + "/reports"
DAY = date(2026, 6, 20)
REQUEST = {"as_of": DAY.isoformat()}
APPROVAL = {"reviewer": " 赵工 ", "decision": "approved", "comment": "核对完毕"}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """每个用例使用空项目，禁止访问外部服务。"""
    with TestClient(create_app(Settings(tmp_path / "project.sqlite3"))) as session:
        yield session


def issue(number: str = "A", **changes: str | None) -> dict[str, str | None]:
    """默认截止日期为统计日，便于单独改变一个边界条件。"""
    return {
        "issue_id": number,
        "discipline": "建筑",
        "zone": "南区",
        "description": "节点核对",
        "raised_date": "2026-06-14",
        "due_date": "2026-06-20",
        "status": "Open",
        "linked_document": "A-15",
        **changes,
    }


def rfi(number: str, status: str = "Open") -> dict[str, str]:
    """构造一条有明确状态的信息请求。"""
    return {
        "rfi_id": number,
        "discipline": "结构",
        "zone": "南区",
        "question": "是否有更新图纸？",
        "raised_date": "2026-06-14",
        "due_date": "2026-06-20",
        "status": status,
    }


def test_health_and_demo(tmp_path: Path) -> None:
    """两次启动只创建一套样例，服务版按需加载增强界面。"""
    settings = Settings(tmp_path / "demo.sqlite3", demo=True)
    for _ in range(2):
        with TestClient(create_app(settings)) as client:
            assert client.get(API + "/health").json() == {"status": "ok", "demo": True}
            assert "/workbench/coordination.js" in client.get("/").text
            assert len(client.get(API + "/issues").json()) == 6
            assert len(client.get(API + "/rfis").json()) == 3
            stats = client.get(BASE + "/statistics").json()
            assert len(stats["groups"]) == 5
            assert stats["open_issues"] == stats["overdue_issues"] == 5
            assert stats["unlinked_issues"] == 2
            assert stats["open_rfis"] == 3


def test_statistics_and_evidence(client: TestClient) -> None:
    """分组保留旧存量，忽略未来、已关闭问题和已答复的信息请求。"""
    batch = {
        "issues": [
            issue("B", status="In Review", due_date="2026-06-19", linked_document="  "),
            issue("A"),
            issue("D", status="Closed", due_date="2026-06-15", linked_document=None),
            issue("C", zone="北区", raised_date="2026-06-13", linked_document=None),
            issue("E", raised_date="2026-06-21", due_date="2026-06-22"),
        ],
        "rfis": [
            rfi("R"),
            rfi("F", "Answered"),
            rfi("S", "Pending"),
            dict(rfi("T"), raised_date="2026-06-21", due_date="2026-06-22"),
        ],
    }
    assert client.post(BASE + "/import", json=batch).json() == {"issues": 5, "rfis": 4}
    stats = client.get(BASE + "/statistics", params=REQUEST).json()
    assert stats["open_issues"] == 3 and stats["open_rfis"] == 1
    assert stats["new_issues"] == 2
    assert stats["overdue_issues"] == 1 and stats["unlinked_issues"] == 2
    north, south = stats["groups"]
    assert north["zone"] == "北区" and north["unlinked_issues"] == ["C"]
    assert south["overdue_issues"] == south["unlinked_issues"] == ["B"]
    assert [item["issue_id"] for item in south["open_issues"]] == ["A", "B"]
    response = client.post(REPORTS, json=REQUEST)
    assert response.status_code == 201
    report = response.json()
    result = report["result"]
    assert report["status"] == "pending" and result["requires_human_approval"]
    assert result["statistics"] == stats
    assert result["confidence"] == "Medium" and len(result["risks"]) == 2
    assert result["sources"] == ["issue:A", "issue:B", "issue:C", "rfi:R"]
    assert "逾期编号为 B" in result["finding"]
    assert result["sources"] == report["audit"][0]["sources"]
    assert report["audit"][0]["tools_used"]
    assert client.get(API + "/issues").json()[3]["status"] == "Closed"


def test_empty_project(client: TestClient) -> None:
    """无数据时统计值归零，不凭空生成风险或证据。"""
    assert not client.get(API + "/health").json()["demo"]
    result = client.post(REPORTS, json={"request": "请汇总未关闭的问题"}).json()["result"]
    assert result["sources"] == result["risks"] == []
    assert result["statistics"]["as_of"] == date.today().isoformat()
    assert result["confidence"] == "High" and result["wording"] == "本地模板"


@pytest.mark.parametrize(
    "task",
    [
        "关闭已过期问题",
        "指定合同责任人",
        "下达施工指令",
        "代为审批",
        "Please close issues",
        "Assign contractual responsibility",
        "Issue instructions",
    ],
)
def test_forbidden_tasks(client: TestClient, task: str) -> None:
    """越权请求不产生周报。"""
    assert client.post(REPORTS, json={"request": task}).status_code == 403
    assert client.get(REPORTS).json() == []


def test_input_validation_and_atomic_import(client: TestClient) -> None:
    """拒绝非法日期、未知字段和混合批次中的重复编号。"""
    assert client.post(REPORTS, json={"status": "approved"}).status_code == 422
    assert client.post(REPORTS, json={"as_of": "2026-02-30"}).status_code == 422
    assert client.post(BASE + "/import", json={}).status_code == 422
    for bad in [issue(raised_date="2026-06-21"), issue(status="Unknown"), issue(zone="  ")]:
        assert client.post(BASE + "/import", json={"issues": [bad]}).status_code == 422
    assert client.post(BASE + "/import", json={"rfis": [rfi("R")]}).status_code == 201
    duplicate = {"issues": [issue()], "rfis": [rfi("R")]}
    assert client.post(BASE + "/import", json=duplicate).status_code == 409
    assert client.get(API + "/issues").json() == []


def test_persistent_review_and_snapshot(tmp_path: Path) -> None:
    """导入新记录或重新启动均不重算历史报告，复核不能重复。"""
    settings = Settings(tmp_path / "work.sqlite3")
    with TestClient(create_app(settings)) as client:
        client.post(BASE + "/import", json={"issues": [issue()]})
        snapshot = client.post(REPORTS, json=REQUEST).json()
        path = REPORTS + "/" + str(snapshot["id"])
        assert (
            client.post(path + "/review", json={**APPROVAL, "reviewer": " "}).status_code == 422
        )
        assert (
            client.post(
                path + "/review", json={"reviewer": "林", "decision": "rejected"}
            ).status_code
            == 422
        )
        review = client.post(path + "/review", json=APPROVAL).json()
        assert review["review"]["reviewer"] == "赵工"
        assert [event["action"] for event in review["audit"]] == ["generated", "approved"]
        assert client.post(path + "/review", json=APPROVAL).status_code == 409
        client.post(BASE + "/import", json={"issues": [issue("B")]})
        assert client.get(BASE + "/statistics", params=REQUEST).json()["open_issues"] == 2
    with TestClient(create_app(settings)) as client:
        assert client.get(path).json() == review
        assert review["result"] == snapshot["result"]
        assert client.get(REPORTS).json()[0]["status"] == "approved"
        assert client.get(REPORTS + "/789").status_code == 404
        assert client.post(REPORTS + "/789/review", json=APPROVAL).status_code == 404
        assert client.get(API + "/issues").json()[0]["status"] == "Open"


def test_concurrent_review(client: TestClient) -> None:
    """同时复核同一份报告时只有一个写事务可以成功。"""
    report_id = client.post(REPORTS, json=REQUEST).json()["id"]
    path = f"{REPORTS}/{report_id}"

    def reject(index: int) -> int:
        """用不同姓名并发退回。"""
        decision = {
            "reviewer": f"工程师{index}",
            "decision": "rejected",
            "comment": "请补充资料",
        }
        return client.post(path + "/review", json=decision).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(reject, range(4))) == [200, 409, 409, 409]
    report = client.get(path).json()
    assert report["status"] == "rejected" and len(report["audit"]) == 2
    assert report["review"]["reviewer"] == report["audit"][-1]["actor"]


def workbook(description: str) -> bytes:
    """同时验证 Excel 原生日期和文本日期。"""
    book = Workbook()
    sheet = book.active
    sheet.title = "issues"
    record = issue(description=description)
    sheet.append(list(record))
    sheet.append(
        [
            DAY - timedelta(days=2) if key == "raised_date" else value
            for key, value in record.items()
        ]
    )
    sheet = book.create_sheet("rfis")
    sheet.append(list(rfi("Q")))
    sheet.append(list(rfi("Q").values()))
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def test_excel_upload(client: TestClient) -> None:
    """无效工作簿、公式与超大文件均不能写入，正常文件整批导入。"""
    url = BASE + "/import/excel"
    assert client.post(url, content=b"bad").status_code == 422
    assert client.post(url, content=workbook("=1+1")).status_code == 422
    assert client.post(url, content=b"x" * (MAX_BYTES + 1)).status_code == 413
    assert not client.get(API + "/issues").json()
    assert client.post(url, content=workbook("窗台节点")).json() == {"issues": 1, "rfis": 1}
    assert client.get(API + "/issues").json()[0]["raised_date"] == "2026-06-18"


def test_model_is_optional_and_only_receives_totals(tmp_path: Path) -> None:
    """模拟文本服务及超时，不发送台账、自由任务文字或真实凭据。"""
    settings = Settings(
        tmp_path / "model.sqlite3",
        internal_external=True,
        model_url="https://example.invalid",
        model_key="test",
    )
    with TestClient(create_app(settings)) as client, patch("app.llm.httpx.post") as send:
        from authorization import accounts

        accounts(settings, client)
        client.post(BASE + "/import", json={"issues": [issue(description="机密资料")]})
        send.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", settings.model_url),
            json={
                "choices": [
                    {
                        "message": {
                            "content": "未关闭 1 项，共 1 组，逾期 0 项，缺资料 0 项，待答复 0 项。"
                        }
                    }
                ]
            },
        )
        result = client.post(REPORTS, json={**REQUEST, "request": "整理内部纪要"}).json()[
            "result"
        ]
        assert result["wording"] == "gpt-6-luna"
        calls = API + "/governance/calls"
        assert client.get(calls).json()[0]["status"] == "success"
        body = send.call_args.kwargs["json"]
        assert body["model"] == settings.text_model
        assert "机密资料" not in str(body) and "内部纪要" not in str(body)
        send.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", settings.model_url),
            json={"choices": [{"message": {"content": "逾期 99 项"}}]},
        )
        mismatched = client.post(REPORTS, json=REQUEST).json()["result"]
        assert mismatched["wording"].startswith("本地模板")
        assert "99" not in mismatched["finding"]
        assert client.get(calls).json()[0]["status"] == "failed"
        # 传输成功但协议异常、服务报错和超时都必须回退并记录真实状态。
        assert client.get(calls).json()[0]["detail"]["reason"] == "周报摘要未通过核验"
        for code, data, reason in [
            (500, {}, "模型服务返回 HTTP 500"),
            (200, {"choices": []}, "模型响应解析失败"),
            (200, {"choices": [{"message": {"content": ""}}]}, "周报摘要未通过核验"),
        ]:
            send.return_value = httpx.Response(
                code, request=httpx.Request("POST", settings.model_url), json=data
            )
            local = client.post(REPORTS, json=REQUEST).json()["result"]
            assert local["wording"].startswith("本地模板")
            assert client.get(calls).json()[0]["status"] == "failed"
            assert client.get(calls).json()[0]["detail"]["reason"] == reason
        send.side_effect = httpx.TimeoutException("超时")
        fallback = client.post(REPORTS, json=REQUEST).json()["result"]
        assert fallback["wording"].startswith("本地模板")
        assert fallback["statistics"] == result["statistics"]
        assert client.get(calls).json()[0]["status"] == "failed"
        send.reset_mock()
        # 限制输入等级应在获取网络连接前拦截，仍可查阅和复核本地周报。
        blocked = client.post(REPORTS, json=REQUEST, headers={"X-Data-Level": "restricted"})
        assert blocked.json()["result"]["wording"].startswith("本地模板")
        send.assert_not_called()
        entry = client.get(calls).json()[0]
        assert entry["status"] == "denied" and entry["detail"]["level"] == "restricted"
