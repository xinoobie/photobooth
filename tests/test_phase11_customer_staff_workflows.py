"""Phase 11 tests: Customer/staff shared rules, RBAC staff controls, and Windows kiosk resolutions."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from app_core import security  # noqa: E402
from customer_interface.main_window import MainApplicationWindow  # noqa: E402
from customer_interface.staff_controls import (  # noqa: E402
    OperatingMode,
    StaffAssistController,
    StaffAuthorizationError,
)
from photo_session_engine import (  # noqa: E402
    CaptureWorkflow,
    EntitlementError,
    EntitlementSnapshot,
    PhotoSession,
    WorkflowState,
    build_entitlement_snapshot,
)
from printing_engine import PrintHistoryStore, PrintManager, PrintStatus  # noqa: E402
from printing_engine.printer_backend import PrinterBackend  # noqa: E402


class _FailingThenWorkingPrinter(PrinterBackend):
    name = "staff-retry-printer"

    def __init__(self) -> None:
        self.should_fail = True

    def connect(self) -> bool:
        return True

    def disconnect(self) -> bool:
        return True

    def print(self, job) -> bool:
        if self.should_fail:
            job.mark_failed("out of paper")
            return False
        job.progress = 100.0
        return True

    def cancel(self) -> bool:
        return True

    def get_status(self) -> dict:
        return {"name": self.name}


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_review_workflow():
    ent = build_entitlement_snapshot(
        entitlement_id="ENT-P11",
        session_id="S-P11",
        transaction_id=11,
        package={"id": 1, "name": "Standard", "price": 35000, "photo_count": 1, "retake_limit": 1},
        amount_paid=35000,
    )
    sess = PhotoSession(
        session_id="S-P11",
        user_id="1",
        package=dict(ent.package_snapshot),
        layout="2x6",
        frame="default",
        filter="soft_flash_beauty",
    )
    wf = CaptureWorkflow(sess, ent, countdown_seconds=1)
    wf.prepare()
    wf.start_countdown()
    wf.tick_countdown(1)
    wf.complete_capture("/tmp/p11_shot1.jpg")
    assert wf.state == WorkflowState.REVIEW
    return wf, ent


class TestSharedRulesAndStaffRBAC:
    def test_customer_and_staff_share_entitlement_authorization(self):
        security.clear_revoked_tokens()
        ctrl = StaffAssistController()
        staff_token = security.issue_auth_token(2, "staff")
        ctrl.authenticate_token(staff_token)

        # Neither mode can proceed without a verified, active entitlement
        with pytest.raises(EntitlementError) as e_none:
            ctrl.assert_session_authorized(None)
        assert e_none.value.code == "ENTITLEMENT_REQUIRED"

        wf, ent = _make_review_workflow()
        revoked = EntitlementSnapshot.from_dict({**ent.to_dict(), "revoked": True})
        with pytest.raises(EntitlementError) as e_rev:
            ctrl.assert_session_authorized(revoked)
        assert e_rev.value.code == "ENTITLEMENT_REVOKED"

        # Active entitlement authorized identically
        assert ctrl.assert_session_authorized(ent) is ent

        # Staff retake recovery obeys the EXACT SAME purchased retake quota (1/1)
        assert ctrl.recover_retake(wf, 0, elapsed_seconds=10.0) == 1
        wf.start_countdown(elapsed_seconds=11.0)
        wf.tick_countdown(1, elapsed_seconds=12.0)
        wf.complete_capture("/tmp/p11_retake1.jpg", elapsed_seconds=13.0)
        with pytest.raises(EntitlementError) as e_quota:
            ctrl.recover_retake(wf, 0, elapsed_seconds=14.0)
        assert e_quota.value.code == "RETAKE_QUOTA_EXCEEDED"

    def test_staff_permissions_enforced_including_revocation_and_admin_only_cancel(
        self, tmp_path: Path
    ):
        security.clear_revoked_tokens()
        ctrl = StaffAssistController()
        wf, _ent = _make_review_workflow()

        # Unauthenticated actions denied
        with pytest.raises(StaffAuthorizationError):
            ctrl.lookup_transaction(lambda ref: {"ref": ref}, "ORD-1")
        with pytest.raises(StaffAuthorizationError):
            ctrl.authenticate_token("invalid.token")

        # Staff role: allowed lookup & printer retry, denied admin-only force_cancel
        staff_token = security.issue_auth_token(3, "staff")
        ctrl.authenticate_token(staff_token)

        found = ctrl.lookup_transaction(lambda ref: {"ref": ref, "status": "paid"}, "ORD-9")
        assert found == {"ref": "ORD-9", "status": "paid"}

        backend = _FailingThenWorkingPrinter()
        store = PrintHistoryStore(db_path=str(tmp_path / "p11_print.db"))
        pm = PrintManager(backend=backend, history=store)
        try:
            job = pm.add_job("S-P11", "/tmp/p11.png", max_attempts=1)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and job.status != PrintStatus.FAILED:
                time.sleep(0.02)
            assert job.status == PrintStatus.FAILED

            backend.should_fail = False
            assert ctrl.retry_print(pm, job.job_id) is True
        finally:
            pm.stop()

        with pytest.raises(StaffAuthorizationError):
            ctrl.force_cancel_session(wf)

        # Revoking the staff token immediately blocks further actions
        security.revoke_auth_token(staff_token)
        with pytest.raises(StaffAuthorizationError):
            ctrl.lookup_transaction(lambda ref: {"ref": ref}, "ORD-9")

        # Admin role CAN force-cancel
        admin_token = security.issue_auth_token(1, "admin")
        ctrl.authenticate_token(admin_token)
        assert ctrl.force_cancel_session(wf, "booth_maintenance") == WorkflowState.CANCELLED
        security.clear_revoked_tokens()


class TestDesktopTouchscreenResolutionsAndNavigation:
    @pytest.mark.parametrize("size", [(1920, 1080), (1366, 768), (1080, 1920)])
    def test_window_resizes_cleanly_and_touch_targets_meet_minimum_size(
        self, qt_app, size, tmp_path: Path, monkeypatch
    ):
        import printing_engine as pe_mod
        import customer_interface.screens.printing_screen as ps_mod

        # Use an isolated, fast PrintManager so resolution navigation never
        # pollutes the global print queue for subsequent tests.
        fast_backend = _FailingThenWorkingPrinter()
        fast_backend.should_fail = False
        isolated_pm = PrintManager(
            backend=fast_backend,
            history=PrintHistoryStore(db_path=str(tmp_path / f"ui_{size[0]}x{size[1]}.db")),
        )
        monkeypatch.setattr(pe_mod, "get_print_manager", lambda: isolated_pm)
        monkeypatch.setattr(ps_mod, "get_print_manager", lambda: isolated_pm)

        security.clear_revoked_tokens()
        w = MainApplicationWindow()
        try:
            w.showNormal()
            w.resize(size[0], size[1])
            qt_app.processEvents()
            assert w.width() <= size[0]
            assert w.height() <= size[1]

            # Navigate through core customer screens without errors
            flow = [
                "welcome",
                "language",
                "package",
                "layout",
                "frame",
                "filter",
                "payment",
                "capture",
                "retake",
                "photo_selection",
                "photo_editor",
                "final_preview",
                "printing",
                "qr_download",
                "thank_you",
            ]
            for name in flow:
                w.show_screen(name)
                qt_app.processEvents()
                screen = w.get_screen(name)
                assert screen is not None
                assert w.current_screen is screen

            # Verify touchscreen button minimum height on welcome & package screens
            for name in ("welcome", "package", "language"):
                screen = w.get_screen(name)
                buttons = screen.findChildren(QPushButton)
                for btn in buttons:
                    if btn.isVisible():
                        assert max(btn.minimumHeight(), btn.sizeHint().height()) >= 44

            # Mode switching enforces RBAC & staff restart resets session cleanly
            with pytest.raises(StaffAuthorizationError):
                w.set_operating_mode(OperatingMode.STAFF, staff_token=None)

            tok = security.issue_auth_token(2, "staff")
            assert w.set_operating_mode(OperatingMode.STAFF, staff_token=tok) == OperatingMode.STAFF
            w.session_id = "S-LIVE-TEST"
            w.show_screen("capture")
            assert w.staff_controller.restart_session(w) == "welcome"
            assert w.session_id is None
            assert w.current_screen is w.get_screen("welcome")

            assert w.set_operating_mode(OperatingMode.CUSTOMER) == OperatingMode.CUSTOMER
            assert w.staff_controller.current_staff is None
        finally:
            w.close()
            isolated_pm.stop()
            security.clear_revoked_tokens()
