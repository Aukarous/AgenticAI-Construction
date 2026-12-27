"""确定性工程校核。原始值、核对状态和规则适用性分别保存。"""

import re
from decimal import Decimal
from itertools import groupby
from typing import Any, Literal

from pydantic import Field, model_validator

from app.knowledge.schemas import Contract, Label
from app.tools.properties import canonical

OPS = Literal["required", "confirmed", "same", "max", "min", "range", "enum"]
LEVEL = Literal["high", "medium", "low"]
METRICS = {
    "u_value": "传热系数",
    "height": "净高",
    "fire_rating": "耐火极限",
    "asset_class": "资产分类",
    "clearance": "检修净距",
    "space_class": "空间分类",
    "access_confirmed": "无障碍净距确认",
}
EMPTY = {"", "placeholder", "tbd", "待填", "待定", "未填写", "-", "n/a"}
UNITS = {
    "毫米": ("mm", 1),
    "mm": ("mm", 1),
    "cm": ("mm", 10),
    "厘米": ("mm", 10),
    "m": ("mm", 1000),
    "米": ("mm", 1000),
    "min": ("min", 1),
    "分钟": ("min", 1),
    "小时": ("min", 60),
    "h": ("min", 60),
    "w/m2k": ("U", 1),
}


class Rule(Contract):
    """每次更新发布一个不可变规则版本。"""

    name: Label
    category: Label
    parameter: Label
    op: OPS
    reference: Label
    owner: Label
    severity: LEVEL = "medium"
    discipline: str = ""
    stage: str = ""
    condition: str = ""
    unit: str = ""
    limit: Decimal | None = Field(default=None, allow_inf_nan=False)
    upper: Decimal | None = Field(default=None, allow_inf_nan=False)
    choices: list[Label] = Field(default_factory=list, max_length=100)
    tolerance: Decimal = Field(default=Decimal(0), ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def limits(self) -> "Rule":
        """规则依据和单位必须明确，防止把空限值当成零。"""
        if self.op in {"min", "max", "range"} and (self.limit is None or not self.unit):
            raise ValueError("请填写限值和单位")
        if self.op == "range" and (
            self.upper is None or self.limit is None or self.upper < self.limit
        ):
            raise ValueError("请核对区间上下限")
        if self.op == "enum" and not self.choices:
            raise ValueError("请填写允许值")
        if self.limit is not None and (
            abs(self.limit) > Decimal("1e18") or self.limit.as_tuple().exponent < -18
        ):
            raise ValueError("超出可复核精度")
        if self.tolerance and not self.unit:
            raise ValueError("公差必须指定单位")
        return self


def grounded(excerpt: str, value: str, unit: str) -> bool:
    """验证数字边界，避免用长串中的局部数字或另一列的单位作证。"""
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", value):
        return value in excerpt and unit in excerpt
    pattern = r"(?<![\d.,+\-])" + re.escape(value) + r"(?!\d|[.,]\d)"
    for match in re.finditer(pattern, excerpt):
        tail = excerpt[match.end() :].lstrip()
        if unit and tail.startswith(unit) and not re.match(r"[a-zA-Z²³/]", tail[len(unit) :]):
            return True
        if not unit and not re.match(r"(?:mm|cm|m|h|min|米|厘米|毫米|小时|分钟|W/)", tail):
            return True
    return False


class Fact(Contract):
    """来源定位由服务端补充，PDF 人工核对值须保留原文。"""

    chunk_id: int = Field(gt=0)
    object_id: Label
    category: Label
    parameter: Label
    value: Label
    unit: str = Field(default="", max_length=40)
    excerpt: Label
    confirmed: bool = False


class Launch(Contract):
    """每批指定检查范围和用户选择的规则版本。"""

    versions: list[int] = Field(min_length=1, max_length=60)
    rules: list[int] = Field(min_length=1, max_length=100)
    facts: list[Fact] = Field(default_factory=list, max_length=2000)
    objects: list[Label] = Field(default_factory=list, max_length=200)
    parent: int | None = None


def measure(raw: object, unit: str, target: str) -> Decimal | None:
    """采用十进制定点比较，未知或不相容的单位交给人工。"""
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(.*)", str(raw).strip())
    if not match or len(match[1]) > 40:
        return None

    def scale(symbol: str) -> tuple[str, int]:
        """保留未知单位的原始大小写，避免混淆量级。"""
        key = re.sub(
            r"[\s·()/*²⁻^-]", "", symbol.replace("²", "2").replace("㎡", "m2").replace("×", "")
        ).lower()
        return UNITS.get(key, (symbol.strip(), 1))

    if match[2] and unit and scale(match[2]) != scale(unit):
        return None
    source, factor = scale(match[2] or unit)
    dest, divisor = scale(target)
    if not source or not dest or source != dest:
        return None
    from decimal import localcontext

    with localcontext() as ctx:
        ctx.prec = 60
        return Decimal(match[1]) * factor / divisor


def evaluate(
    rules: list[tuple[int, Rule]], objects: list[dict[str, Any]], facts: list[dict[str, Any]]
) -> dict[str, Any]:
    """对每个适用对象保留证据，按规则汇总问题，缺证不能获得合格结论。"""
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    coverage: list[dict[str, Any]] = []
    for rid, rule in rules:
        key = canonical(rule.parameter)
        counts = {"通过": 0, "发现": 0, "待核验": 0, "不适用": 0}

        passed: set[str] = set()

        def record(reason: str, items: list[dict[str, Any]], *, pending: bool = False) -> None:
            """保留单个对象的全部来源，风险按规则合并呈现。"""
            state = "待核验" if pending else "发现" if reason else "通过"
            counts[state] += 1
            if not reason:
                passed.update(x["object_id"] for x in items)
            if reason:
                group = groups.setdefault(
                    (rid, reason),
                    {
                        "rule_id": rid,
                        "reason": reason,
                        "state": state,
                        "severity": rule.severity,
                        "owner": rule.owner,
                        "name": rule.name,
                        "evidence": [],
                    },
                )
                group["evidence"].extend(items)

        def applies(item: dict[str, Any]) -> bool:
            """相同编号只在指定专业、阶段和构件类别中参与匹配。"""
            return all(
                not v or v == "*" or v == item[k]
                for k, v in (
                    ("category", rule.category),
                    ("discipline", rule.discipline),
                    ("stage", rule.stage),
                )
            )

        matches = [x for x in facts if applies(x) and x["parameter"] == key]
        targets = [x for x in objects if applies(x)]
        if rule.op == "same":
            if rule.condition:
                # 同一对象的适用范围需由已核实来源确定，缺失或冲突时留给人工。
                flags: dict[str, set[str]] = {}
                for obj in targets:
                    raw = str(obj["flags"].get(canonical(rule.condition), "")).lower()
                    if raw:
                        flags.setdefault(obj["object_id"], set()).add(
                            "yes"
                            if raw in {"true", "是", "1"}
                            else "no"
                            if raw in {"false", "否", "0"}
                            else "unknown"
                        )
                eligible = set()
                for oid, obj in {o["object_id"]: o for o in targets}.items():
                    if flags.get(oid) == {"yes"}:
                        eligible.add(oid)
                    elif flags.get(oid) == {"no"}:
                        counts["不适用"] += 1
                    else:
                        record("适用条件待核验", [obj], pending=True)
                matches = [m for m in matches if m["object_id"] in eligible]
                targets = [o for o in targets if o["object_id"] in eligible]
            for oid, batch in groupby(
                sorted(matches, key=lambda x: x["object_id"]), lambda x: x["object_id"]
            ):
                rows = list(batch)
                if any(str(r["value"]).strip().lower() in EMPTY for r in rows):
                    record("存在未填写的比较值", rows, pending=True)
                    continue
                if len({r["sha256"] for r in rows}) < 2 or any(not r["verified"] for r in rows):
                    record("缺少独立的已核对来源", rows, pending=True)
                    continue
                if rule.unit:
                    values = [measure(r["value"], r["unit"], rule.unit) for r in rows]
                    if None in values:
                        record("数值或单位待核验", rows, pending=True)
                        continue
                    conflict = max(values) - min(values) > rule.tolerance
                else:
                    conflict = len({(str(r["value"]).strip(), r["unit"]) for r in rows}) > 1
                record("跨资料参数不一致" if conflict else "", rows)
            compared = {m["object_id"] for m in matches}
            absent = {o["object_id"]: o for o in targets if o["object_id"] not in compared}
            for obj in absent.values():
                record("缺少比较资料", [obj], pending=True)
        else:
            for obj in targets:
                if rule.condition:
                    flag = str(obj["flags"].get(canonical(rule.condition), "")).lower()
                    if flag in {"false", "否", "0"}:
                        counts["不适用"] += 1
                        continue
                    if flag not in {"true", "是", "1"}:
                        record("适用条件待核验", [obj], pending=True)
                        continue
                if key not in obj["flags"]:
                    record(
                        "缺少属性" if rule.op in {"required", "confirmed"} else "缺少核验值",
                        [obj],
                        pending=rule.op not in {"required", "confirmed"},
                    )
            for item in matches:
                val = str(item["value"]).strip()
                if rule.condition and str(
                    item["flags"].get(canonical(rule.condition), "")
                ).lower() not in {"true", "是", "1"}:
                    continue
                if val.lower() in EMPTY:
                    record("属性缺失或模板占位", [item])
                elif not item["verified"]:
                    record("提取值待人工核验", [item], pending=True)
                elif rule.op == "required":
                    record("", [item])
                elif rule.op == "confirmed":
                    record(
                        "" if val.lower() in {"true", "1", "是", "已确认"} else "尚未确认",
                        [item],
                    )
                elif rule.op == "enum":
                    record("" if val in rule.choices else "不在允许值内", [item])
                else:
                    value = measure(val, item["unit"], rule.unit)
                    if value is None:
                        record("数值或单位待核验", [item], pending=True)
                        continue
                    assert rule.limit is not None
                    lower = rule.limit if rule.op != "max" else None
                    upper = (
                        rule.limit
                        if rule.op == "max"
                        else rule.upper
                        if rule.op == "range"
                        else None
                    )
                    delta = (
                        value - upper
                        if upper is not None and value > upper
                        else value - lower
                        if lower is not None and value < lower
                        else Decimal(0)
                    )
                    record(
                        "超出核准限值" if abs(delta) > rule.tolerance else "",
                        [
                            dict(
                                item,
                                normalized=str(value),
                                delta=str(delta),
                                target_unit=rule.unit,
                            )
                        ],
                    )
        if not sum(counts.values()):
            record("未读取到适用对象或参数", [], pending=True)
        coverage.append(
            {
                "id": rid,
                "rule": rule.model_dump(mode="json"),
                "counts": counts,
                "passed": sorted(passed),
            }
        )
    return {"coverage": coverage, "findings": list(groups.values())}
