"""协调业务编排，隔离数据访问、只读分析与周报写入。"""

from datetime import date
from functools import partial

from app.agents.coordination import CoordinationAgent, summarize
from app.llm import draft_summary
from app.repository import Repository
from app.schemas import Report, ReportRequest, Statistics


class CoordinationService:
    """实时看板与报告使用同一套计算规则。"""

    def __init__(self, repository: Repository) -> None:
        """仓储只交给服务层，智能体仅接收文字生成函数。"""
        self.repository = repository
        self.agent = CoordinationAgent(partial(draft_summary, settings=repository.settings))

    def statistics(self, as_of: date) -> Statistics:
        """只计算指标，不调用模型或生成历史记录。"""
        return summarize(self.repository.context(as_of))

    def generate(self, request: ReportRequest) -> Report:
        """冻结生成时的证据，初始状态一律为待复核。"""
        context = self.repository.context(request.as_of)
        return self.repository.save(self.agent.run(context, request.request), request.request)
