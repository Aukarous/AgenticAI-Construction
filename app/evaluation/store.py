"""项目评测记录采用追加版本；一轮任务的完成状态从已落盘明细恢复。"""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator
from typing_extensions import Self

from app.changes.schemas import ChangeError
from app.evaluation.replay import LABELS, calculate, freeze, numeric_unit
from app.governance.access import audit
from app.knowledge.repository import now
from app.progress.store import DB, Data, user
from app.repository import Repository

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS evaluation_tolerances(
    sample INTEGER PRIMARY KEY REFERENCES evaluation_cases(id),fields TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS workflow_versions(
    id INTEGER PRIMARY KEY,workflow TEXT,revision TEXT,created TEXT,UNIQUE(workflow,revision))""",
    """CREATE TABLE IF NOT EXISTS trace_links(
    id INTEGER PRIMARY KEY,created TEXT,actor TEXT,action TEXT,details TEXT)""",
    """CREATE TABLE IF NOT EXISTS evaluation_cases(
    id INTEGER PRIMARY KEY,workflow TEXT,source INTEGER,subject TEXT,snapshot TEXT,
    digest TEXT,expected TEXT,tolerance REAL,baseline TEXT,parent INTEGER UNIQUE REFERENCES evaluation_cases(id),
    trace INTEGER REFERENCES trace_links(id),created TEXT,author TEXT)""",
    """CREATE TABLE IF NOT EXISTS evaluation_runs(
    id INTEGER PRIMARY KEY,created TEXT,author TEXT,ids TEXT,status TEXT,trace INTEGER REFERENCES trace_links(id),
    version TEXT,explain INTEGER,problem TEXT)""",
    """CREATE TABLE IF NOT EXISTS evaluation_results(
    run INTEGER REFERENCES evaluation_runs(id),sample INTEGER REFERENCES evaluation_cases(id),
    actual TEXT,delta TEXT,critical INTEGER,elapsed REAL,problem TEXT,commentary TEXT,
    PRIMARY KEY(run,sample))""",
    """CREATE TABLE IF NOT EXISTS pilot_reviews(
    id INTEGER PRIMARY KEY,workflow TEXT,run INTEGER REFERENCES evaluation_runs(id),parent INTEGER REFERENCES pilot_reviews(id),
    created TEXT,author TEXT,payload TEXT,trace INTEGER REFERENCES trace_links(id))""",
)


class Input(BaseModel):
    """仅处理明确登记的输入字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Case(Input):
    """预期由本人独立标定，客户端不可提交冻结运算结果。"""

    workflow: Literal[
        "planning",
        "design",
        "equipment",
        "manufacturing",
        "bim",
        "carbon",
        "cost",
        "procurement",
    ]
    source: PositiveInt
    subject: str = Field(default="", max_length=1000)
    expected: Data
    tolerance: float = Field(default=0, ge=0, le=100000)
    limits: dict[str, dict[str, float | str]] = Field(default_factory=dict, max_length=60)
    parent: PositiveInt | None = None

    @model_validator(mode="after")
    def validate_expected(self) -> Self:
        """受控预期结构排除非有限值和过深的嵌套。"""
        if (
            not isinstance(self.expected.get("status"), str)
            or self.expected.get("status") not in LABELS[self.workflow]
            or set(self.expected)
            - {
                "status",
                "missing",
                "findings",
                "objects",
                "suppliers",
                "reference",
                "lines",
                "total",
                "subtotal",
                "baseline",
                "delta",
                "movement",
                "unit",
                "terms",
                "metrics",
                "sources",
                "risks",
                "checks",
                "shortlist",
                "ranking",
                "reasons",
                "blocked",
                "weights",
                "maturity",
                "cost",
                "carbon",
            }
        ):
            raise ValueError("请核对评测标签和判据字段")
        if set(self.expected) - {"status"} and not all(
            isinstance(v, (list, dict, float, int))
            or (k in {"unit", "total", "subtotal", "delta"} and isinstance(v, str))
            or k in {"total", "subtotal", "delta"}
            and v is None
            for k, v in self.expected.items()
            if k != "status"
        ):
            raise ValueError("附加判据请使用列表、数值或对象")
        if len(dumps(self.expected)) > 16000:
            raise ValueError("预期内容过长")
        return self


class Launch(Input):
    """一个版本族每次只可选择一个标注。"""

    cases: list[PositiveInt] = Field(min_length=1, max_length=100)
    explain: bool = False


def dumps(data: object) -> str:
    """规范化编码用于版本指纹。"""
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False)


def trace(db: DB, action: str, details: Data) -> int:
    """审计表只持有引用，冻结数据保存在项目数据库内。"""
    cur = db.execute(
        "INSERT INTO trace_links(created,actor,action,details) VALUES(?,?,?,?)",
        (now(), user(), action, dumps(details)),
    )
    assert cur.lastrowid
    audit(db, action, "工作流评测", dict(trace=cur.lastrowid))
    return cur.lastrowid


def entry(db: DB, key: int) -> Data:
    """解码一个不可修改的样本版本。"""
    row = db.execute("SELECT * FROM evaluation_cases WHERE id=?", (key,)).fetchone()
    if not row:
        raise ChangeError("找不到该样本", 404)
    item = dict(row)
    for k in ("snapshot", "expected", "baseline"):
        item[k] = json.loads(item[k])
    bound = db.execute(
        "SELECT fields FROM evaluation_tolerances WHERE sample=?", (key,)
    ).fetchone()
    item["limits"] = json.loads(bound[0]) if bound else {}
    return item


