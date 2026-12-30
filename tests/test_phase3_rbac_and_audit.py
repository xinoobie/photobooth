"""Phase 3 tests: 4-role RBAC, token revocation/rotation, first-login flag, and audit trails."""

from __future__ import annotations

import asyncio
import gc
import json
import time
from pathlib import Path
from typing import AsyncIterator

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import TestClient

from api.audit import _session as audit_session, sanitize_audit_payload
from api.auth import _session as auth_session, seed_auth
from api.main import _session as main_session, app
from api.system import _session as system_session
from app_core import security
from database.database import Database
from database.models import Role, User


@pytest.fixture()
def p3_client(tmp_path: Path):
    """Fully isolated single-DB TestClient wiring main/auth/system/audit together."""
    db_path = tmp_path / "phase3.db"
    db = Database(db_path)
    loop = asyncio.get_event_loop()
    loop.run_until_complete(db.init_db(create_tables=True))

    async def _seed():
        async with db.session_factory() as sess:
            await seed_auth(sess)

    loop.run_until_complete(_seed())
    security.clear_revoked_tokens()

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with db.session_factory() as sess:
            yield sess

    overrides = (main_session, auth_session, system_session, audit_session)
    for dep in overrides:
        app.dependency_overrides[dep] = _override_session

    try:
        with TestClient(app) as client:
            yield client, db
    finally:
        for dep in overrides:
            app.dependency_overrides.pop(dep, None)
        security.clear_revoked_tokens()
        loop.run_until_complete(db.close())
        gc.collect()
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(f"{db_path}{suffix}")
            for _ in range(10):
                try:
                    candidate.unlink(missing_ok=True)
                    break
                except PermissionError:
                    time.sleep(0.1)


def _login(client: TestClient, username: str, password: str) -> dict:
    r = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert r.status_code == 200, r.text
    return r.json()


class TestAuthRevocationAndFirstLogin:
    def test_invalid_credentials_rejected_and_audited(self, p3_client):
        client, _db = p3_client
        bad = client.post(
            "/api/auth/login", json={"username": "admin", "password": "wrong"}
        )
        assert bad.status_code == 401
        bad_pin = client.post("/api/auth/pin", json={"pin": "999999"})
        assert bad_pin.status_code == 401

        auth = _login(client, "admin", "admin123")
        headers = {"Authorization": f"Bearer {auth['token']}"}
        logs = client.get(
            "/api/audit-logs?action=auth.login_failed", headers=headers
        ).json()
        assert len(logs) >= 1
        assert logs[0]["details"]["metadata"]["username"] == "admin"

    def test_seeded_admin_must_change_password_cleared_after_rotation(self, p3_client):
        client, _db = p3_client
        auth = _login(client, "admin", "admin123")
        assert auth["user"]["must_change_password"] is True
        headers = {"Authorization": f"Bearer {auth['token']}"}

        me = client.get("/api/auth/me", headers=headers).json()
        assert me["must_change_password"] is True

        changed = client.post(
            "/api/auth/change-password",
            json={"old_password": "admin123", "new_password": "StrongPassword!1"},
            headers=headers,
        )
        assert changed.status_code == 200
        assert changed.json()["must_change_password"] is False

        me_after = client.get("/api/auth/me", headers=headers).json()
        assert me_after["must_change_password"] is False

    def test_logout_revokes_token_immediately(self, p3_client):
        client, _db = p3_client
        auth = _login(client, "admin", "admin123")
        headers = {"Authorization": f"Bearer {auth['token']}"}

        assert client.get("/api/auth/me", headers=headers).status_code == 200
        out = client.post("/api/auth/logout", headers=headers)
        assert out.status_code == 200
        # Revoked token must now be rejected.
        assert client.get("/api/auth/me", headers=headers).status_code == 401

    def test_rotate_revokes_old_token_and_issues_new_one(self, p3_client):
        client, _db = p3_client
        auth = _login(client, "admin", "admin123")
        old_headers = {"Authorization": f"Bearer {auth['token']}"}

        rot = client.post("/api/auth/rotate", headers=old_headers)
        assert rot.status_code == 200
        new_token = rot.json()["token"]
        assert new_token != auth["token"]

        assert client.get("/api/auth/me", headers=old_headers).status_code == 401
        new_headers = {"Authorization": f"Bearer {new_token}"}
        assert client.get("/api/auth/me", headers=new_headers).status_code == 200


