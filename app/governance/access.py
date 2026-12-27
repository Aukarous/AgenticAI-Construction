"""项目内独立账号、短期会话及审计记录。"""

import hashlib
import json
import secrets
import sqlite3
import time
from contextvars import ContextVar
from getpass import getpass
from typing import Literal

from pydantic import Field

from app.core import Settings
from app.knowledge.schemas import Contract, LibraryError
from app.repository import Repository

Role = Literal["operator", "lead", "commercial", "security", "admin"]
Level = Literal["public", "internal", "confidential", "restricted"]
LEVELS = ("public", "internal", "confidential", "restricted")
CLEARANCE = {"operator": 1, "lead": 1, "commercial": 2, "security": 3, "admin": 3}
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS approval_retry(task TEXT PRIMARY KEY,operation TEXT,arguments TEXT)",
    """CREATE TABLE IF NOT EXISTS project_members(
    name TEXT PRIMARY KEY, role TEXT NOT NULL, password TEXT NOT NULL, active INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS project_sessions(
    digest TEXT PRIMARY KEY, name TEXT REFERENCES project_members(name), expires INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS source_policies(
    version_id INTEGER PRIMARY KEY REFERENCES document_versions(id), level TEXT NOT NULL,
    actor TEXT NOT NULL, revision INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS approval_requests(
    id TEXT PRIMARY KEY, applicant TEXT, purpose TEXT, level TEXT, target TEXT, sources TEXT,
    digest TEXT, status TEXT, reviewer TEXT, reason TEXT, expires INTEGER, used_at INTEGER,
    created INTEGER, preview TEXT, context TEXT)""",
    """CREATE TABLE IF NOT EXISTS governance_events(
    id INTEGER PRIMARY KEY, created INTEGER, actor TEXT, action TEXT, task TEXT, detail TEXT)""",
    """CREATE INDEX IF NOT EXISTS permit_lookup ON approval_requests(applicant,digest,status)""",
)
actor: ContextVar[str] = ContextVar("actor", default="")
scope: ContextVar[tuple[str, str]] = ContextVar("scope", default=("internal", ""))


class Credentials(Contract):
    """登录和开户共用字段，角色只从数据库取得。"""

    name: str = Field(min_length=1, max_length=50, pattern=r"^[\w.-]+$")
    password: str = Field(min_length=12, max_length=128, repr=False)


class Member(Credentials):
    """管理员为本项目设置的独立成员。"""

    role: Role


def audit(
    db: sqlite3.Connection, action: str, task: str, detail: object, who: str | None = None
) -> None:
    """只保存定位与决定信息，不写入请求原文、密钥或图像。"""
    db.execute(
        "INSERT INTO governance_events(created,actor,action,task,detail) VALUES(?,?,?,?,?)",
        (
            int(time.time()),
            who or actor.get() or "本机",
            action,
            task,
            json.dumps(detail, ensure_ascii=False),
        ),
    )


def role(db: sqlite3.Connection, name: str | None = None) -> str:
    """每次授权重新核对当前账号，未初始化时仅提供本地演示。"""
    user = actor.get() if name is None else name
    row = db.execute(
        "SELECT role FROM project_members WHERE active=1 AND name=?", (user,)
    ).fetchone()
    if row:
        return row[0]
    if not user and not db.execute("SELECT 1 FROM project_members").fetchone():
        return "demo"
    raise LibraryError("请先登录项目账号", 401)


def require(db: sqlite3.Connection, *roles: str) -> str:
    """检查本次操作的项目角色。"""
    current = role(db)
    if current not in roles:
        raise LibraryError("当前账号无此操作权限", 403)
    return current


def password_hash(password: str, salt: str) -> str:
    """独立随机盐与固定工作量，数据库只保存校验值。"""
    return hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()


def add(db: sqlite3.Connection, member: Member, *, first: bool = False) -> None:
    """首位管理员仅能在本机终端初始化。"""
    if first:
        if db.execute("SELECT 1 FROM project_members").fetchone() or member.role != "admin":
            raise LibraryError("管理员已初始化", 409)
    else:
        require(db, "admin")
    salt = secrets.token_hex(16)
    try:
        db.execute(
            "INSERT INTO project_members VALUES(?,?,?,1)",
            (member.name, member.role, salt + ":" + password_hash(member.password, salt)),
        )
    except sqlite3.IntegrityError as exc:
        raise LibraryError("账号已存在", 409) from exc
    audit(db, "开户", member.name, member.role, member.name if first else actor.get())


def digest(value: str) -> str:
    """固定长度摘要用于请求绑定与会话查找。"""
    return hashlib.sha256(value.encode()).hexdigest()


def identity(repo: Repository, token: str) -> str:
    """从有效会话取得身份，服务重启后仍使用相同项目库。"""
    with repo.transaction() as db:
        row = db.execute(
            """SELECT s.name FROM project_sessions s JOIN project_members m
        ON m.name=s.name WHERE digest=? AND expires>? AND m.active=1""",
            (digest(token), int(time.time())),
        ).fetchone()
        return row[0] if row else ""


def initialize_admin() -> None:
    """本机交互式开户，避免将口令放入命令行或仓库。"""
    repo = Repository(Settings.from_env())
    repo.initialize()
    member = Member(
        name=input("项目管理员账号 "), password=getpass("密码（至少十二位） "), role="admin"
    )
    with repo.transaction(write=True) as db:
        for ddl in SCHEMA:
            db.execute(ddl)
        add(db, member, first=True)
    print("项目管理员已创建，请在工作台登录。")


if __name__ == "__main__":
    initialize_admin()
