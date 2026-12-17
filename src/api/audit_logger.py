"""Redacted structured audit-log writer backed by ``activity_logs``."""

from __future__ import annotations

import json
from typing import Any, Optional

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import ActivityLog, utcnow

_REDACTED_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "old_password",
        "new_password",
        "pin",
        "pin_hash",
        "token",
        "access_token",
        "refresh_token",
        "secret",
        "authorization",
        "api_key",
        "server_key",
    }
)


def sanitize_audit_payload(value: Any) -> Any:
    """Recursively redact secret fields so credentials never enter audit logs."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if str(k).strip().lower() in _REDACTED_KEYS:
                cleaned[str(k)] = "[REDACTED]"
            else:
                cleaned[str(k)] = sanitize_audit_payload(v)
        return cleaned
    if isinstance(value, list):
        return [sanitize_audit_payload(item) for item in value]
    return value


async def record_audit(
    session: AsyncSession,
    *,
    action: str,
    user_id: Optional[int] = None,
    target_type: Optional[str] = None,
    target_id: Optional[int] = None,
    before: Any = None,
    after: Any = None,
    metadata: Optional[dict[str, Any]] = None,
    request: Optional[Request] = None,
    commit: bool = False,
) -> ActivityLog:
    """Append a structured audit entry to ``activity_logs``."""
    payload: dict[str, Any] = {}
    if before is not None:
        payload["before"] = sanitize_audit_payload(before)
    if after is not None:
        payload["after"] = sanitize_audit_payload(after)
    if metadata:
        payload["metadata"] = sanitize_audit_payload(metadata)

    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    if request is not None:
        cid = getattr(request.state, "correlation_id", None)
        if cid:
            payload["correlation_id"] = cid
        if request.client:
            ip_address = request.client.host
        user_agent = (request.headers.get("user-agent") or "")[:256] or None

    entry = ActivityLog(
        user_id=user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=json.dumps(payload, default=str),
        ip_address=ip_address,
        user_agent=user_agent,
        created_at=utcnow(),
    )
    session.add(entry)
    if commit:
        await session.commit()
    return entry


__all__ = ["record_audit", "sanitize_audit_payload"]
