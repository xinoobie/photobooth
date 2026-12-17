"""Phase 12 tests: Cross-module E2E integration, security audit matrix, recovery matrix, and performance baselines."""

from __future__ import annotations

import hashlib
import io
import sqlite3
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from starlette.testclient import TestClient

from api import delivery as delivery_api
from api.audit import _session as audit_session
from api.audit_logger import sanitize_audit_payload
from api.main import _session as main_session, app
from app_core.boundaries import TRACKED_LEGACY_EXCEPTIONS, check_boundaries
from camera_engine.backends import MockBackend
from camera_engine.manager import CameraManager, is_production_environment
from image_processing_engine import EditSpec, ImageProcessingPipeline
from payment_engine.providers import MidtransSandboxProvider, XenditSandboxProvider
from photo_session_engine import (
    CaptureWorkflow,
    PhotoSession,
    SessionRecoveryStore,
    WorkflowState,
    build_entitlement_snapshot,
)
from printing_engine import (
    PrintHistoryStore,
    PrintJob,
    PrintManager,
    PrintQuotaExceededError,
    PrintStatus,
)
from printing_engine.printer_backend import PrinterBackend
from qr_engine import QRManager
from qr_engine.store import DeliveryStore
from storage_engine.backup import BackupManager

SRC_ROOT = Path(__file__).resolve().parent.parent / "src"


class _FastPrinterBackend(PrinterBackend):
    name = "phase12-fast-printer"

    def connect(self) -> bool:
        return True

    def disconnect(self) -> bool:
        return True

    def print(self, job: PrintJob) -> bool:
        time.sleep(0.01)
        return True

    def cancel(self) -> bool:
        return True

    def get_status(self) -> dict:
        return {"name": self.name, "online": True}


