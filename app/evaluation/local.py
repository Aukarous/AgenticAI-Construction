"""固定的本机查询：不接受任意表名、路径、写操作或外部地址。"""

from datetime import date
from hashlib import sha256

from fastapi import APIRouter, Query, Request, Response

from app.changes.schemas import ChangeError
from app.estimates.repository import fetch
from app.estimates.schemas import Estimate
from app.feasibility.evidence import verify
from app.feasibility.schemas import Rules
from app.progress.store import Data
from app.repository import Repository
from app.schemas import Issue
from app.tools.ledger import compare


def local_router(repo: Repository) -> APIRouter:
    """所有入口沿用现有会话与项目分级，查询事务仅允许读取。"""
    from fastapi import Depends

    def loopback(request: Request, response: Response) -> None:
        """只接受回环访问，禁用共享缓存。"""
        peer = request.client.host if request.client else ""
        from ipaddress import ip_address

        try:
            allowed = ip_address(peer).is_loopback
        except ValueError:
            allowed = (
                peer == "testclient"
                and request.scope.get("server", ("", ""))[0] == "testserver"
            )
        if not allowed:
            raise ChangeError("请在本机工作台查询", 403)
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(prefix="/local", dependencies=[Depends(loopback)], tags=["本机快查"])

    @router.get("/open-issues")
    def outstanding(zone: str = Query("", max_length=100), as_of: date | None = None) -> Data:
        """未正式关闭的设计问题按所选日期核算；截止日当天不算逾期。"""
        day = as_of or date.today()
        with repo.transaction() as db:
            db.execute("PRAGMA query_only=ON")
            rows = []
            for key, raw in db.execute("SELECT id,payload FROM issues ORDER BY id"):
                v = Issue.model_validate_json(raw)
                if (
                    v.status == "Closed"
                    or v.raised_date > day
                    or zone.strip()
                    and zone.strip() != v.zone
                ):
                    continue
                rows.append(
                    dict(
                        **v.model_dump(mode="json"),
                        overdue=bool(v.due_date and v.due_date < day),
                        source="设计问题 #" + key,
                        version=sha256(raw.encode("utf-8")).hexdigest(),
                    )
                )
            return dict(
                as_of=day,
                scope="当前问题台账，按所选日期核对提出和到期时间",
                count=len(rows),
                rows=rows,
            )

    @router.get("/planning-constraints")
    def rules(version: int = Query(gt=0)) -> Data:
        """校验规则版本与现行原件，保留页码以及每项例外。"""
        with repo.transaction() as db:
            db.execute("PRAGMA query_only=ON")
            r = fetch(db, version, "constraints")
            data = r["data"]
            revisions = verify(db, repo, Rules(name=data["name"], rules=data["rules"]))
            if revisions != data["sources"]:
                raise ChangeError("约束原件已变化，请重新核实", 409)
            return dict(
                version=version,
                source="规划约束集 #" + str(version),
                as_of=date.today(),
                name=r["name"],
                sources=revisions,
                rows=data["rules"],
            )

    @router.get("/facade-cost-movement")
    def facade(version: int = Query(gt=0), code: str = Query("", max_length=120)) -> Data:
        """按报告版本及清单行定位量价变化，不从缺失依据推定差额。"""
        with repo.transaction() as db:
            db.execute("PRAGMA query_only=ON")
            r = fetch(db, version, "cost")
            d = r["data"]
            if not d.get("baseline"):
                raise ChangeError("请选择包含基准清单的造价版本", 409)
            new, old = [Estimate.model_validate(d[k]["data"]) for k in ("estimate", "baseline")]
            result = compare("cost", new, old)
            selected = {
                v.code
                for book in (old, new)
                for v in book.lines
                if (
                    v.code == code.strip()
                    if code.strip()
                    else any(s in v.component for s in ("幕墙", "外墙", "外立面"))
                )
            }
            before = {v["code"]: v for v in result["baseline"]["lines"]}
            after = {v["code"]: v for v in result["current"]["lines"]}
            rows = [
                dict(**m, original=before.get(m["code"]), current=after.get(m["code"]))
                for m in result["movement"]
                if m["code"] in selected
            ]
            if code and not selected:
                raise ChangeError("所选版本未包含该清单编号", 404)
            valid = bool(rows) and all(r.get("delta") is not None for r in rows)
            return dict(
                version=version,
                source=d["estimate_id"],
                baseline=d["baseline_id"],
                as_of=r["created"][:10],
                unit=result["unit"],
                rows=rows,
                total=sum(r["delta"] for r in rows) if valid else None,
                missing=result["missing"],
                covered=valid,
            )

    return router
