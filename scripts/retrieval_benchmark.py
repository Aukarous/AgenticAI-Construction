"""用固定中文工程资料和人工标注页码评测本地混合检索 v1。"""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from app.core import Settings
from app.knowledge.schemas import Metadata, Search
from app.knowledge.service import KnowledgeService
from app.repository import Repository

# 同一份文件放入相近主题的干扰页，只有明确回答问题的页面才算命中。
PAGES: tuple[str, ...] = (
    "地下车库入口坡道宽度为七米，入口上方设置雨棚。",
    "地下车库标准停车区域的最低净高为二点四米。",
    "建筑高度以室外地坪为起点，限高八十米。",
    "东侧建筑退界六米，沿街侧预留步行道。",
    "消防车道转弯半径为十二米，禁止停车。",
    "地下机房的通风管道应设置防火阀。",
    "首层公共空间采用石材地面，周边安装照明。",
    "办公区南向窗户配外遮阳板，以改善日照条件。",
    "幕墙面板采用再生铝，降低材料碳排放。",
    "天花内风管与桥架交叉时，桥架应避让。",
    "屋顶机房检修门向外开启，门前应留出操作空间。",
    "办公室地面铺设可拆卸地板，便于维护线缆。",
)
QUERIES: tuple[tuple[str, int], ...] = (
    ("地下车库入口的坡道有多宽？", 1),
    ("地下车库入口通过坡道后，停车位的净高下限？", 2),
    ("building height", 3),
    ("东侧退线", 4),
    ("消防车转弯半径", 5),
    ("地下设备房的通风防火措施", 6),
    ("public realm 地面材料", 7),
    ("办公区南向的遮阳方案", 8),
    ("幕墙 carbon 减排选材", 9),
    ("duct 与桥架冲突时谁避让？", 10),
    ("机房维护时如何开门？", 11),
    ("办公室的地面铺什么材料？", 12),
)


def _document() -> bytes:
    """在内存中生成带真实文字层的虚构资料，页序对应固定标注。"""
    with pymupdf.open() as document:
        for text in PAGES:
            page = document.new_page()
            page.insert_text((40, 80), text, fontname="china-s")
        return document.tobytes()


def _scores(ranks: list[int]) -> dict[str, int | float]:
    """汇总前三名中的首个正确页次序，未命中按零分计入分母。"""
    count = len(ranks)
    if not count:
        raise ValueError("评测集缺少查询")
    return {
        "样本数": count,
        "Hit@1": sum(rank == 1 for rank in ranks) / count,
        "Hit@3": sum(rank > 0 for rank in ranks) / count,
        "MRR@3": sum(1 / rank for rank in ranks if rank) / count,
    }


def benchmark_retrieval() -> dict[str, int | float]:
    """在独立临时库内导入、核验、索引并实际检索，不读取工程原件。

    Returns:
        查询数量和以 0 到 1 表示的命中率、平均倒数排名。
    """
    with TemporaryDirectory() as folder:
        repository = Repository(Settings(Path(folder) / "benchmark.sqlite3"))
        repository.initialize()
        library = KnowledgeService(repository)
        meta = Metadata(
            date=date(2026, 12, 20),
            discipline="建筑",
            revision="V1",
            status="Approved",
            owner="样例负责人",
            stage="施工图",
            source="离线评测集",
        )
        version = library.upload("说明.pdf", _document(), meta, "A-01", None, False)
        if not version.current or not version.ready or version.chunk_count != len(PAGES):
            raise RuntimeError("样本入库或核验失败，请检查解析与索引流程")
        ranks: list[int] = []
        for query, expected in QUERIES:
            hits = library.lookup(Search(query=query, top_k=3, mode="hybrid"))
            ranks.append(next((i for i, hit in enumerate(hits, 1) if hit.page == expected), 0))
        return _scores(ranks)