def _make_sample_image(width: int = 800, height: int = 600) -> Image.Image:
    y, x = np.mgrid[0:height, 0:width]
    r = np.clip((x * 255) // max(1, width - 1), 0, 255).astype(np.uint8)
    g = np.clip((y * 255) // max(1, height - 1), 0, 255).astype(np.uint8)
    b = np.full((height, width), 150, dtype=np.uint8)
    return Image.fromarray(np.stack([r, g, b], axis=-1), mode="RGB")


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def _seed_session_and_pending_txn(
    db_path: Path,
    *,
    package_id: int,
    session_pk: int,
    session_str: str,
    order_ref: str,
    amount: float,
) -> None:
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
            (session_pk, session_pk, package_id, amount, order_ref),
        )
        con.commit()
    finally:
        con.close()


class TestCrossModuleEndToEnd:
    def test_full_commercial_journey_package_to_print_and_audit(
        self, test_db: Path, tmp_path: Path, monkeypatch
    ):
        monkeypatch.setenv("PAYMENT_TEST_MODE", "1")

        store = DeliveryStore(db_path=str(tmp_path / "e2e_delivery.db"))
        qr = QRManager(store=store)
        monkeypatch.setattr(delivery_api, "_store", store)
        monkeypatch.setattr(delivery_api, "_qr", qr)
        if main_session in app.dependency_overrides:
            monkeypatch.setitem(
                app.dependency_overrides,
                audit_session,
                app.dependency_overrides[main_session],
            )

        with TestClient(app) as client:
            admin_token = _login(client, "admin", "admin123")
            headers = {"Authorization": f"Bearer {admin_token}"}

            # 1. Admin creates package with explicit commercial policy
            pkg_resp = client.post(
                "/api/packages",
                headers=headers,
                json={
                    "name": "Phase12 Studio Bundle",
                    "description": "E2E Commercial Test",
                    "photo_count": 2,
                    "retake_limit": 1,
                    "duration_seconds": 300,
                    "print_quota": 2,
                    "allowed_filters": ["soft_flash_beauty"],
                    "allowed_frames": ["korean_strip"],
                    "allowed_effects": ["film_grain"],
                    "gallery_entitled": True,
                    "price": 45000,
                    "is_active": True,
                },
            )
            assert pkg_resp.status_code == 200, pkg_resp.text
            pkg_id = pkg_resp.json()["id"]

            # 2. Seed waiting session & pending transaction, then settle via webhook
            session_str = "S-P12-E2E-1"
            order_ref = "SIM-P12-E2E-1"
            _seed_session_and_pending_txn(
                test_db,
                package_id=pkg_id,
                session_pk=1201,
                session_str=session_str,
                order_ref=order_ref,
                amount=45000.0,
            )

            start_r = client.post(
                "/api/payment/1201/start",
                headers=headers,
                json={"method": "qris", "currency": "IDR"},
            )
            assert start_r.status_code == 200, start_r.text

            ver_r = client.post(
                "/api/payment/1201/verify",
                headers=headers,
                json={"amount_received": 45000.0},
            )
            assert ver_r.status_code == 200, ver_r.text
            assert ver_r.json()["entitled"] is True

            # 3. Verify immutable entitlement created
            ent_resp = client.get(f"/api/entitlements/{session_str}", headers=headers)
            assert ent_resp.status_code == 200, ent_resp.text
            ent_data = ent_resp.json()
            assert ent_data["capture_quota"] == 2
            assert ent_data["retake_quota"] == 1
            assert ent_data["print_quota"] == 2

            # 4. Mutate package afterward and prove entitlement remains immutable
            mut = client.put(
                f"/api/packages/{pkg_id}",
                headers=headers,
                json={
                    "name": "Phase12 Studio Bundle",
                    "photo_count": 1,
                    "retake_limit": 0,
                    "print_quota": 0,
                    "price": 99000,
                },
            )
            assert mut.status_code == 200, mut.text
            ent_after = client.get(
                f"/api/entitlements/{session_str}", headers=headers
            ).json()
            assert ent_after["capture_quota"] == 2
            assert ent_after["retake_quota"] == 1
            assert ent_after["print_quota"] == 2

            # 5. Run CaptureWorkflow bound to the immutable snapshot
            snapshot = build_entitlement_snapshot(
                entitlement_id=ent_after["entitlement_id"],
                session_id=session_str,
                transaction_id=ent_after["transaction_id"],
                package={
                    "id": ent_after["package_id"],
                    "name": ent_after["package_snapshot"]["name"],
                    "price": ent_after["package_snapshot"]["price"],
                    "photo_count": int(ent_after["capture_quota"]),
                    "retake_limit": int(ent_after["retake_quota"]),
                    "duration_seconds": int(ent_after["duration_seconds"]),
                    "print_quota": int(ent_after["print_quota"]),
                    "allowed_filters": list(ent_after.get("filters_allowed") or ent_after.get("allowed_filters") or []),
                    "allowed_frames": list(ent_after.get("frames_allowed") or ent_after.get("allowed_frames") or []),
                    "allowed_effects": list(ent_after.get("effects_allowed") or ent_after.get("allowed_effects") or []),
                    "gallery_entitled": bool(ent_after.get("gallery_entitled", True)),
                },
                amount_paid=float(
                    ent_after.get("paid_amount", ent_after["package_snapshot"]["price"])
                ),
                gallery_expires_at=ent_after.get("gallery_expires_at"),
            )

            orig_1 = tmp_path / "originals" / "shot_1.png"
            orig_2 = tmp_path / "originals" / "shot_2.png"
            orig_1.parent.mkdir(parents=True, exist_ok=True)
            _make_sample_image(640, 480).save(orig_1, format="PNG")
            _make_sample_image(640, 480).save(orig_2, format="PNG")
            orig_1_sha = hashlib.sha256(orig_1.read_bytes()).hexdigest()

            recovery_store = SessionRecoveryStore(tmp_path / "recovery")
            sess = PhotoSession(
                session_id=session_str,
                user_id="1",
                package=dict(snapshot.package_snapshot),
                layout="2x6",
                frame="korean_strip",
                filter="soft_flash_beauty",
            )
            wf = CaptureWorkflow(
                sess,
                snapshot,
                countdown_seconds=1,
                recovery_store=recovery_store,
            )
            wf.prepare()
            wf.start_countdown()
            wf.tick_countdown(1)
            wf.complete_capture(str(orig_1))
            wf.tick_countdown(1)
            wf.complete_capture(str(orig_2))
            assert wf.state == WorkflowState.REVIEW
            wf.request_retake(0)
            wf.start_countdown()
            wf.tick_countdown(1)
            wf.complete_capture(str(orig_1))
            assert wf.complete() == WorkflowState.COMPLETED
            assert len(wf.session.photos) == 2

            # 6. Process through canonical pipeline (original stays byte-identical)
            pipeline = ImageProcessingPipeline(prefer_gpu=False)
            final_1 = tmp_path / "processed" / "final_1.png"
            spec = EditSpec(filter_name="Soft Flash Beauty", filter_intensity=0.8)
            pipeline.render_final(orig_1, final_1, spec)
            assert hashlib.sha256(orig_1.read_bytes()).hexdigest() == orig_1_sha
            assert final_1.exists()

            # 7. Create opaque signed gallery and verify original vs preview delivery
            gal = qr.create_gallery(
                session_id=session_str,
                creator_id="1",
                title="Phase 12 E2E Gallery",
                photo_paths=[str(final_1)],
                days_to_expire=7,
            )
            signed_url = qr.generate_signed_gallery_url(gal.gallery_id)
            assert str(tmp_path) not in signed_url
            token = signed_url.split("token=")[-1]

            dl_orig = client.get(
                f"/api/gallery/{gal.gallery_id}/download/0?token={token}&variant=original"
            )
            dl_prev = client.get(
                f"/api/gallery/{gal.gallery_id}/download/0?token={token}&variant=preview"
            )
            assert dl_orig.status_code == 200
            assert dl_prev.status_code == 200
            assert dl_orig.headers.get("X-Delivery-Variant") == "original"
            assert dl_prev.headers.get("X-Delivery-Variant") == "preview"

            # 8. Print under quota enforcement (2 allowed, 3rd rejected)
            history = PrintHistoryStore(db_path=str(tmp_path / "print_e2e.db"))
            pm = PrintManager(
                backend=_FastPrinterBackend(),
                history=history,
            )
            try:
                job = pm.add_job(
                    session_str,
                    str(final_1),
                    quantity=2,
                    print_quota=snapshot.print_quota,
                )
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    row = history.get(job.job_id)
                    if row and row["status"] == PrintStatus.COMPLETED:
                        break
                    time.sleep(0.02)
                assert history.get(job.job_id)["status"] == PrintStatus.COMPLETED

                with pytest.raises(PrintQuotaExceededError):
                    pm.add_job(
                        session_str,
                        str(final_1),
                        quantity=1,
                        print_quota=snapshot.print_quota,
                    )
            finally:
                pm.stop()

            # 9. Audit trail recorded package create/update with correlation IDs
            audit_resp = client.get("/api/audit-logs?limit=50", headers=headers)
            assert audit_resp.status_code == 200, audit_resp.text
            actions = [entry["action"] for entry in audit_resp.json()]
            assert "package.created" in actions
            assert "package.updated" in actions


class TestSecurityMatrix:
    def test_architecture_boundaries_have_zero_violations_or_exceptions(self):
        assert TRACKED_LEGACY_EXCEPTIONS == frozenset()
        assert check_boundaries(SRC_ROOT) == []

    def test_backup_label_traversal_and_zip_slip_blocked(self, test_db: Path, tmp_path: Path):
        data_dir = tmp_path / "data"
        backup_dir = tmp_path / "backups"
        data_dir.mkdir(parents=True, exist_ok=True)
        bm = BackupManager(backup_dir=str(backup_dir), data_dir=str(data_dir))

        # Direct traversal label rejected
        with pytest.raises(ValueError):
            bm.create_backup(label="../escape", include_photos=False)
        with pytest.raises(ValueError):
            bm.create_backup(label="dir/sub", include_photos=False)

        # Malicious Zip-Slip archive rejected before extraction
        evil_zip = backup_dir / "backup-20261217-000000-evil.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../../pwned.txt", "escaped")
        with pytest.raises(ValueError, match="Unsafe archive entry"):
            bm.restore_backup(evil_zip.name)
        assert not (tmp_path / "pwned.txt").exists()

        # API also translates invalid backup label to 400
        with TestClient(app) as client:
            token = _login(client, "admin", "admin123")
            resp = client.post(
                "/api/backup",
                headers={"Authorization": f"Bearer {token}"},
                json={"label": "../evil", "include_photos": False},
            )
            assert resp.status_code == 400

    def test_unauthenticated_and_revoked_tokens_denied_and_rbac_isolated(self, test_db: Path):
        with TestClient(app) as client:
            # Unauthenticated sweep on critical endpoints
            for method, path in (
                ("GET", "/api/sessions"),
                ("GET", "/api/users"),
                ("GET", "/api/audit-logs"),
                ("GET", "/api/backups"),
                ("GET", "/api/creative/frames"),
            ):
                r = client.request(method, path)
                assert r.status_code == 401, f"{method} {path} returned {r.status_code}"

            # Admin creates a staff user and logs them in
            admin_token = _login(client, "admin", "admin123")
            admin_h = {"Authorization": f"Bearer {admin_token}"}
            client.post(
                "/api/users",
                headers=admin_h,
                json={
                    "username": "p12_staff",
                    "password": "StaffPassword123!",
                    "role": "staff",
                },
            )
            staff_token = _login(client, "p12_staff", "StaffPassword123!")
            staff_h = {"Authorization": f"Bearer {staff_token}"}

            # Staff can read sessions, denied admin & creative writes
            assert client.get("/api/sessions", headers=staff_h).status_code == 200
            assert client.get("/api/users", headers=staff_h).status_code == 403
            assert client.get("/api/audit-logs", headers=staff_h).status_code == 403
            assert client.post(
                "/api/backup",
                headers=staff_h,
                json={"label": "nope", "include_photos": False},
            ).status_code == 403

            # Logout immediately revokes token
            assert client.post("/api/auth/logout", headers=staff_h).status_code == 200
            assert client.get("/api/sessions", headers=staff_h).status_code == 401

    def test_production_blocks_mock_camera_and_providers_reject_forged_webhooks(
        self, monkeypatch
    ):
        monkeypatch.setenv("APP_ENV", "production")
        assert is_production_environment() is True
        mgr = CameraManager()
        mgr.register_backend(MockBackend())
        assert mgr._backends == []
        assert mgr.get_health()["connected"] is False
        assert mgr.connect_best(allow_mock=True) is None
        assert mgr.is_camera_connected() is False

        # Unconfigured payment providers fail closed on signatures
        monkeypatch.delenv("MIDTRANS_SERVER_KEY", raising=False)
        monkeypatch.delenv("XENDIT_WEBHOOK_TOKEN", raising=False)
        assert MidtransSandboxProvider().verify_signature(b"{}", "forged") is False
        assert XenditSandboxProvider().verify_signature(b"{}", "forged") is False

        # Configured providers still reject invalid signatures
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-secret-123")
        monkeypatch.setenv("XENDIT_WEBHOOK_TOKEN", "xnd-webhook-token-123")
        assert (
            MidtransSandboxProvider().verify_signature(
                b'{"order_id":"O1","status_code":"200","gross_amount":"10000.00"}',
                "deadbeef",
            )
            is False
        )
        assert (
            XenditSandboxProvider().verify_signature(b'{"id":"x1"}', "wrong-token")
            is False
        )

    def test_secret_redaction_strips_sensitive_fields(self):
        payload = {
            "username": "admin",
            "password": "super-secret-password",
            "nested": {
                "api_key": "live-key-999",
                "access_token": "tok-abc",
                "safe_field": "visible",
            },
        }
        redacted = sanitize_audit_payload(payload)
        assert redacted["username"] == "admin"
        assert redacted["password"] == "[REDACTED]"
        assert redacted["nested"]["api_key"] == "[REDACTED]"
        assert redacted["nested"]["access_token"] == "[REDACTED]"
        assert redacted["nested"]["safe_field"] == "visible"


