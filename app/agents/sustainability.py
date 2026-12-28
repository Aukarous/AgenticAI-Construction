"""隐含碳与寿命比较。"""

from app.agents.base import Specialist
from app.changes.schemas import Context, Finding
from app.tools.comparison import carbon


class SustainabilityAgent(Specialist):
    """记录碳核算边界和产品声明的确认情况。"""

    key = "sustainability"
    name = "可持续性分析"
    role = "可持续性顾问"
    capability = "按构件核算隐含碳，比较方案排放与单位面积指标，追溯碳因子和产品声明。"
    tool = "碳因子和寿命比较"

    def analyze(self, context: Context) -> Finding:
        """没有产品专属证据时，数据只作筛选。"""
        p = context.change.inputs
        missing = []
        risks = []
        facts = []
        values: dict[str, str | int | None] = {}
        lower = False
        if not p.epd_confirmed:
            missing.append("产品专属环境产品声明（EPD）待核实")
        if not p.carbon_scope:
            missing.append("缺少一致的碳核算边界")
        if p.carbon_a is not None and p.carbon_b is not None and p.carbon_scope:
            lower = p.carbon_b < p.carbon_a
            values.update(carbon(p.carbon_a, p.carbon_b, p.area))
            facts.append(
                f"隐含碳从 {p.carbon_a} 到 {p.carbon_b} kgCO₂e/m²，差值 {values['per_m2']} kgCO₂e/m²。"
            )
            if p.carbon_b > p.carbon_a:
                risks.append("单位面积隐含碳增加")
        elif p.carbon_a is None or p.carbon_b is None:
            missing.append("缺少两方案碳因子")
        if p.life_a and p.life_b:
            facts.append(f"使用寿命从 {p.life_a} 年到 {p.life_b} 年。")
            if p.life_b < p.life_a:
                risks.append("使用寿命缩短")
        else:
            missing.append("使用寿命数据不全")
        return self.finding(
            "".join(facts) or "暂无法进行同口径比较。",
            "补齐证据后再用于正式报告。" if missing else "复核使用寿命及环境影响。",
            sources=["申报碳因子及寿命参数"],
            assumptions=[p.carbon_scope] if p.carbon_scope else [],
            risks=risks,
            missing=missing,
            metrics=values,
            favorable=lower,
        )
