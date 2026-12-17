"""Authentication, 4-role RBAC, token rotation/revocation, and audit trails.

- Password + PIN login (PBKDF2 hashes, never plaintext).
- Signed, expiring bearer tokens with persistent revocation on logout/rotation.
- RBAC roles: ``owner``, ``admin`` (administrator), ``creative_operator``,
  ``staff`` (plus legacy ``operator`` alias).
- First-login credential-rotation flag (``must_change_password``) on the seeded
  administrator account, cleared when password is changed.
"""

from __future__ import annotations

from typing import AsyncIterator, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.audit_logger import record_audit
from app_core import security
from app_core.logging_config import get_logger
from database.database import get_db
from database.models import Role, User

logger = get_logger("xinoobie.api.auth")
router = APIRouter()

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin123"  # documented; change on first login
DEFAULT_ADMIN_PIN = "123456"


async def _session() -> AsyncIterator[AsyncSession]:
    async for session in get_db().get_session():
        yield session


# ── seeding ─────────────────────────────────────────────────────────────────

async def seed_auth(session: Optional[AsyncSession] = None) -> None:
    """Create canonical RBAC roles + default admin user if absent (idempotent)."""

    async def _seed_with(sess: AsyncSession) -> None:
        for name, desc, can_manage in security.CANONICAL_ROLE_DEFS:
            existing = await sess.execute(select(Role).where(Role.name == name))
            if existing.scalars().first() is None:
                sess.add(Role(name=name, description=desc, can_manage=can_manage))
        await sess.commit()

        admin_role = (
            await sess.execute(select(Role).where(Role.name == "admin"))
        ).scalars().first()
        existing_admin = await sess.execute(
            select(User).where(User.username == DEFAULT_ADMIN_USERNAME)
        )
        if existing_admin.scalars().first() is None:
            sess.add(
                User(
                    username=DEFAULT_ADMIN_USERNAME,
                    password_hash=security.hash_password(DEFAULT_ADMIN_PASSWORD),
                    full_name="Administrator",
                    role_id=admin_role.id,
                    pin_hash=security.hash_pin(DEFAULT_ADMIN_PIN),
                    is_active=True,
                    must_change_password=True,
                )
            )
            await sess.commit()
            logger.info(
                "Seeded default admin user '%s' (change password on first login!)",
                DEFAULT_ADMIN_USERNAME,
            )

    if session is not None:
        await _seed_with(session)
        return

    async for sess in get_db().get_session():
        await _seed_with(sess)
        break


# ── request models ──────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str


class PinRequest(BaseModel):
    pin: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class UserCreate(BaseModel):
    username: str
    password: str
    full_name: str = ""
    role: str = "staff"
    pin: Optional[str] = None
    must_change_password: bool = False


class UserUpdate(BaseModel):
    full_name: Optional[str] = None
    role: Optional[str] = None
    is_active: Optional[bool] = None
    pin: Optional[str] = None
    password: Optional[str] = None
    must_change_password: Optional[bool] = None


# ── auth dependencies ───────────────────────────────────────────────────────

def _extract_bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return authorization.split(" ", 1)[1].strip()


async def get_current_user(
    authorization: Optional[str] = Header(None),
    session: AsyncSession = Depends(_session),
) -> dict:
    token = _extract_bearer(authorization)
    claims = security.verify_auth_token(token)
    if claims is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    user_id, _role = claims
    result = await session.execute(
        select(User).options(selectinload(User.role)).where(User.id == user_id)
    )
    user = result.scalars().first()
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or disabled")
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role.name if user.role else "operator",
        "can_manage": bool(user.role.can_manage) if user.role else False,
        "must_change_password": bool(getattr(user, "must_change_password", False)),
    }


async def require_owner(user: dict = Depends(get_current_user)) -> dict:
    if not security.role_has_access(user["role"], security.OWNER_ROLES):
        raise HTTPException(status_code=403, detail="Owner role required")
    return user


async def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if not security.role_has_access(user["role"], security.ADMIN_ROLES):
        raise HTTPException(status_code=403, detail="Admin role required")
    return user