class TestRecoveryMatrix:
    def test_sqlite_and_photo_backup_restore_recovers_after_data_loss(self, tmp_path: Path):
        data_dir = tmp_path / "live_data"
        backup_dir = tmp_path / "backups"
        photos_dir = data_dir / "photos" / "S-REC-1"
        photos_dir.mkdir(parents=True, exist_ok=True)

        # Seed SQLite DB + customer photo
        db_file = data_dir / "xinoobie.db"
        con = sqlite3.connect(str(db_file))
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, label TEXT)")
            con.execute("INSERT INTO records (id, label) VALUES (1, 'golden-state')")
            con.commit()
        finally:
            con.close()

        photo_file = photos_dir / "capture_1.png"
        _make_sample_image(120, 90).save(photo_file, format="PNG")
        expected_photo_sha = hashlib.sha256(photo_file.read_bytes()).hexdigest()

        bm = BackupManager(backup_dir=str(backup_dir), data_dir=str(data_dir))
        info = bm.create_backup(label="pre_incident", include_photos=True)
        assert len(info["sha256"]) == 64

        # Simulate incident: corrupt/delete row and remove customer photo
        con = sqlite3.connect(str(db_file))
        try:
            con.execute("DELETE FROM records")
            con.execute("INSERT INTO records (id, label) VALUES (99, 'corrupted')")
            con.commit()
        finally:
            con.close()
        photo_file.unlink()
        assert not photo_file.exists()

        # Recover from backup
        restored = bm.restore_backup(info["name"])
        assert "xinoobie.db" in restored["restored"]
        assert "photos" in restored["restored"]

        con = sqlite3.connect(str(db_file))
        try:
            rows = con.execute("SELECT id, label FROM records ORDER BY id").fetchall()
        finally:
            con.close()
        assert rows == [(1, "golden-state")]
        assert photo_file.exists()
        assert hashlib.sha256(photo_file.read_bytes()).hexdigest() == expected_photo_sha

    def test_capture_workflow_recovers_mid_session_after_crash(self, tmp_path: Path):
        snapshot = build_entitlement_snapshot(
            entitlement_id="ENT-REC-1",
            session_id="S-REC-CAP",
            transaction_id=77,
            package={
                "id": 1,
                "name": "Recovery Pkg",
                "price": 30000.0,
                "photo_count": 2,
                "retake_limit": 1,
                "duration_seconds": 300,
                "print_quota": 1,
            },
            amount_paid=30000.0,
        )
        store = SessionRecoveryStore(tmp_path / "wf_recovery")
        sess = PhotoSession(
            session_id="S-REC-CAP",
            user_id="1",
            package=dict(snapshot.package_snapshot),
            layout="2x6",
            frame="classic",
            filter="soft_flash_beauty",
        )
        wf1 = CaptureWorkflow(
            sess,
            snapshot,
            countdown_seconds=1,
            recovery_store=store,
        )
        wf1.prepare()
        wf1.start_countdown()
        wf1.tick_countdown(1)
        wf1.complete_capture(str(tmp_path / "p1.png"))
        # Simulate abrupt crash before shot 2
        del wf1

        wf2 = store.load("S-REC-CAP")
        assert wf2 is not None
        assert wf2.state == WorkflowState.RECOVERED
        assert [p.file_path for p in wf2.session.photos] == [str(tmp_path / "p1.png")]
        assert wf2.remaining_captures == 1
        assert wf2.resume_recovered() == WorkflowState.READY
        wf2.start_countdown()
        wf2.tick_countdown(1)
        wf2.complete_capture(str(tmp_path / "p2.png"))
        assert wf2.state == WorkflowState.REVIEW
        assert wf2.complete() == WorkflowState.COMPLETED

    def test_print_manager_recovers_interrupted_job_on_restart(self, tmp_path: Path):
        img = tmp_path / "print_recover.png"
        _make_sample_image(120, 120).save(img, format="PNG")
        history = PrintHistoryStore(db_path=str(tmp_path / "print_rec.db"))

        # Simulate a job stuck in PRINTING when the app crashed
        crashed_job = PrintJob(
            job_id="JOB-CRASH-P12",
            photo_path=str(img),
            session_id="S-PRINT-REC",
            quantity=1,
            status=PrintStatus.PRINTING,
            attempts=1,
            max_attempts=3,
        )
        history.record(crashed_job)

        pm = PrintManager(
            backend=_FastPrinterBackend(),
            history=history,
        )
        try:
            recovered = pm.recover_unfinished_jobs()
            assert "JOB-CRASH-P12" in {j.job_id for j in recovered}
            deadline = time.time() + 5.0
            while time.time() < deadline:
                row = history.get("JOB-CRASH-P12")
                if row and row["status"] == PrintStatus.COMPLETED:
                    break
                time.sleep(0.02)
            assert history.get("JOB-CRASH-P12")["status"] == PrintStatus.COMPLETED
        finally:
            pm.stop()


