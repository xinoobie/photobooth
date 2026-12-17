# Xinoobie Photobooth — Phase 11 Technical Report

**Phase:** Phase 11 — Customer/Staff Workflows  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 11 unifies self-service (`customer`) and staff-assisted (`staff`) kiosk operating modes inside the PySide6 desktop shell over the exact same payment/entitlement/capture/printing rules, enforces RBAC on every staff assistance control, fixes multi-resolution minimum-size clamping plus a real PySide6 fallback crash in `PrintingScreen`, and verifies touchscreen navigation across target Windows resolutions.

---

## 2. Architecture Decisions

1. **Shared authorization invariant (`StaffAssistController.assert_session_authorized`):** Both `customer` and `staff` modes require an active, unrevoked `EntitlementSnapshot`. Staff mode exposes operational recovery controls (`restart_session`, `recover_retake`, `retry_print`, `lookup_transaction`, and admin-only `force_cancel_session`) but never bypasses payment verification or purchased retake/capture quotas.
2. **Per-action live RBAC & revocation enforcement:** `StaffAssistController` re-verifies the signed bearer token via `app_core.security.verify_auth_token()` on every privileged action, so revoked/expired staff tokens are rejected immediately (`StaffAuthorizationError`) and `staff` cannot execute `ADMIN_ROLES`-only operations like `force_cancel_session`.
3. **Target Windows kiosk resolution support:** Reduced `MainApplicationWindow.setMinimumSize` from hardcoded `(1920, 1080)` to `(800, 600)` so `1920x1080`, `1366x768`, and `1080x1920` (portrait kiosk) all render and navigate cleanly without window clamping.
4. **Runtime crash fix discovered during E2E sweep:** Fixed `PrintingScreen._first_photo_to_path` calling nonexistent `QColor.toArgb32()` in PySide6 (`img.fill(QColor(30, 41, 59))`).

---

## 3. Files Created or Modified

### Created
- `docs/phase11-technical-report.md`
- `src/customer_interface/staff_controls.py`
- `tests/test_phase11_customer_staff_workflows.py`

### Modified
- `src/customer_interface/main_window.py`
- `src/customer_interface/screens/printing_screen.py`

---

## 4. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 11 Customer/Staff E2E, RBAC & Multi-Resolution Suite | `QT_QPA_PLATFORM=offscreen venv2\Scripts\python.exe -m pytest tests/test_phase11_customer_staff_workflows.py tests/test_customer_flow.py tests/test_phase1_foundation.py -v` | **19 passed**, 1 warning |
| Full Python Test Suite | `QT_QPA_PLATFORM=offscreen venv2\Scripts\python.exe -m pytest tests/ -q` | **478 passed**, 0 failed |

---

## 5. Phase 11 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Customer and staff flows share entitlement/payment/session logic | **MET** | Verified both modes enforce `assert_session_authorized` and shared `CaptureWorkflow` retake quotas |
| Touch targets and navigation work at target Windows resolutions | **MET** | Verified 15-screen navigation, responsive sizing at `1920x1080`, `1366x768`, `1080x1920`, and `>= 44px` touch buttons |
| Staff permissions are enforced | **MET** | Verified `StaffAuthorizationError` on unauthenticated, revoked, and under-privileged (`staff` vs `admin` `force_cancel_session`) actions |

---

## 6. Next Phase Readiness

Phase 11 is complete. Ready to proceed to **Phase 12 (Integration, Security, Performance, Recovery)** upon approval:
- Build the Phase 12 integration, security, performance benchmark, and failure-recovery test matrix (cross-module E2E payment -> entitlement -> capture -> edit -> gallery -> print flow, security hardening matrix, processing/API latency baselines, and explicit recovery runbooks).
