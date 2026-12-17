"""Phase 4 tests: Package policies, immutable entitlement snapshots, and rule enforcement."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from api.main import app
from app_core.boundaries import TRACKED_LEGACY_EXCEPTIONS
from photo_session_engine import (
    EntitlementError,
    EntitlementSnapshot,
    PhotoSession,
    build_entitlement_snapshot,
)


@pytest.fixture()
def authed_client(test_db):
    with TestClient(app) as c:
        r = c.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        assert r.status_code == 200, r.text
        c.headers["Authorization"] = f"Bearer {r.json()['token']}"
        yield c, test_db


def _seed_custom_session_and_txn(db_path, package_id: int, session_pk: int, session_str: str, amount: float):
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(
            "INSERT INTO sessions "
            "(id, session_id, user_id, package_id, language, status, started_at, "
            "total_photos, total_prints, total_revenue) "
            "VALUES (?, ?, 1, ?, 'id', 'waiting_payment', '2026-12-17T00:00:00Z', 0, 0, ?)",
            (session_pk, session_str, package_id, amount),
        )
        con.execute(
            "INSERT INTO transactions "
            "(id, session_id, user_id, package_id, amount, currency, payment_method, "
            "method_reference, status, refunded_amount, created_at, updated_at) "
            "VALUES (?, ?, 1, ?, ?, 'IDR', 'qris', ?, 'pending', 0, "
            "'2026-12-17T00:00:00Z', '2026-12-17T00:00:00Z')",
            (session_pk, session_pk, package_id, amount, f"SIM-P4-{session_pk}"),
        )
        con.commit()
    finally:
        con.close()


class TestDomainEntitlementPolicy:
    def test_snapshot_is_frozen_and_enforces_all_eight_rules(self):
        snap = build_entitlement_snapshot(
            entitlement_id="ENT-DOM-1",
            session_id="S-DOM-1",
            transaction_id=42,
            package={
                "id": 7,
                "name": "Korean Studio Pro",
                "price": 55000,
                "photo_count": 2,
                "retake_limit": 1,
                "duration_seconds": 300,
                "print_quota": 2,
                "allowed_filters": ["soft_flash_beauty", "bw"],
                "allowed_frames": ["korean_strip"],
                "allowed_effects": ["film_grain"],
                "gallery_entitled": True,
            },
            amount_paid=55000,
            gallery_expires_at=(
                datetime.now(timezone.utc) + timedelta(days=7)
            ).isoformat(),
        )

        # Dataclass immutability
        with pytest.raises(Exception):
            snap.capture_quota = 999  # type: ignore[misc]

        sess = PhotoSession(
            session_id="S-DOM-1",
            user_id="1",
            package={},
            layout="2x6",
            frame="korean_strip",
            filter="soft_flash_beauty",
        )
        sess.bind_entitlement(snap)

        # Re-binding a different entitlement must fail.
        other = build_entitlement_snapshot(
            entitlement_id="ENT-OTHER",
            session_id="S-DOM-1",
            transaction_id=99,
            package={"id": 8, "name": "Other", "price": 1000, "photo_count": 1},
            amount_paid=1000,
        )
        with pytest.raises(EntitlementError) as exc_info:
            sess.bind_entitlement(other)
        assert exc_info.value.code == "ENTITLEMENT_ALREADY_BOUND"

        # 1. Capture quota (2 allowed, 3rd blocked)
        sess.add_photo("/tmp/p1.jpg", elapsed_seconds=10)
        sess.add_photo("/tmp/p2.jpg", elapsed_seconds=20)
        with pytest.raises(EntitlementError) as e_cap:
            sess.add_photo("/tmp/p3.jpg", elapsed_seconds=30)
        assert e_cap.value.code == "CAPTURE_QUOTA_EXCEEDED"

        # 2. Retake quota (1 allowed, 2nd blocked)
        assert sess.record_retake(elapsed_seconds=40) == 1
        with pytest.raises(EntitlementError) as e_ret:
            sess.record_retake(elapsed_seconds=50)
        assert e_ret.value.code == "RETAKE_QUOTA_EXCEEDED"

        # 3. Duration expiry
        with pytest.raises(EntitlementError) as e_dur:
            snap.assert_can_capture(0, elapsed_seconds=301)
        assert e_dur.value.code == "SESSION_DURATION_EXPIRED"

        # 4. Print quota (2 allowed total)
        assert sess.record_print(1) == 1
        assert sess.record_print(1) == 2
        with pytest.raises(EntitlementError) as e_prt:
            sess.record_print(1)
        assert e_prt.value.code == "PRINT_QUOTA_EXCEEDED"

        # 5. Filter rules
        sess.validate_creative_choice(filter_key="soft_flash_beauty")
        sess.validate_creative_choice(filter_key="none")
        with pytest.raises(EntitlementError) as e_flt:
            sess.validate_creative_choice(filter_key="pro_cinematic")
        assert e_flt.value.code == "FILTER_NOT_ALLOWED"

        # 6. Frame rules
        sess.validate_creative_choice(frame_key="korean_strip")
        with pytest.raises(EntitlementError) as e_frm:
            sess.validate_creative_choice(frame_key="vip_gold")
        assert e_frm.value.code == "FRAME_NOT_ALLOWED"

        # 7. Effect rules
        sess.validate_creative_choice(effect_key="film_grain")
        with pytest.raises(EntitlementError) as e_eff:
            sess.validate_creative_choice(effect_key="hologram")
        assert e_eff.value.code == "EFFECT_NOT_ALLOWED"

        # 8. Gallery entitlement & expiry
        sess.validate_gallery_access()
        with pytest.raises(EntitlementError) as e_gal:
            sess.validate_gallery_access(
                now=datetime.now(timezone.utc) + timedelta(days=30)
            )
        assert e_gal.value.code == "GALLERY_EXPIRED"

        # Revoked entitlement blocks everything
        revoked = EntitlementSnapshot.from_dict({**snap.to_dict(), "revoked": True})
        with pytest.raises(EntitlementError) as e_rev:
            revoked.assert_can_capture(0)
        assert e_rev.value.code == "ENTITLEMENT_REVOKED"


class TestAPIEntitlementSnapshotAndImmutability:
    def test_payment_grants_single_immutable_snapshot_unaffected_by_package_edits(
        self, authed_client
    ):
        client, db_path = authed_client

        # 1. Admin creates a package with rich entitlement policies.
        pkg_r = client.post(
            "/api/packages",
            json={
                "name": "Phase4 Premium",
                "photo_count": 3,
                "price": 45000,
                "retake_limit": 2,
                "duration_seconds": 600,
                "print_quota": 2,
                "allowed_filters": ["soft_flash_beauty", "warm_film"],
                "allowed_frames": ["polaroid_white"],
                "allowed_effects": ["soft_glow"],
                "gallery_entitled": True,
            },
        )
        assert pkg_r.status_code == 200, pkg_r.text
        pkg_id = pkg_r.json()["id"]

        # 2. Seed session + pending transaction for this package, start & verify payment.
        _seed_custom_session_and_txn(db_path, pkg_id, 950, "S-P4-950", 45000.0)
        start_r = client.post(
            "/api/payment/950/start", json={"method": "qris", "currency": "IDR"}
        )
        assert start_r.status_code == 200, start_r.text

        v1 = client.post("/api/payment/950/verify", json={"amount_received": 45000})
        assert v1.status_code == 200, v1.text
        assert v1.json()["entitled"] is True

        # Re-verify + reconcile must NEVER create a second entitlement.
        v2 = client.post("/api/payment/950/verify", json={"amount_received": 45000})
        assert v2.status_code == 200
        rec = client.post("/api/payment/950/reconcile")
        assert rec.status_code == 200

        con = sqlite3.connect(str(db_path))
        count = con.execute(
            "SELECT COUNT(*) FROM entitlements WHERE session_id = 'S-P4-950'"
        ).fetchone()[0]
        con.close()
        assert count == 1

        # 3. Admin drastically modifies the package AFTER purchase.
        upd = client.put(
            f"/api/packages/{pkg_id}",
            json={
                "name": "Phase4 Downgraded",
                "price": 99000,
                "photo_count": 1,
                "retake_limit": 0,
                "duration_seconds": 60,
                "print_quota": 0,
                "allowed_filters": ["bw_only"],
                "allowed_frames": [],
                "allowed_effects": [],
                "gallery_entitled": False,
            },
        )
        assert upd.status_code == 200, upd.text

        # 4. Entitlement lookup by string session_id AND numeric id must match original snapshot.
        ent_by_str = client.get("/api/entitlements/S-P4-950")
        assert ent_by_str.status_code == 200, ent_by_str.text
        ent_by_num = client.get("/api/entitlements/950")
        assert ent_by_num.status_code == 200
        ent = ent_by_str.json()
        assert ent == ent_by_num.json()

        assert ent["transaction_id"] == 950
        assert ent["package_id"] == pkg_id
        assert ent["package_snapshot"]["name"] == "Phase4 Premium"
        assert ent["package_snapshot"]["price"] == 45000
        assert ent["capture_quota"] == 3
        assert ent["retake_quota"] == 2
        assert ent["duration_seconds"] == 600
        assert ent["print_quota"] == 2
        assert ent["filters"] == ["soft_flash_beauty", "warm_film"]
        assert ent["frames"] == ["polaroid_white"]
        assert ent["effects"] == ["soft_glow"]
        assert ent["gallery_entitled"] is True

        # 5. Server-side authorization enforces the immutable snapshot rules.
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "capture", "current_count": 2, "elapsed_seconds": 120},
            ).status_code
            == 200
        )
        cap_deny = client.post(
            "/api/entitlements/S-P4-950/authorize",
            json={"action": "capture", "current_count": 3, "elapsed_seconds": 120},
        )
        assert cap_deny.status_code == 403
        assert cap_deny.json()["detail"]["code"] == "CAPTURE_QUOTA_EXCEEDED"

        dur_deny = client.post(
            "/api/entitlements/S-P4-950/authorize",
            json={"action": "retake", "current_count": 0, "elapsed_seconds": 601},
        )
        assert dur_deny.status_code == 403
        assert dur_deny.json()["detail"]["code"] == "SESSION_DURATION_EXPIRED"

        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "print", "current_count": 1, "quantity": 1},
            ).status_code
            == 200
        )
        prt_deny = client.post(
            "/api/entitlements/S-P4-950/authorize",
            json={"action": "print", "current_count": 1, "quantity": 2},
        )
        assert prt_deny.status_code == 403
        assert prt_deny.json()["detail"]["code"] == "PRINT_QUOTA_EXCEEDED"

        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "filter", "key": "warm_film"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "filter", "key": "bw_only"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "frame", "key": "polaroid_white"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "frame", "key": "unlisted"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "effect", "key": "soft_glow"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "effect", "key": "neon"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/entitlements/S-P4-950/authorize",
                json={"action": "gallery"},
            ).status_code
            == 200
        )

    def test_no_direct_client_entitlement_mint_endpoint(self, authed_client):
        client, _db_path = authed_client
        r = client.post("/api/entitlements/S-FAKE", json={"capture_quota": 99})
        assert r.status_code in (404, 405)

    def test_package_screen_decoupled_from_database_boundary(self):
        assert (
            "customer_interface/screens/package_screen.py",
            "database",
        ) not in TRACKED_LEGACY_EXCEPTIONS