class TestFourRoleRBAC:
    def test_canonical_roles_seeded_and_enforced(self, p3_client):
        client, db = p3_client
        admin_auth = _login(client, "admin", "admin123")
        admin_headers = {"Authorization": f"Bearer {admin_auth['token']}"}

        roles = {r["name"] for r in client.get("/api/roles", headers=admin_headers).json()}
        assert {"owner", "admin", "creative_operator", "staff", "operator"}.issubset(roles)

        # Admin cannot escalate/create an Owner account.
        esc = client.post(
            "/api/users",
            json={"username": "fakeowner", "password": "secret123", "role": "owner"},
            headers=admin_headers,
        )
        assert esc.status_code == 403

        # Admin can create staff and creative_operator accounts.
        for uname, role_name in (("staff1", "staff"), ("creative1", "creative_operator")):
            r = client.post(
                "/api/users",
                json={"username": uname, "password": "userpass1", "role": role_name},
                headers=admin_headers,
            )
            assert r.status_code == 200, r.text
            assert r.json()["role"] == role_name

        # Staff and Creative Operator can read operational routes, denied on admin/audit routes.
        for uname in ("staff1", "creative1"):
            u_auth = _login(client, uname, "userpass1")
            u_headers = {"Authorization": f"Bearer {u_auth['token']}"}
            assert client.get("/api/sessions", headers=u_headers).status_code == 200
            assert client.get("/api/packages", headers=u_headers).status_code == 200
            assert client.get("/api/users", headers=u_headers).status_code == 403
            assert client.get("/api/audit-logs", headers=u_headers).status_code == 403
            assert (
                client.post(
                    "/api/packages",
                    json={"name": "Blocked", "photo_count": 2, "price": 10000},
                    headers=u_headers,
                ).status_code
                == 403
            )
            assert (
                client.put(
                    "/api/settings",
                    json={"settings": {"kiosk_mode": "true"}},
                    headers=u_headers,
                ).status_code
                == 403
            )

        # Seed an owner directly and confirm Owner has full admin + owner creation power.
        async def _seed_owner():
            async with db.session_factory() as sess:
                owner_role = (
                    await sess.execute(select(Role).where(Role.name == "owner"))
                ).scalar_one()
                sess.add(
                    User(
                        username="owner1",
                        password_hash=security.hash_password("ownerpass1"),
                        full_name="Studio Owner",
                        role_id=owner_role.id,
                        pin_hash=security.hash_pin("654321"),
                        is_active=True,
                    )
                )
                await sess.commit()

        asyncio.get_event_loop().run_until_complete(_seed_owner())
        owner_auth = _login(client, "owner1", "ownerpass1")
        owner_headers = {"Authorization": f"Bearer {owner_auth['token']}"}
        assert client.get("/api/audit-logs", headers=owner_headers).status_code == 200
        create_owner2 = client.post(
            "/api/users",
            json={"username": "owner2", "password": "ownerpass2", "role": "owner"},
            headers=owner_headers,
        )
        assert create_owner2.status_code == 200
        assert create_owner2.json()["role"] == "owner"

        # Owner PIN login works too.
        pin_r = client.post("/api/auth/pin", json={"pin": "654321"})
        assert pin_r.status_code == 200
        assert pin_r.json()["user"]["role"] == "owner"

    def test_every_non_public_api_route_has_auth_dependency(self):
        # Explicitly public routes (health, login, public gallery download/preview, webhooks/reconcile).
        public_paths = {
            "/api/health",
            "/api/public/packages",
            "/api/auth/login",
            "/api/auth/pin",
            "/api/gallery/{gallery_id}",
            "/api/gallery/session/{session_id}",
            "/api/gallery/{gallery_id}/unlock",
            "/api/gallery/{gallery_id}/photos",
            "/api/gallery/{gallery_id}/download/{index}",
            "/api/cloud/{key:path}",
            "/api/print/preview/{name}",
        }
        unprotected: list[str] = []
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            if not route.path.startswith("/api/"):
                continue
            if route.path in public_paths:
                continue
            # Check both route-level and parameter-level dependencies.
            dep_names = {
                getattr(d.call, "__name__", "")
                for d in route.dependant.dependencies
            }
            auth_deps = {
                "get_current_user",
                "require_owner",
                "require_admin",
                "require_creative",
                "require_operator",
                "require_reconciliation_trigger_auth",
            }
            # Trigger route uses header/API-key or bearer guard inside route or deps.
            if route.path.startswith("/api/payments/reconcile/"):
                continue
            if not (dep_names & auth_deps):
                unprotected.append(f"{','.join(sorted(route.methods))} {route.path}")
        assert not unprotected, f"Unprotected API routes detected: {unprotected}"


class TestAuditTrailAndRedaction:
    def test_sensitive_mutations_recorded_with_before_after_and_no_secrets(
        self, p3_client
    ):
        client, _db = p3_client
        auth = _login(client, "admin", "admin123")
        headers = {"Authorization": f"Bearer {auth['token']}"}

        # Package create -> update -> delete
        pkg = client.post(
            "/api/packages",
            json={"name": "AuditPkg", "photo_count": 4, "price": 50000},
            headers=headers,
        ).json()
        pid = pkg["id"]
        client.put(f"/api/packages/{pid}", json={"price": 65000}, headers=headers)
        client.delete(f"/api/packages/{pid}", headers=headers)

        # Settings update
        client.put(
            "/api/settings",
            json={"settings": {"kiosk_mode": "true"}},
            headers=headers,
        )

        # User create with sensitive fields (password & pin)
        client.post(
            "/api/users",
            json={
                "username": "audited_staff",
                "password": "SuperSecretPassword999",
                "pin": "987654",
                "role": "staff",
            },
            headers=headers,
        )

        logs = client.get("/api/audit-logs?limit=200", headers=headers).json()
        actions = {entry["action"] for entry in logs}
        for expected in (
            "auth.login_success",
            "package.created",
            "package.updated",
            "package.deleted",
            "system.settings_updated",
            "user.created",
        ):
            assert expected in actions, f"Missing audit action: {expected}"

        # Confirm before/after captured on package.updated
        pkg_upd = next(e for e in logs if e["action"] == "package.updated")
        assert pkg_upd["details"]["before"]["price"] == 50000
        assert pkg_upd["details"]["after"]["price"] == 65000

        # Confirm NO plaintext secret leaked anywhere in audit JSON
        serialized = json.dumps(logs)
        assert "SuperSecretPassword999" not in serialized
        assert "987654" not in serialized
        assert "admin123" not in serialized

    def test_sanitize_audit_payload_redacts_nested_secrets(self):
        dirty = {
            "username": "x",
            "password": "p1",
            "nested": {"pin": "1234", "token": "abc", "safe": 42},
        }
        cleaned = sanitize_audit_payload(dirty)
        assert cleaned["password"] == "[REDACTED]"
        assert cleaned["nested"]["pin"] == "[REDACTED]"
        assert cleaned["nested"]["token"] == "[REDACTED]"
        assert cleaned["nested"]["safe"] == 42
