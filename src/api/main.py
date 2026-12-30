"""API - FastAPI HTTP API for the application.

Backend for the admin dashboard: reads sessions, packages, transactions,
vouchers, hardware, storage and analytics from the SQLite database.

The app boots the async SQLite engine on startup and exposes endpoints that
every caller (dashboard, kiosk reporter, future mobile app) can reach.
"""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from sqlalchemy import func, inspect as sa_inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.exceptions import HTTPException as StarletteHTTPException

from app_core.config import Config
from database.database import get_db
from database.models import (
    Camera,
    DigitalGallery,
    Entitlement,
    Package,
    Printer,
    Session,
    Transaction,
    Voucher,
)
from photo_session_engine.entitlement import EntitlementError, EntitlementSnapshot
from api import schemas

config = Config.instance()
logger = logging.getLogger("xinoobie.api")

app = FastAPI(title="Xinoobie Photobooth API")

CORRELATION_HEADER = "X-Correlation-ID"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _correlation_id_for(request: Request) -> str:
    cid = getattr(request.state, "correlation_id", None)
    if cid:
        return cid
    incoming = (request.headers.get(CORRELATION_HEADER) or "").strip()
    cid = incoming[:64] if incoming else uuid.uuid4().hex
    request.state.correlation_id = cid
    return cid


@app.middleware("http")
async def correlation_id_middleware(request: Request, call_next):
    cid = _correlation_id_for(request)
    response = await call_next(request)
    response.headers[CORRELATION_HEADER] = cid
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    cid = _correlation_id_for(request)
    message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "error": {
                "code": f"http_{exc.status_code}",
                "message": message,
                "status": exc.status_code,
                "correlation_id": cid,
                "timestamp": _utc_now_iso(),
            },
        },
        headers={CORRELATION_HEADER: cid},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    cid = _correlation_id_for(request)
    return JSONResponse(
        status_code=422,
        content={
            "detail": exc.errors(),
            "error": {
                "code": "validation_error",
                "message": "Request validation failed",
                "status": 422,
                "correlation_id": cid,
                "timestamp": _utc_now_iso(),
            },
        },
        headers={CORRELATION_HEADER: cid},
    )

# Digital delivery routes (public gallery/download + admin upload queue).
from api.delivery import router as delivery_router  # noqa: E402
from api.auth import (  # noqa: E402
    router as auth_router,
    seed_auth,
    require_admin,
    require_operator,
)

app.include_router(auth_router)
app.include_router(delivery_router)

from api.system import router as system_router  # noqa: E402

app.include_router(system_router)

from api.printing import router as printing_router  # noqa: E402

app.include_router(printing_router)

from api.payment import router as payment_router  # noqa: E402

app.include_router(payment_router)

from api.payment_reconciliation_trigger import (  # noqa: E402
    router as reconciliation_trigger_router,
)

app.include_router(reconciliation_trigger_router)

from api.audit import record_audit, router as audit_router  # noqa: E402

app.include_router(audit_router)

from api.creative import router as creative_router  # noqa: E402

app.include_router(creative_router)


@asynccontextmanager
async def lifespan(app_: FastAPI):
    from database.database import Database

    db = Database(config.db_path)
    await db.init_db(create_tables=True)
    await seed_auth()
    logger.info("API DB initialised: %s", db.engine.url)
    try:
        yield
    finally:
        await db.close()


app.router.lifespan_context = lifespan


# ── dependency: one async session per request ───────────────────────────────

async def _session() -> AsyncIterator[AsyncSession]:
    # Database.get_session() is an async generator, not a context manager.
    async for session in get_db().get_session():
        yield session


# ── serializers ─────────────────────────────────────────────────────────────