async def require_creative(user: dict = Depends(get_current_user)) -> dict:
    if not security.role_has_access(user["role"], security.CREATIVE_ROLES):
        raise HTTPException(status_code=403, detail="Creative operator role required")
    return user


async def require_operator(user: dict = Depends(get_current_user)) -> dict:
    if not security.role_has_access(user["role"], security.OPERATOR_ROLES):
        raise HTTPException(status_code=403, detail="Operator role required")
    return user


def _user_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": user.role.name if user.role else "operator",
        "is_active": user.is_active,
        "must_change_password": bool(getattr(user, "must_change_password", False)),
    }


# ── endpoints ───────────────────────────────────────────────────────────────

@router.post("/api/auth/login")
async def login(
    payload: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(User)
        .options(selectinload(User.role))
        .where(User.username == payload.username)
    )
    user = result.scalars().first()
    if (
        user is None
        or not user.is_active
        or not security.verify_password(payload.password, user.password_hash)
    ):
        await record_audit(
            session,
            action="auth.login_failed",
            user_id=user.id if user is not None else None,
            target_type="user",
            target_id=user.id if user is not None else None,
            metadata={"username": payload.username},
            request=request,
            commit=True,
        )
        raise HTTPException(status_code=401, detail="Invalid credentials")

    role = user.role.name if user.role else "operator"
    token = security.issue_auth_token(user.id, role)
    await record_audit(
        session,
        action="auth.login_success",
        user_id=user.id,
        target_type="user",
        target_id=user.id,
        metadata={"role": role},
        request=request,
        commit=True,
    )
    return {"token": token, "user": _user_dict(user)}


@router.post("/api/auth/pin")
async def pin_login(
    payload: PinRequest,
    request: Request,
    session: AsyncSession = Depends(_session),
):
    """PIN-protected admin/owner access (kiosk). Matches any active admin/owner PIN."""
    result = await session.execute(
        select(User)
        .options(selectinload(User.role))
        .where(User.is_active == True)  # noqa: E712
    )
    for user in result.scalars().all():
        if (
            user.role
            and security.role_has_access(user.role.name, security.ADMIN_ROLES)
            and security.verify_pin(payload.pin, user.pin_hash)
        ):
            token = security.issue_auth_token(user.id, user.role.name)
            await record_audit(
                session,
                action="auth.pin_login_success",
                user_id=user.id,
                target_type="user",
                target_id=user.id,
                metadata={"role": user.role.name},
                request=request,
                commit=True,
            )
            return {"token": token, "user": _user_dict(user)}

    await record_audit(
        session,
        action="auth.pin_login_failed",
        target_type="auth",
        request=request,
        commit=True,
    )
    raise HTTPException(status_code=401, detail="Invalid PIN")


@router.post("/api/auth/logout")
async def logout(
    request: Request,
    authorization: Optional[str] = Header(None),
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(_session),
):
    token = _extract_bearer(authorization)
    security.revoke_auth_token(token)
    await record_audit(
        session,
        action="auth.logout",
        user_id=user["id"],
        target_type="user",
        target_id=user["id"],
        request=request,
        commit=True,
    )
    return {"ok": True}


@router.post("/api/auth/rotate")
async def rotate_session(
    request: Request,
    authorization: Optional[str] = Header(None),
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(_session),
):
    """Revoke the current bearer token and issue a fresh token."""
    old_token = _extract_bearer(authorization)
    security.revoke_auth_token(old_token)
    new_token = security.issue_auth_token(user["id"], user["role"])
    await record_audit(
        session,
        action="auth.token_rotated",
        user_id=user["id"],
        target_type="user",
        target_id=user["id"],
        request=request,
        commit=True,
    )
    return {"token": new_token, "user": user}


@router.get("/api/auth/me")
async def me(user: dict = Depends(get_current_user)):
    return user


