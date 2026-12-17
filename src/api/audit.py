"""Admin-only Audit Logs read API (Phase 3)."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.audit_logger import record_audit, sanitize_audit_payload
from api.auth import require_admin
from database.database import get_db
from database.models import ActivityLog

router = APIRouter()


async def _session() -> AsyncIterator[AsyncSession]:
    async for session in get_db().get_session():
        yield session


def _serialize_audit(row: ActivityLog) -> dict[str, Any]:
    parsed_details: Any = {}
    if row.details:
        if isinstance(row.details, str):
            try:
                parsed_details = json.loads(row.details)
            except ValueError:
                parsed_details = {"raw": row.details}
        else:
            parsed_details = row.details
    actor = getattr(row, "user", None)
    return {
        "id": row.id,
        "user_id": row.user_id,
        "username": actor.username if actor is not None else None,
        "action": row.action,
        "target_type": row.target_type,
        "target_id": row.target_id,
        "details": parsed_details,
        "ip_address": row.ip_address,
        "user_agent": row.user_agent,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/api/audit-logs")
async def list_audit_logs(
    action: Optional[str] = None,
    target_type: Optional[str] = None,
    user_id: Optional[int] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    stmt = select(ActivityLog).options(selectinload(ActivityLog.user))
    if action:
        stmt = stmt.where(ActivityLog.action == action)
    if target_type:
        stmt = stmt.where(ActivityLog.target_type == target_type)
    if user_id is not None:
        stmt = stmt.where(ActivityLog.user_id == user_id)
    stmt = stmt.order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
    stmt = stmt.offset(offset).limit(limit)
    result = await session.execute(stmt)
    return [_serialize_audit(r) for r in result.scalars().all()]


__all__ = ["router", "record_audit", "sanitize_audit_payload"]
