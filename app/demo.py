"""为默认演示库构造可复核的虚构台账，所有日期相对首次启动日。"""

from datetime import date, timedelta

from app.schemas import ImportBatch, Issue, Rfi


def sample_ledger(today: date) -> ImportBatch:
    """覆盖已关闭、逾期、跨专业和缺少资料等常见场景。"""
    rows = [
        ("建筑", "A 座", "南立面幕墙节点复核", -9, "幕墙详图 A-15", "Open"),
        ("结构", "B 座", "设备基础预留孔复核", -7, None, "In Review"),
        ("暖通", "地下车库", "车道上方风管净高复核", -5, "综合管线图 M-08", "Open"),
        ("电气", "地下车库", "桥架转弯空间复核", -3, None, "In Progress"),
        ("给排水", "A 座", "立管检修空间复核", -1, "给排水图 P-03", "Open"),
        ("建筑", "B 座", "门洞编号核对", -2, "门窗表 A-06", "Closed"),
    ]
    issues = [
        Issue(
            issue_id=f"SJ-{number:03}",
            discipline=discipline,
            zone=zone,
            description=description,
            raised_date=today + timedelta(days=offset - 4),
            due_date=today + timedelta(days=offset),
            linked_document=document,
            status=status,
        )
        for number, (discipline, zone, description, offset, document, status) in enumerate(
            rows, 1
        )
    ]
    rfis = [
        Rfi(
            rfi_id=f"RFI-{number:03}",
            discipline=issue.discipline,
            zone=issue.zone,
            raised_date=issue.raised_date,
            due_date=today + timedelta(days=number),
            question=f"{issue.description}采用的最新版图纸编号是什么？",
            status="Open",
        )
        for number, issue in enumerate(issues[:3], 1)
    ]
    return ImportBatch(issues=issues, rfis=rfis)
