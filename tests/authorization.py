"""用真实项目会话验证出站许可。"""

from fastapi.testclient import TestClient

from app.core import Settings
from app.governance.access import Member, add
from app.repository import Repository


def login(client: TestClient, name: str) -> None:
    """以独立账号建立测试会话。"""
    res = client.post(
        "/api/v1/governance/login", json={"name": name, "password": "fake-fixture-password"}
    )
    assert res.status_code == 200, res.text


def accounts(settings: Settings, client: TestClient) -> None:
    """通过本机管理入口建首位成员。"""
    repo = Repository(settings)
    repo.initialize()
    with repo.transaction(write=True) as db:
        add(
            db,
            Member(name="manager", role="admin", password="fake-fixture-password"),
            first=True,
        )
    login(client, "manager")
    client.post(
        "/api/v1/governance/members",
        json={"name": "checker", "role": "lead", "password": "fake-fixture-password"},
    ).raise_for_status()


def classify(client: TestClient, vid: int, level: str = "internal") -> None:
    """分级并核对登记结果。"""
    result = client.patch(
        f"/api/v1/document-versions/{vid}/classification",
        json={"level": level, "reason": "测试核定"},
    )
    assert result.status_code == 200, result.text


def enable(client: TestClient) -> None:
    """按当前服务配置一次性开启账号的模型调用。"""
    url = "/api/v1/models/authorization"
    config = client.get(url).json()["configuration"]
    result = client.post(url, json={"enabled": True, "configuration": config})
    assert result.status_code == 200 and result.json()["enabled"], result.text
