"""施工进度和现场质量的只读结论，保持原设计审查默认范围。"""

from decimal import Decimal
from typing import Any

from app.changes.schemas import ChangeError

Row = dict[str, Any]


class ProgressAnalyst:
    """按统计日核实原始事实，不把核实前的填报纳入偏差。"""

    @staticmethod
    def compare(plan: list[Row], actual: list[Row]) -> list[Row]:
        """按活动、区域和日期外连接，重复键在导入阶段已拒绝。"""
        left = {(r["activity_id"], r["zone_id"], r["data_date"]): r for r in plan}
        right = {(r["activity_id"], r["zone_id"], r["data_date"]): r for r in actual}
        result = []
        for key in sorted(left.keys() | right.keys()):
            a = left.get(key, {})
            b = right.get(key, {})
            reasons = []
            if not a:
                reasons.append("缺计划")
            if not b:
                reasons.append("缺实测")
            elif not b["verified"]:
                reasons.append("尚未核实")
            if b and not b.get("evidence_ref"):
                reasons.append("缺来源")
            for item, k, text in [(a, "planned_pct", "计划"), (b, "observed_pct", "实测")]:
                if item and (item.get(k) is None or not 0 <= Decimal(item[k]) <= 100):
                    reasons.append(text + "完成率缺失或越界")
            delta = None if reasons else Decimal(b["observed_pct"]) - Decimal(a["planned_pct"])
            state = (
                "待核实"
                if reasons
                else "落后"
                if delta < 0
                else "按计划"
                if delta == 0
                else "提前"
            )
            result.append(
                {
                    **a,
                    **b,
                    "variance_pp": str(delta) if delta is not None else None,
                    "state": state,
                    "gaps": reasons,
                }
            )
        return result

    @staticmethod
    def scenario(data: Row) -> Row:
        """以人班为基准计费，转移零人时不产生转场费。"""
        move = data["move"]
        if move > min(data["crew"], data["capacity"]):
            raise ChangeError("转移人数超过班组人数或接收区容量")
        unit = data["shifts"] * Decimal(data["rate"])
        hold = data["crew"] * unit
        transfer = (data["crew"] - move) * unit + (Decimal(data["fee"]) if move else 0)
        return dict(
            hold=str(hold),
            transfer=str(transfer),
            saving=str(hold - transfer),
            conditions=[]
            if not move or data["confirmed"]
            else ["区域放行", "任务适配", "材料到位", "现场监督", "通行条件"],
        )


class SiteInspector:
    """仅汇总实测和工单证据，不作合规签发。"""

    @staticmethod
    def describe(ticket: Row) -> str:
        """保留楼板、时点、工序以及受影响的采购范围。"""
        return f"现场问题 #{ticket['id']} · {ticket['component']} · {ticket['p98']} mm / 限值 {ticket['limit']} mm · {ticket['status']} · {ticket['note']}"