class TestPerformanceBaselines:
    def test_api_health_and_image_pipeline_and_preview_within_budgets(
        self, test_db: Path, tmp_path: Path, monkeypatch
    ):
        # 1. API /api/health latency over 10 sequential requests
        with TestClient(app) as client:
            health_ms: list[float] = []
            for _ in range(10):
                t0 = time.perf_counter()
                r = client.get("/api/health")
                health_ms.append((time.perf_counter() - t0) * 1000.0)
                assert r.status_code == 200
            p95_health = sorted(health_ms)[int(len(health_ms) * 0.95) - 1]
            assert p95_health < 250.0, f"/api/health p95 too slow: {p95_health:.2f}ms"

            # 2. Gallery preview downscale (1600x1200 -> <=640px JPEG) latency
            store = DeliveryStore(db_path=str(tmp_path / "perf_delivery.db"))
            qr = QRManager(store=store)
            monkeypatch.setattr(delivery_api, "_store", store)
            monkeypatch.setattr(delivery_api, "_qr", qr)

            hi_res = tmp_path / "hi_res.png"
            _make_sample_image(1600, 1200).save(hi_res, format="PNG")
            gal = qr.create_gallery(
                session_id="S-PERF-1",
                creator_id="1",
                title="Perf",
                photo_paths=[str(hi_res)],
                days_to_expire=1,
            )
            token = qr.generate_signed_gallery_url(gal.gallery_id).split("token=")[-1]

            t0 = time.perf_counter()
            prev_resp = client.get(
                f"/api/gallery/{gal.gallery_id}/download/0?token={token}&variant=preview"
            )
            preview_ms = (time.perf_counter() - t0) * 1000.0
            assert prev_resp.status_code == 200
            img = Image.open(io.BytesIO(prev_resp.content))
            assert max(img.size) <= 640
            assert preview_ms < 1000.0, f"Preview endpoint too slow: {preview_ms:.2f}ms"

        # 3. Canonical CPU pipeline render on Full HD (1920x1080)
        fhd = _make_sample_image(1920, 1080)
        pipe = ImageProcessingPipeline(prefer_gpu=False)
        spec = EditSpec(filter_name="Soft Flash Beauty", filter_intensity=0.8)
        t0 = time.perf_counter()
        out = pipe.render_preview(fhd, spec)
        pipeline_ms = (time.perf_counter() - t0) * 1000.0
        assert out.size == (1920, 1080)
        assert pipeline_ms < 3000.0, f"Full HD Soft Flash Beauty too slow: {pipeline_ms:.2f}ms"
