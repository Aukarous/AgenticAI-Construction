"""冻结工程审查的输入、原始证据及复查依据。"""

import json
import sqlite3
from typing import Any

from app.checks.engine import Launch, Rule, evaluate, grounded
from app.governance.access import actor, audit, digest
from app.knowledge.citations import intact
from app.knowledge.repository import get_version, now
from app.knowledge.schemas import Chunk, LibraryError
from app.repository import Repository
from app.tools.properties import canonical

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS check_rules(
id INTEGER PRIMARY KEY,name TEXT,revision INTEGER,body TEXT,author TEXT,approver TEXT,UNIQUE(name,revision))""",
    """CREATE TABLE IF NOT EXISTS check_runs(
id INTEGER PRIMARY KEY,created TEXT,applicant TEXT,request TEXT,snapshot TEXT,status TEXT,
coverage TEXT DEFAULT '[]',error TEXT,parent INTEGER REFERENCES check_runs(id))""",
    """CREATE TABLE IF NOT EXISTS check_facts(
id INTEGER PRIMARY KEY,run_id INTEGER REFERENCES check_runs(id),body TEXT)""",
    """CREATE TABLE IF NOT EXISTS check_findings(
id INTEGER PRIMARY KEY,run_id INTEGER REFERENCES check_runs(id),body TEXT,status TEXT,updated TEXT)""",
    """CREATE TABLE IF NOT EXISTS check_history(
id INTEGER PRIMARY KEY,finding_id INTEGER REFERENCES check_findings(id),actor TEXT,action TEXT,
note TEXT,created TEXT,child INTEGER REFERENCES check_runs(id),change_id INTEGER REFERENCES change_requests(id))""",
    """CREATE TABLE IF NOT EXISTS check_events(
id INTEGER PRIMARY KEY,run_id INTEGER REFERENCES check_runs(id),created TEXT,message TEXT)""",
    "CREATE INDEX IF NOT EXISTS checks_by_run ON check_findings(run_id)",
    "CREATE INDEX IF NOT EXISTS checks_history ON check_history(finding_id)",
)
DEFAULTS = [
    ("门", "fire_rating", "耐火等级", "消防", "high"),
    ("墙", "fire_rating", "耐火等级", "消防", "high"),
    ("机电设备", "asset_class", "资产分类", "机电", "medium"),
    ("机电设备", "clearance", "检修净距", "机电", "medium"),
    ("空间", "space_class", "空间分类", "建筑", "low"),
    ("空间", "access_confirmed", "无障碍净距确认", "建筑", "medium"),
]


def setup(db: sqlite3.Connection) -> None:
    """安装项目自有的完整性模板，数值限值必须由项目另行核定。"""
    for sql in SCHEMA:
        db.execute(sql)
    # 历史版本只登记了发布人，保留空值，避免补签历史规则。
    if "approver" not in {row[1] for row in db.execute("PRAGMA table_info(check_rules)")}:
        db.execute("ALTER TABLE check_rules ADD COLUMN approver TEXT")
    for category, key, label, owner, risk in DEFAULTS:
        conditional = key == "access_confirmed"
        rule = Rule(
            name=category + " · " + label,
            category=category,
            parameter=key,
            op="confirmed" if conditional else "required",
            condition="accessible" if conditional else "",
            reference="资料交付完整性模板（供项目选用）",
            owner=owner,
            severity=risk,
        )
        db.execute(
            "INSERT OR IGNORE INTO check_rules(name,revision,body,author) VALUES(?,1,?,'内置')",
            (rule.name, rule.model_dump_json()),
        )


def snapshot(db: sqlite3.Connection, repo: Repository, ids: list[int]) -> list[dict[str, Any]]:
    """每个版本同时绑定原件和修订后文本，拒绝历史版本和缺失原件。"""
    result = []
    for vid in sorted(set(ids)):
        v = get_version(db, vid)
        if not v.current or not v.ready or not intact(repo.settings.database, v.sha256):
            raise LibraryError(f"资料版本 {vid} 已失效、未通过核验或原件损坏", 409)
        rows = db.execute(
            "SELECT id,payload FROM usable_chunks WHERE version_id=? ORDER BY id", (vid,)
        ).fetchall()
        if not rows:
            raise LibraryError("资料没有适用片段", 409)
        result.append(
            {
                "version_id": vid,
                "code": v.code,
                "revision": v.revision,
                "sha256": v.sha256,
                "updated": v.updated_at.isoformat(),
                "body_hash": digest(json.dumps([tuple(r) for r in rows])),
            }
        )
    return result


def current(db: sqlite3.Connection, repo: Repository, row: sqlite3.Row) -> bool:
    """历史证据可回看，换版后禁止继续作为在用结论。"""
    try:
        return snapshot(db, repo, json.loads(row["request"])["versions"]) == json.loads(
            row["snapshot"]
        )
    except LibraryError:
        return False


def collect(
    db: sqlite3.Connection, request: Launch
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """PDF 值只接受带原文的人工核对，自动提取的候选不能直接下结论。"""
    objects = []
    facts = []
    manual = {f.chunk_id: [] for f in request.facts}
    for fact in request.facts:
        manual[fact.chunk_id].append(fact)
    for vid in request.versions:
        for row in db.execute("SELECT * FROM usable_chunks WHERE version_id=?", (vid,)):
            part = Chunk(id=row["id"], version_id=vid, **json.loads(row["payload"]))
            base = {
                k: row[k]
                for k in (
                    "version_id",
                    "code",
                    "revision",
                    "date",
                    "discipline",
                    "stage",
                    "sha256",
                    "document_id",
                )
            }
            base.update(
                chunk_id=part.id, page=part.page, storey=part.storey, extraction=part.extraction
            )
            if part.ifc_id and (not request.objects or part.ifc_id in request.objects):
                # 属性提取结果只用于审查，避免手改正文把来源路径与事实错配。
                props = part.properties
                flags = {k: v.get("value") for k, v in props.items()}
                if part.space_type:
                    flags.setdefault("space_class", part.space_type)
                obj = dict(
                    base,
                    object_id=part.ifc_id,
                    category="空间" if part.extraction == "空间清单" else part.topic,
                    flags=flags,
                    name=part.name,
                )
                objects.append(obj)
                for key, value in flags.items():
                    facts.append(
                        dict(
                            obj,
                            parameter=key,
                            value="" if value is None else str(value),
                            path=props.get(key, {}).get("path", key),
                            origin=props.get(key, {}).get("origin", part.extraction),
                            unit=props.get(key, {}).get("unit", ""),
                            verified=True,
                        )
                    )
            for selected in manual.pop(part.id, []):
                if (
                    not part.page
                    or selected.excerpt not in part.text
                    or not grounded(selected.excerpt, selected.value, selected.unit)
                ):
                    raise LibraryError("数值须位于指定 PDF 页的原文摘录中")
                if request.objects and selected.object_id not in request.objects:
                    raise LibraryError("标注对象超出审查范围")
                start = part.text.index(selected.excerpt)
                if part.text.count(selected.excerpt) > 1:
                    raise LibraryError("摘录重复，请补充上下文")
                key = canonical(selected.parameter)
                obj = dict(
                    base,
                    object_id=selected.object_id,
                    category=selected.category,
                    flags={key: selected.value},
                    name=selected.object_id,
                )
                facts.append(
                    dict(
                        obj,
                        parameter=key,
                        value=selected.value,
                        unit=selected.unit,
                        excerpt=selected.excerpt,
                        excerpt_start=start,
                        path=f"第 {part.page} 页",
                        verified=selected.confirmed,
                        origin=actor.get() or "本机核对",
                    )
                )
    if manual:
        raise LibraryError("引用片段与选定版本不匹配", 409)
    if len(facts) > 100000 or len(objects) > 20000:
        raise LibraryError("属性过多，请缩小审查范围")
    return objects, facts


def event(db: sqlite3.Connection, run: int, message: str) -> None:
    """进度游标按事务写入，重连时可重放。"""
    db.execute(
        "INSERT INTO check_events(run_id,created,message) VALUES(?,?,?)", (run, now(), message)
    )


def process(repo: Repository, run: int) -> None:
    """短事务领取任务，锁外执行规则，写入前再次核对版本。"""
    try:
        with repo.transaction(write=True) as db:
            if not db.execute(
                "UPDATE check_runs SET status='running' WHERE id=? AND status='queued'", (run,)
            ).rowcount:
                return
            event(db, run, "读取资料和规则版本")
        with repo.transaction() as db:
            row = db.execute("SELECT * FROM check_runs WHERE id=?", (run,)).fetchone()
            request = Launch.model_validate_json(row["request"])
            rules: list[tuple[int, Rule]] = []
            approvers: dict[int, str | None] = {}
            for key in request.rules:
                version = db.execute(
                    "SELECT body,approver FROM check_rules WHERE id=?", (key,)
                ).fetchone()
                rules.append((key, Rule.model_validate_json(version["body"])))
                approvers[key] = version["approver"]
            if not current(db, repo, row):
                raise LibraryError("资料已变化，请重新检查", 409)
            objects, facts = collect(db, request)
        with repo.transaction(write=True) as db:
            event(db, run, f"已读取 {len(objects)} 个对象、{len(facts)} 项参数，执行规则核验")
        result = evaluate(rules, objects, facts)
        # 核准人随版本冻结，复查和导出均不依赖当前登录会话。
        for item in result["coverage"]:
            item["approver"] = approvers[item["id"]]
        with repo.transaction(write=True) as db:
            if not current(db, repo, row):
                raise LibraryError("执行期间资料已变化，请复查", 409)
            db.executemany(
                "INSERT INTO check_facts(run_id,body) VALUES(?,?)",
                [(run, json.dumps(f, ensure_ascii=False)) for f in facts],
            )
            db.executemany(
                "INSERT INTO check_findings(run_id,body,status,updated) VALUES(?,?,'open',?)",
                [(run, json.dumps(f, ensure_ascii=False), now()) for f in result["findings"]],
            )
            db.execute(
                "UPDATE check_runs SET status='done',coverage=? WHERE id=?",
                (json.dumps(result["coverage"], ensure_ascii=False), run),
            )
            event(db, run, f"完成，共 {len(result['findings'])} 组发现")
            audit(db, "完成审查", str(run), len(result["findings"]), row["applicant"])
    except Exception as exc:
        with repo.transaction(write=True) as db:
            message = (
                str(exc) if isinstance(exc, LibraryError) else "审查执行失败，请核对输入并重试"
            )
            db.execute(
                "UPDATE check_runs SET status='failed',error=? WHERE id=?", (message, run)
            )
            event(db, run, message)
            audit(db, "审查失败", str(run), type(exc).__name__)


def issues_for_change(db: sqlite3.Connection, repo: Repository, change_id: int) -> list[str]:
    """复用在用发现并冻结定位信息，失效项只能作为待复查提示。"""
    rows = db.execute(
        """SELECT DISTINCT f.id AS fid,f.body,f.status AS decision,r.* FROM check_history h
    JOIN check_findings f ON f.id=h.finding_id JOIN check_runs r ON r.id=f.run_id
    WHERE h.change_id=? ORDER BY f.id""",
        (change_id,),
    )
    result = []
    for row in rows:
        if row["decision"] in {"dismissed", "resolved"}:
            continue
        if not current(db, repo, row):
            result.append(f"审查记录 {row['fid']} 依据已失效，请复查")
            continue
        item = json.loads(row["body"])
        refs = [
            f"{e['code']} {e['revision']} · {e['object_id']} · {e.get('path', '')} · 版本 {e['version_id']}"
            for e in item["evidence"][:5]
        ]
        result.append(
            f"审查记录 {row['fid']} · {item['name']} · {item['reason']} · " + "、".join(refs)
        )
    return result