@router.post("/api/auth/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(select(User).where(User.id == user["id"]))
    db_user = result.scalars().first()
    if not security.verify_password(payload.old_password, db_user.password_hash):
        raise HTTPException(status_code=401, detail="Old password incorrect")
    if len(payload.new_password) < 6:
        raise HTTPException(status_code=400, detail="Password too short (min 6)")
    before = {"must_change_password": bool(db_user.must_change_password)}
    db_user.password_hash = security.hash_password(payload.new_password)
    db_user.must_change_password = False
    await record_audit(
        session,
        action="auth.password_changed",
        user_id=db_user.id,
        target_type="user",
        target_id=db_user.id,
        before=before,
        after={"must_change_password": False},
        request=request,
    )
    await session.commit()
    return {"ok": True, "must_change_password": False}


@router.get("/api/roles")
async def list_roles(
    _: dict = Depends(require_operator),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(select(Role).order_by(Role.id))
    return [
        {
            "id": r.id,
            "name": r.name,
            "description": r.description,
            "can_manage": bool(r.can_manage),
        }
        for r in result.scalars().all()
    ]


@router.get("/api/users")
async def list_users(
    _: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(User).options(selectinload(User.role)).order_by(User.id)
    )
    return [_user_dict(u) for u in result.scalars().all()]


@router.post("/api/users")
async def create_user(
    payload: UserCreate,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    existing = await session.execute(
        select(User).where(User.username == payload.username)
    )
    if existing.scalars().first() is not None:
        raise HTTPException(status_code=409, detail="Username already exists")
    role = (
        await session.execute(select(Role).where(Role.name == payload.role))
    ).scalars().first()
    if role is None:
        raise HTTPException(status_code=400, detail="Unknown role")
    # Only an Owner can create another Owner account.
    if role.name == "owner" and not security.role_has_access(
        actor["role"], security.OWNER_ROLES
    ):
        raise HTTPException(
            status_code=403, detail="Only an owner may assign the owner role"
        )
    user = User(
        username=payload.username,
        password_hash=security.hash_password(payload.password),
        full_name=payload.full_name or payload.username,
        role_id=role.id,
        pin_hash=security.hash_pin(payload.pin) if payload.pin else "",
        is_active=True,
        must_change_password=payload.must_change_password,
    )
    session.add(user)
    await session.flush()
    created_snapshot = {
        "username": user.username,
        "full_name": user.full_name,
        "role": role.name,
        "is_active": user.is_active,
    }
    await record_audit(
        session,
        action="user.created",
        user_id=actor["id"],
        target_type="user",
        target_id=user.id,
        after=created_snapshot,
        request=request,
    )
    await session.commit()
    await session.refresh(user)
    await session.execute(
        select(User).options(selectinload(User.role)).where(User.id == user.id)
    )
    return _user_dict(user)


@router.put("/api/users/{user_id}")
async def update_user(
    user_id: int,
    payload: UserUpdate,
    request: Request,
    actor: dict = Depends(require_admin),
    session: AsyncSession = Depends(_session),
):
    result = await session.execute(
        select(User).options(selectinload(User.role)).where(User.id == user_id)
    )
    user = result.scalars().first()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    before = _user_dict(user)
    if payload.full_name is not None:
        user.full_name = payload.full_name
    if payload.is_active is not None:
        user.is_active = payload.is_active
    if payload.password:
        user.password_hash = security.hash_password(payload.password)
    if payload.pin is not None:
        user.pin_hash = security.hash_pin(payload.pin) if payload.pin else ""
    if payload.must_change_password is not None:
        user.must_change_password = payload.must_change_password
    if payload.role:
        role = (
            await session.execute(select(Role).where(Role.name == payload.role))
        ).scalars().first()
        if role is None:
            raise HTTPException(status_code=400, detail="Unknown role")
        if role.name == "owner" and not security.role_has_access(
            actor["role"], security.OWNER_ROLES
        ):
            raise HTTPException(
                status_code=403, detail="Only an owner may assign the owner role"
            )
        user.role_id = role.id
        user.role = role

    after = _user_dict(user)
    await record_audit(
        session,
        action="user.updated",
        user_id=actor["id"],
        target_type="user",
        target_id=user.id,
        before=before,
        after=after,
        request=request,
    )
    await session.commit()
    await session.refresh(user)
    return _user_dict(user)