def _serialize_session(row) -> dict:
    data = {
        "id": row.id,
        "session_id": row.session_id,
        "user_id": row.user_id,
        "package_id": row.package_id,
        "language": row.language,
        "booth_id": row.booth_id,
        "branch_id": row.branch_id,
        "status": row.status,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        "capture_quota": getattr(row, "capture_quota", 0) or 0,
        "retake_quota": getattr(row, "retake_quota", 0) or 0,
        "print_quota": getattr(row, "print_quota", 0) or 0,
        "total_photos": row.total_photos,
        "total_prints": row.total_prints,
        "total_revenue": row.total_revenue,
        "gallery": None,
    }
    state = sa_inspect(row, raiseerr=False)
    gallery = (
        None
        if (state is not None and "gallery" in state.unloaded)
        else getattr(row, "gallery", None)
    )
    if gallery is not None:
        data["gallery"] = {
            "gallery_id": gallery.gallery_id,
            "qr_code_path": gallery.qr_code_path,
            "expires_at": gallery.expires_at.isoformat() if gallery.expires_at else None,
            "is_active": gallery.is_active,
            "photo_paths": list(gallery.photo_paths),
        }
    return data


# ── routes ──────────────────────────────────────────────────────────────────

@app.get("/api/health", response_model=schemas.HealthResponse)
async def health_check():
    """Health check: confirms the DB engine is up."""
    return schemas.HealthResponse(
        status="ok",
        database="connected",
        timestamp=_utc_now_iso(),
    )


# ── sessions ────────────────────────────────────────────────────────────────

@app.get("/api/sessions", dependencies=[Depends(require_operator)])
async def list_sessions(
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    from database.models import Session

    stmt = select(Session).options(selectinload(Session.gallery))
    if status:
        stmt = stmt.where(Session.status == status)
    stmt = stmt.order_by(Session.started_at.desc()).offset(offset).limit(limit)
    result = await session.execute(stmt)
    return [_serialize_session(r) for r in result.scalars().all()]


@app.get("/api/sessions/{session_id}", dependencies=[Depends(require_operator)])
async def get_session(
    session_id: str, session: AsyncSession = Depends(_session)
):
    from database.models import Session

    result = await session.execute(
        select(Session)
        .options(selectinload(Session.gallery))
        .where(Session.session_id == session_id)
    )
    session_row = result.scalars().first()
    if session_row is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return _serialize_session(session_row)


@app.post("/api/sessions", dependencies=[Depends(require_operator)])
async def create_session(
    payload: schemas.SessionCreate, session: AsyncSession = Depends(_session)
):
    from database.models import Session

    existing = await session.execute(
        select(Session).where(Session.session_id == payload.session_id)
    )
    if existing.scalars().first() is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Session '{payload.session_id}' already exists",
        )

    db_session = Session(
        session_id=payload.session_id,
        user_id=payload.user_id,
        package_id=payload.package_id,
        language=payload.language,
        status="active",
    )
    session.add(db_session)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=400,
            detail="Invalid session foreign-key reference (user or package not found)",
        ) from exc
    await session.refresh(db_session)
    return _serialize_session(db_session)


# ── packages ────────────────────────────────────────────────────────────────

@app.get("/api/public/packages")
async def list_public_packages(
    session: AsyncSession = Depends(_session),
):
    """Read-only enabled package catalog for the customer kiosk UI."""
    from database.models import Package

    result = await session.execute(
        select(Package).where(Package.is_enabled).order_by(Package.id)
    )
    rows = result.scalars().all()
    return [
        {
            "id": p.id,
            "name": p.name,
            "description": p.description,
            "photo_count": p.photo_count,
            "price": float(p.price or 0),
            "retake_limit": p.retake_limit,
            "print_quota": p.print_quota,
            "category": p.category,
        }
        for p in rows
    ]