def create(db: DB, item: Case, repo: Repository | None = None) -> Data:
    """修订沿用原始输入和首版计算结果，禁止偷偷更换依据。"""
    if item.workflow in {"equipment", "manufacturing"} and item.subject:
        raise ChangeError("设备和制造记录请直接按业务编号取样")
    if item.parent:
        original = entry(db, item.parent)
        if (original["workflow"], original["source"], original["subject"]) != (
            item.workflow,
            item.source,
            item.subject,
        ):
            raise ChangeError("预期修订不能更换样本来源", 409)
        if db.execute(
            "SELECT 1 FROM evaluation_cases WHERE parent=?", (item.parent,)
        ).fetchone():
            raise ChangeError("请从最新标注修订", 409)
        data = original["snapshot"]
        baseline = original["baseline"]
    else:
        data = freeze(db, item.workflow, item.source, item.subject, repo)
        baseline = json.loads(dumps(calculate(item.workflow, data)))
    if not set(item.expected).issubset(baseline.keys()):
        raise ChangeError("该流程没有对应判据")
    for field, spec in item.limits.items():
        unit = numeric_unit(field, baseline)
        amount = spec.get("absolute")
        if (
            not unit
            or set(spec) != {"unit", "absolute"}
            or unit != spec["unit"]
            or type(amount) not in (int, float)
            or not 0 <= amount <= 100000
        ):
            raise ChangeError("容差须用于指定测量字段且单位一致：" + field)
    key = hashlib.sha256(dumps([item.workflow, data]).encode()).hexdigest()
    if (
        not item.parent
        and db.execute("SELECT 1 FROM evaluation_cases WHERE digest=?", (key,)).fetchone()
    ):
        raise ChangeError("已有相同输入，请修订已有样本", 409)
    tid = trace(
        db,
        "冻结样本",
        dict(workflow=item.workflow, source=item.source, digest=key, parent=item.parent),
    )
    cur = db.execute(
        """INSERT INTO evaluation_cases(workflow,source,subject,snapshot,digest,expected,
                   tolerance,baseline,parent,trace,created,author) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            item.workflow,
            item.source,
            item.subject,
            dumps(data),
            key,
            dumps(item.expected),
            item.tolerance,
            dumps(baseline),
            item.parent,
            tid,
            now(),
            user(),
        ),
    )
    assert cur.lastrowid
    db.execute(
        "INSERT INTO evaluation_tolerances VALUES(?,?)", (cur.lastrowid, dumps(item.limits))
    )
    return entry(db, cur.lastrowid)


def summary(rows: list[Data]) -> Data:
    """只统计已执行样本；运行失败计入分母，误放行单独计数。"""
    passed = sum(not r["problem"] and not r["delta"] for r in rows)
    # 风险样本集只能由标注决定，发生异常与否不改变分母。
    risk = [r for r in rows if r["expected"]["status"] != LABELS[r["workflow"]][0]]
    unsafe = sum(bool(r["critical"]) for r in risk)
    risky = len(risk)
    return dict(
        count=len(rows),
        passed=passed,
        rate=passed / len(rows) if rows else None,
        critical=unsafe,
        should_block=risky,
        evidence_errors=sum(
            any(d["field"].startswith("sources") for d in r["delta"]) for r in rows
        ),
        value_errors=sum(
            any(
                d["field"].startswith(
                    ("terms", "metrics", "checks", "cost", "carbon", "maturity")
                )
                for d in r["delta"]
            )
            for r in rows
        ),
        unsafe_rate=unsafe / risky if risky and unsafe <= risky else None,
        errors=sum(bool(r["problem"]) for r in rows),
        missing=sum(bool(r["actual"].get("missing")) for r in rows),
        elapsed_ms=round(sum(r["elapsed"] for r in rows), 3),
    )


def results(db: DB, key: int) -> list[Data]:
    """结果关联运行时实际使用的标注版本。"""
    return [
        dict(
            **dict(r),
            actual=json.loads(r["output"]),
            limits=json.loads(r["bounds"]),
            delta=json.loads(r["diff"]),
            expected=json.loads(r["gold"]),
        )
        for r in db.execute(
            """SELECT r.sample,r.actual AS output,r.delta AS diff,r.critical,r.elapsed,r.problem,
        r.commentary,c.tolerance,COALESCE(b.fields,'{}') AS bounds,c.expected AS gold,c.workflow,c.source,c.subject,c.digest,c.trace,c.parent
        FROM evaluation_results r JOIN evaluation_cases c ON c.id=r.sample LEFT JOIN evaluation_tolerances b ON b.sample=c.id WHERE r.run=? ORDER BY r.sample""",
            (key,),
        )
    ]


def detail(db: DB, key: int) -> Data:
    """按实际完成量报告进度。"""
    row = db.execute("SELECT * FROM evaluation_runs WHERE id=?", (key,)).fetchone()
    if not row:
        raise ChangeError("未找到评测任务", 404)
    rows = results(db, key)
    return dict(
        **dict(row), total=len(json.loads(row["ids"])), results=rows, summary=summary(rows)
    )
