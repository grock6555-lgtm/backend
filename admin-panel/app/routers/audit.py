from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import require_admin
from ..db import get_db
from ..models import Admin, AdminAuditLog
from ..templating import templates


router = APIRouter(prefix="/audit")


@router.get("", response_class=HTMLResponse)
async def audit_log(
    request: Request,
    page: int = Query(1, ge=1),
    me: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    per_page = 100
    rows = (await db.execute(
        select(AdminAuditLog)
        .order_by(AdminAuditLog.created_at.desc())
        .limit(per_page)
        .offset((page - 1) * per_page)
    )).scalars().all()

    admin_ids = {r.admin_id for r in rows}
    admins_map: dict = {}
    if admin_ids:
        admins = (await db.execute(
            select(Admin).where(Admin.id.in_(list(admin_ids)))
        )).scalars().all()
        admins_map = {a.id: a for a in admins}

    return templates.TemplateResponse(
        "audit.html",
        {
            "request":  request,
            "me":       me,
            "rows":     rows,
            "admins":   admins_map,
            "page":     page,
            "has_next": len(rows) == per_page,
        },
    )
