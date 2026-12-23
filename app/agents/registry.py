"""只有服务端注册的专业可以组成工作流。"""

from collections.abc import Mapping

from app.agents.base import Specialist
from app.agents.bim import BimAgent
from app.agents.cost import CostAgent
from app.agents.operations import OperationsAgent
from app.agents.planning import PlanningAgent
from app.agents.procurement import ProcurementAgent
from app.agents.sustainability import SustainabilityAgent
from app.changes.schemas import ChangeError

Registry = Mapping[str, type[Specialist]]
SPECIALISTS: Registry = {
    cls.key: cls
    for cls in (
        BimAgent,
        CostAgent,
        SustainabilityAgent,
        ProcurementAgent,
        PlanningAgent,
        OperationsAgent,
    )
}


def select(keys: list[str] | None, registry: Registry = SPECIALISTS) -> list[str]:
    """稳定排序避免并行结果的显示顺序随线程调度变化。"""
    if keys is None:
        return list(registry)
    if not keys or len(set(keys)) != len(keys) or set(keys) - registry.keys():
        raise ChangeError("请选择已注册且不重复的专业")
    return [key for key in registry if key in keys]
