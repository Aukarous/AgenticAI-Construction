"""对资料和每个片段进行可用性检查，不修改原件。"""

from app.knowledge.schemas import Fragment, Metadata

USABLE = {"Approved", "For Coordination"}


def assess(meta: Metadata, fragments: list[Fragment]) -> list[str]:
    """汇总缺失的元数据与页级问题，任何一项失败都阻止进入正式索引。"""
    problems: list[str] = []
    if meta.status not in USABLE:
        problems.append("仅已批准或协调用资料可参与检索")
    for value, field in (
        (meta.revision, "版本号"),
        (meta.source, "资料来源"),
        (meta.owner, "负责人"),
        (meta.discipline, "所属专业"),
        (meta.stage, "项目阶段"),
    ):
        if not value.strip():
            problems.append(f"缺少{field}")
    if not fragments:
        problems.append("未提取到页面或空间")
    empty = [str(part.page or part.ifc_id) for part in fragments if not part.text.strip()]
    if empty:
        problems.append(
            f"无可用文本共 {len(empty)} 处，请检查扫描页或空白页（{'、'.join(empty[:20])}）"
        )
    return problems
