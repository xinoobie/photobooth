"""Domain payment lifecycle transitions and server-side entitlement issuance.

Extracted out of ``api.payment`` into ``payment_engine`` so domain reconciliation
services never depend on the FastAPI API layer.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app_core.logging_config import get_logger
from database.models import Session as DBSession, Transaction as DBTransaction
from payment_engine.providers import PaymentEvent
from photo_session_engine.entitlement import build_entitlement_snapshot

logger = get_logger("xinoobie.payment_engine.lifecycle")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _load_session_row(session_id: int, session: AsyncSession) -> DBSession:
    result = await session.execute(
        select(DBSession)
        .where(DBSession.id == session_id)
        .options(selectinload(DBSession.package))
    )
    row = result.scalars().first()
    if row is None:
        raise LookupError(f"Session {session_id} not found")
    return row


async def grant_entitlement(
    txn: DBTransaction,
    session_row: DBSession,
    session: AsyncSession,
    commit: bool = True,
) -> str:
    """Grant the immutable entitlement for a settled payment (idempotent)."""
    existing = await session.execute(
        text("SELECT entitlement_id FROM entitlements WHERE session_id = :sid"),
        {"sid": session_row.session_id},
    )
    existing_row = existing.first()
    if existing_row is not None:
        session_row.status = "ready"
        if commit:
            await session.commit()
        return str(existing_row[0])

    package = txn.package
    entitlement_id = f"ENT-{txn.method_reference or 'unknown'}"
    snapshot = build_entitlement_snapshot(
        entitlement_id=entitlement_id,
        session_id=session_row.session_id,
        transaction_id=txn.id,
        package=package,
        package_id=txn.package_id,
        amount_paid=txn.amount,
        created_at=_utcnow(),
    )
    await session.execute(
        text(
            "INSERT OR IGNORE INTO entitlements "
            "(entitlement_id, session_id, transaction_id, package_id, "
            "package_snapshot, capture_quota, retake_quota, duration_seconds, "
            "print_quota, filters, frames, effects, gallery_entitled, "
            "gallery_expires_at, revoked, created_at) "
            "VALUES (:eid, :sid, :tid, :pid, :ps, :cq, :rq, :ds, :pq, :f, "
            ":fr, :e, :ge, :gex, :r, :ca)"
        ),
        {
            "eid": snapshot.entitlement_id,
            "sid": snapshot.session_id,
            "tid": snapshot.transaction_id,
            "pid": snapshot.package_id,
            "ps": json.dumps(dict(snapshot.package_snapshot)),
            "cq": snapshot.capture_quota,
            "rq": snapshot.retake_quota,
            "ds": snapshot.duration_seconds,
            "pq": snapshot.print_quota,
            "f": json.dumps(list(snapshot.allowed_filters)),
            "fr": json.dumps(list(snapshot.allowed_frames)),
            "e": json.dumps(list(snapshot.allowed_effects)),
            "ge": 1 if snapshot.gallery_entitled else 0,
            "gex": snapshot.gallery_expires_at,
            "r": 1 if snapshot.revoked else 0,
            "ca": snapshot.created_at,
        },
    )
    session_row.capture_quota = snapshot.capture_quota
    session_row.retake_quota = snapshot.retake_quota
    session_row.duration_seconds = snapshot.duration_seconds
    session_row.print_quota = snapshot.print_quota
    session_row.status = "ready"
    if commit:
        await session.commit()
    logger.info(
        "Entitlement %s granted for session %s (amount %.2f)",
        entitlement_id,
        session_row.session_id,
        txn.amount,
    )
    return entitlement_id


def note_late_payment(txn: DBTransaction) -> None:
    """Mark a closed transaction with a late-payment exception note."""
    marker = "late_payment_exception"
    current = getattr(txn, "notes", None) or ""
    txn.notes = (current + ";" if current else "") + marker


async def apply_success_event(
    txn: Optional[DBTransaction],
    session: AsyncSession,
    event: PaymentEvent,
    commit: bool = True,
) -> None:
    """Transition PENDING -> PAID and grant immutable entitlement."""
    if txn is None:
        return
    if txn.status != "pending":
        note_late_payment(txn)
        logger.warning(
            "Late payment ignored: payment.success for closed transaction %s "
            "(status=%s, order_ref=%s)",
            txn.id,
            txn.status,
            event.order_ref,
        )
        if commit:
            await session.commit()
        return
    txn.status = "paid"
    txn.paid_at = datetime.now(timezone.utc)
    if commit:
        await session.commit()
    await grant_entitlement(
        txn,
        await _load_session_row(txn.session_id, session),
        session,
        commit=commit,
    )


async def apply_expired_event(
    txn: Optional[DBTransaction],
    session: AsyncSession,
    event: PaymentEvent,
    commit: bool = True,
) -> None:
    """Transition PENDING -> EXPIRED; closed payments only receive late note."""
    if txn is None:
        return
    if txn.status == "pending":
        txn.status = "expired"
        txn.paid_at = None
        if commit:
            await session.commit()
        logger.info(
            "Payment %s marked EXPIRED (event=payment.expired, order_ref=%s)",
            txn.id,
            event.order_ref,
        )
    else:
        note_late_payment(txn)
        logger.warning(
            "Late payment event payment.expired for transaction %s "
            "(status=%s, order_ref=%s) - no state change",
            txn.id,
            txn.status,
            event.order_ref,
        )
        if commit:
            await session.commit()


async def apply_cancelled_event(
    txn: Optional[DBTransaction],
    session: AsyncSession,
    event: PaymentEvent,
    commit: bool = True,
) -> None:
    """Transition PENDING -> CANCELLED; closed payments only receive late note."""
    if txn is None:
        return
    if txn.status != "pending":
        note_late_payment(txn)
        logger.warning(
            "Late payment event payment.cancelled for transaction %s "
            "(status=%s, order_ref=%s) - no state change",
            txn.id,
            txn.status,
            event.order_ref,
        )
        if commit:
            await session.commit()
        return
    txn.status = "cancelled"
    txn.paid_at = None
    if commit:
        await session.commit()
    logger.info(
        "Payment %s marked CANCELLED (event=payment.cancelled, order_ref=%s)",
        txn.id,
        event.order_ref,
    )


async def apply_failed_event(
    txn: Optional[DBTransaction],
    session: AsyncSession,
    event: PaymentEvent,
    commit: bool = True,
) -> None:
    """Transition PENDING -> FAILED; closed payments only receive late note."""
    if txn is None:
        return
    if txn.status != "pending":
        note_late_payment(txn)
        logger.warning(
            "Late payment event payment.failed for transaction %s "
            "(status=%s, order_ref=%s) - no state change",
            txn.id,
            txn.status,
            event.order_ref,
        )
        if commit:
            await session.commit()
        return
    txn.status = "failed"
    txn.paid_at = None
    if commit:
        await session.commit()
    logger.info(
        "Payment %s marked FAILED (event=payment.failed, order_ref=%s)",
        txn.id,
        event.order_ref,
    )


__all__ = [
    "grant_entitlement",
    "note_late_payment",
    "apply_success_event",
    "apply_expired_event",
    "apply_cancelled_event",
    "apply_failed_event",
]