@app.get("/api/packages", dependencies=[Depends(require_operator)])
async def list_packages(
    enabled_only: bool = True,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    from database.models import Package

    stmt = select(Package)
    if enabled_only:
        stmt = stmt.where(Package.is_enabled)
    result = await session.execute(
        stmt.order_by(Package.id).offset(offset).limit(limit)
    )
    return [p for p in result.scalars().all()]


@app.post("/api/packages")
async def create_package(
    payload: schemas.PackageCreate,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    package = Package(
        name=payload.name,
        description=payload.description,
        photo_count=payload.photo_count,
        price=payload.price,
        retake_limit=payload.retake_limit,
        duration_seconds=payload.duration_seconds,
        print_quota=payload.print_quota,
        allowed_filters=json.dumps(payload.allowed_filters),
        allowed_frames=json.dumps(payload.allowed_frames),
        allowed_effects=json.dumps(payload.allowed_effects),
        gallery_entitled=payload.gallery_entitled,
        is_enabled=payload.is_enabled,
        category=payload.category,
    )
    session.add(package)
    await session.flush()
    await record_audit(
        session,
        action="package.created",
        user_id=actor["id"],
        target_type="package",
        target_id=package.id,
        after=payload.model_dump(),
        request=request,
    )
    await session.commit()
    await session.refresh(package)
    return package


@app.put("/api/packages/{package_id}")
async def update_package(
    package_id: int,
    payload: schemas.PackageUpdate,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(Package).where(Package.id == package_id)
    )
    package = result.scalars().first()
    if package is None:
        raise HTTPException(status_code=404, detail="Package not found")

    changes = payload.model_dump(exclude_unset=True)
    before = {k: getattr(package, k, None) for k in changes}
    for key, value in changes.items():
        if key in ("allowed_filters", "allowed_frames", "allowed_effects") and isinstance(
            value, list
        ):
            setattr(package, key, json.dumps(value))
        else:
            setattr(package, key, value)
    await record_audit(
        session,
        action="package.updated",
        user_id=actor["id"],
        target_type="package",
        target_id=package.id,
        before=before,
        after=changes,
        request=request,
    )
    await session.commit()
    await session.refresh(package)
    return package


@app.delete("/api/packages/{package_id}")
async def delete_package(
    package_id: int,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(Package).where(Package.id == package_id)
    )
    package = result.scalars().first()
    if package is None:
        raise HTTPException(status_code=404, detail="Package not found")
    before = {"id": package.id, "name": package.name, "price": package.price}
    await session.delete(package)
    await record_audit(
        session,
        action="package.deleted",
        user_id=actor["id"],
        target_type="package",
        target_id=package_id,
        before=before,
        request=request,
    )
    await session.commit()
    return {"ok": True}


# ── entitlements (read-only + server-side policy enforcement) ──────────────

async def _load_entitlement_snapshot(
    session_ref: str, session: AsyncSession
) -> EntitlementSnapshot:
    """Resolve an immutable entitlement by string session_id or numeric id."""
    row = (
        await session.execute(
            select(Entitlement).where(Entitlement.session_id == session_ref)
        )
    ).scalars().first()
    if row is None and session_ref.isdigit():
        sess_row = (
            await session.execute(
                select(Session).where(Session.id == int(session_ref))
            )
        ).scalars().first()
        if sess_row is not None:
            row = (
                await session.execute(
                    select(Entitlement).where(
                        Entitlement.session_id == sess_row.session_id
                    )
                )
            ).scalars().first()
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"No entitlement found for session '{session_ref}'"
        )
    return EntitlementSnapshot.from_dict(
        {
            "entitlement_id": row.entitlement_id,
            "session_id": row.session_id,
            "transaction_id": row.transaction_id,
            "package_id": row.package_id,
            "package_snapshot": row.package_snapshot,
            "capture_quota": row.capture_quota,
            "retake_quota": row.retake_quota,
            "duration_seconds": row.duration_seconds,
            "print_quota": row.print_quota,
            "filters": row.filters,
            "frames": row.frames,
            "effects": row.effects,
            "gallery_entitled": bool(row.gallery_entitled),
            "gallery_expires_at": row.gallery_expires_at,
            "revoked": bool(row.revoked),
            "created_at": row.created_at,
        }
    )


@app.get(
    "/api/entitlements/{session_id}",
    response_model=schemas.EntitlementResponse,
    dependencies=[Depends(require_operator)],
)
async def get_entitlement(
    session_id: str, session: AsyncSession = Depends(_session)
):
    """Read-only lookup of a session's immutable entitlement snapshot."""
    snapshot = await _load_entitlement_snapshot(session_id, session)
    return snapshot.to_dict()


@app.post(
    "/api/entitlements/{session_id}/authorize",
    response_model=schemas.EntitlementAuthorizeResponse,
    dependencies=[Depends(require_operator)],
)
async def authorize_entitlement_action(
    session_id: str,
    payload: schemas.EntitlementAuthorizeRequest,
    session: AsyncSession = Depends(_session),
):
    """Evaluate a capture/retake/print/creative/gallery action against the immutable entitlement."""
    snapshot = await _load_entitlement_snapshot(session_id, session)
    try:
        if payload.action == "capture":
            snapshot.assert_can_capture(
                payload.current_count, elapsed_seconds=payload.elapsed_seconds
            )
        elif payload.action == "retake":
            snapshot.assert_can_retake(
                payload.current_count, elapsed_seconds=payload.elapsed_seconds
            )
        elif payload.action == "print":
            snapshot.assert_can_print(payload.current_count, quantity=payload.quantity)
        elif payload.action == "filter":
            snapshot.assert_filter_allowed(payload.key or "")
        elif payload.action == "frame":
            snapshot.assert_frame_allowed(payload.key or "")
        elif payload.action == "effect":
            snapshot.assert_effect_allowed(payload.key or "")
        elif payload.action == "gallery":
            snapshot.assert_gallery_allowed()
    except EntitlementError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    return schemas.EntitlementAuthorizeResponse(
        allowed=True,
        entitlement_id=snapshot.entitlement_id,
        action=payload.action,
    )


# ── transactions ────────────────────────────────────────────────────────────

def _serialize_transaction(row) -> dict:
    package = getattr(row, "package", None)
    return {
        "id": row.id,
        "session_id": row.session_id,
        "package_name": package.name if package is not None else "",
        "amount": row.amount,
        "currency": getattr(row, "currency", "IDR") or "IDR",
        "payment_method": row.payment_method,
        "method_reference": row.method_reference,
        "provider_id": getattr(row, "provider_id", None),
        "status": row.status,
        "voucher_code": row.voucher_code,
        "discount_amount": getattr(row, "discount_amount", 0.0) or 0.0,
        "refunded_amount": row.refunded_amount,
        "notes": row.notes,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@app.get("/api/transactions", dependencies=[Depends(require_operator)])
async def list_transactions(
    payment_method: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    stmt = select(Transaction).options(selectinload(Transaction.package))
    if payment_method:
        stmt = stmt.where(Transaction.payment_method == payment_method)
    if status:
        stmt = stmt.where(Transaction.status == status)
    result = await session.execute(
        stmt.order_by(Transaction.created_at.desc()).offset(offset).limit(limit)
    )
    return [_serialize_transaction(t) for t in result.scalars().all()]


@app.get("/api/sessions/{session_id}/transactions", dependencies=[Depends(require_operator)])
async def list_session_transactions(
    session_id: int,
    status: Optional[str] = None,
    session: AsyncSession = Depends(_session),
):
    stmt = (
        select(Transaction)
        .options(selectinload(Transaction.package))
        .where(Transaction.session_id == session_id)
    )
    if status:
        stmt = stmt.where(Transaction.status == status)
    result = await session.execute(
        stmt.order_by(Transaction.created_at.desc())
    )
    return [_serialize_transaction(t) for t in result.scalars().all()]


@app.post("/api/transactions/{transaction_id}/verify")
async def verify_transaction(
    transaction_id: int,
    amount_received: float,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(Transaction)
        .options(selectinload(Transaction.package))
        .where(Transaction.id == transaction_id)
    )
    txn = result.scalars().first()
    if txn is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if txn.status == "completed":
        return {"ok": True, "status": "completed"}

    if amount_received >= txn.amount:
        before = {"status": txn.status}
        txn.status = "completed"
        await record_audit(
            session,
            action="transaction.verified",
            user_id=actor["id"],
            target_type="transaction",
            target_id=txn.id,
            before=before,
            after={"status": "completed", "amount_received": amount_received},
            request=request,
        )
        await session.commit()
        await session.refresh(txn)
    return _serialize_transaction(txn)


@app.post("/api/transactions/{transaction_id}/refund")
async def refund_transaction(
    transaction_id: int,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(Transaction)
        .options(selectinload(Transaction.package))
        .where(Transaction.id == transaction_id)
    )
    txn = result.scalars().first()
    if txn is None:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if txn.status == "completed":
        before = {"status": txn.status}
        txn.status = "refunded"
        await record_audit(
            session,
            action="transaction.refunded",
            user_id=actor["id"],
            target_type="transaction",
            target_id=txn.id,
            before=before,
            after={"status": "refunded"},
            request=request,
        )
        await session.commit()
        await session.refresh(txn)
    return _serialize_transaction(txn)


# ── vouchers ────────────────────────────────────────────────────────────────

@app.get("/api/vouchers", dependencies=[Depends(require_operator)])
async def list_vouchers(
    active_only: bool = True,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    from database.models import Voucher

    stmt = select(Voucher)
    if active_only:
        stmt = stmt.where(Voucher.is_active)
    result = await session.execute(
        stmt.order_by(Voucher.created_at.desc()).offset(offset).limit(limit)
    )
    return [v for v in result.scalars().all()]


@app.post("/api/vouchers")
async def create_voucher(
    payload: schemas.VoucherCreate,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    code = payload.code.upper()
    existing = await session.execute(select(Voucher).where(Voucher.code == code))
    if existing.scalars().first() is not None:
        raise HTTPException(status_code=409, detail=f"Voucher code '{code}' already exists")

    voucher = Voucher(
        code=code,
        discount_type=payload.discount_type,
        value=payload.value,
        description=payload.description,
        is_active=payload.is_active,
        max_uses=payload.max_uses,
    )
    session.add(voucher)
    await session.flush()
    await record_audit(
        session,
        action="voucher.created",
        user_id=actor["id"],
        target_type="voucher",
        target_id=voucher.id,
        after={"code": code, "discount_type": payload.discount_type, "value": payload.value},
        request=request,
    )
    await session.commit()
    await session.refresh(voucher)
    return voucher


@app.put("/api/vouchers/{voucher_id}")
async def update_voucher(
    voucher_id: int,
    payload: schemas.VoucherUpdate,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(Voucher).where(Voucher.id == voucher_id)
    )
    voucher = result.scalars().first()
    if voucher is None:
        raise HTTPException(status_code=404, detail="Voucher not found")

    changes = payload.model_dump(exclude_unset=True)
    before = {k: getattr(voucher, k, None) for k in changes}
    for key, value in changes.items():
        setattr(voucher, key, value)
    await record_audit(
        session,
        action="voucher.updated",
        user_id=actor["id"],
        target_type="voucher",
        target_id=voucher.id,
        before=before,
        after=changes,
        request=request,
    )
    await session.commit()
    await session.refresh(voucher)
    return voucher


# ── hardware ────────────────────────────────────────────────────────────────

@app.get("/api/hardware/cameras", dependencies=[Depends(require_operator)])
async def list_cameras(session: AsyncSession = Depends(_session)):
    result = await session.execute(select(Camera).where(Camera.is_enabled))
    return [c for c in result.scalars().all()]


@app.get("/api/hardware/printers", dependencies=[Depends(require_operator)])
async def list_printers(session: AsyncSession = Depends(_session)):
    result = await session.execute(select(Printer).where(Printer.is_enabled))
    return [p for p in result.scalars().all()]


# ── storage ─────────────────────────────────────────────────────────────────

@app.get("/api/storage", dependencies=[Depends(require_operator)])
async def storage_usage(session: AsyncSession = Depends(_session)):
    from database.models import DigitalGallery, Session, Transaction

    total_sessions = await session.scalar(select(func.count(Session.id)))
    total_transactions = await session.scalar(
        select(func.count(Transaction.id))
    )
    total_galleries = await session.scalar(
        select(func.count(DigitalGallery.id))
    )
    return schemas.StorageUsage(
        session_count=total_sessions or 0,
        print_job_count=total_transactions or 0,
        gallery_count=total_galleries or 0,
    )


# ── analytics ───────────────────────────────────────────────────────────────

@app.get("/api/analytics", dependencies=[Depends(require_operator)])
async def analytics_report(session: AsyncSession = Depends(_session)):
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")

    daily = []
    stmt_daily = (
        select(Session.status, func.count(Session.id), func.sum(Session.total_revenue))
        .group_by(Session.status)
        .order_by(Session.started_at.desc())
    )
    result_daily = await session.execute(stmt_daily)
    for status, count, revenue in result_daily.all():
        daily.append(
            schemas.RevenuePoint(
                date=today, sessions=count or 0, revenue=revenue or 0.0
            )
        )

    popular = []
    result_popular = await session.execute(
        select(Package.id, Package.name, Package.price, func.count(Package.id))
        .join(Session, Session.package_id == Package.id)
        .group_by(Package.id)
        .order_by(func.count(Package.id).desc())
        .limit(5)
    )
    for pid, name, price, count in result_popular.all():
        popular.append(
            {"id": pid, "name": name, "price": price, "sessions": count}
        )

    total_sessions = await session.scalar(select(func.count(Session.id)))
    total_revenue = await session.scalar(
        select(func.sum(Session.total_revenue))
    )
    total_prints = await session.scalar(
        select(func.sum(Session.total_prints))
    )
    active_booths = await session.scalar(
        select(func.count(Session.id)).where(Session.status == "active")
    )

    return schemas.AnalyticsReport(
        daily=daily,
        popular=popular,
        total_sessions=total_sessions or 0,
        total_revenue=total_revenue or 0.0,
        total_prints=total_prints or 0,
        active_booths=active_booths or 0,
    )


# ── built React Admin Dashboard (SPA static hosting) ────────────────────────

def _resolve_admin_dist() -> Optional[Path]:
    from app_core.config import BASE_DIR

    candidates = [
        Path(__file__).resolve().parent.parent / "admin_dashboard" / "dist",
        BASE_DIR / "admin_dashboard" / "dist",
        BASE_DIR / "src" / "admin_dashboard" / "dist",
    ]
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


_ADMIN_DIST = _resolve_admin_dist()
if _ADMIN_DIST is not None and (_ADMIN_DIST / "assets").is_dir():
    app.mount(
        "/assets",
        StaticFiles(directory=str(_ADMIN_DIST / "assets")),
        name="admin-assets",
    )


@app.get("/", include_in_schema=False)
async def serve_admin_root():
    if _ADMIN_DIST is None:
        return JSONResponse(
            {
                "status": "ok",
                "message": "Admin Dashboard not built yet. Run: npm --prefix src/admin_dashboard run build",
            }
        )
    return FileResponse(str(_ADMIN_DIST / "index.html"))


@app.get("/{spa_path:path}", include_in_schema=False)
async def serve_admin_spa(spa_path: str):
    if spa_path.startswith(("api/", "g/")) or spa_path in ("api", "g"):
        raise HTTPException(status_code=404, detail="Not found")
    if _ADMIN_DIST is None:
        raise HTTPException(status_code=404, detail="Admin Dashboard not built")
    candidate = (_ADMIN_DIST / spa_path).resolve()
    if candidate.is_file() and candidate.is_relative_to(_ADMIN_DIST.resolve()):
        return FileResponse(str(candidate))
    return FileResponse(str(_ADMIN_DIST / "index.html"))
