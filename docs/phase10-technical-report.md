# Xinoobie Photobooth — Phase 10 Technical Report

**Phase:** Phase 10 — Printing Engine  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 10 hardens the printing subsystem (`printing_engine` and `api/printing.py`) with durable post-restart recovery of unfinished jobs, purchased entitlement `print_quota` enforcement, strict preview path containment, and verified non-blocking background worker behavior under slow or crashing printers.

---

## 2. Architecture Decisions

1. **Durable restart recovery:** Added `PrintHistoryStore.unfinished_jobs()` and `PrintManager.recover_unfinished_jobs()` (invoked automatically on `get_print_manager()` startup and manually via admin-only `POST /api/print/recover`). Jobs interrupted in `pending`/`printing` state with remaining attempts are re-queued cleanly; jobs already at `max_attempts` transition deterministically to `failed` (`interrupted_on_restart_attempts_exhausted`).
2. **Quota enforcement (`PrintQuotaExceededError`):** Added `PrintHistoryStore.session_printed_quantity(session_id)` and `PrintManager.add_job(..., print_quota=...)`. `POST /api/print/jobs` checks the session's immutable entitlement (`print_quota` and `revoked`) and returns `403` (`PRINT_QUOTA_EXCEEDED`, `ENTITLEMENT_REVOKED`, or `ENTITLEMENT_REQUIRED` when `enforce_entitlement=True`).
3. **Non-blocking worker isolation:** `add_job()` persists and enqueues synchronously in milliseconds while printer I/O, exceptions, and retry backoff execute strictly off the caller/Qt UI thread.
4. **Preview path containment:** Upgraded `serve_preview()` in `src/api/printing.py` from `startswith` to `Path.resolve().is_relative_to(root)`.

---

## 3. Files Created or Modified

### Created
- `docs/phase10-technical-report.md`
- `tests/test_phase10_printing_engine.py`

### Modified
- `src/api/printing.py`
- `src/printing_engine/__init__.py`
- `src/printing_engine/history.py`
- `src/printing_engine/printer_manager.py`

---

## 4. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 10 Printing Recovery, Non-Blocking & Quota Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase10_printing_engine.py tests/test_printing_hardening.py tests/test_printing_engine.py -v` | **34 passed**, 1 warning |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **473 passed**, 0 failed |

---

## 5. Phase 10 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Print jobs persist and survive application restart | **MET** | Verified unfinished `pending`/`printing` jobs reload from SQLite into a fresh `PrintManager`, resume to `completed`, and fail exhausted jobs cleanly |
| Retries are bounded and observable | **MET** | Verified exponential backoff, attempt exhaustion, and persistent error records across `test_printing_hardening.py` & `test_phase10_printing_engine.py` |
| Printer failures do not block the Qt UI | **MET** | Verified slow/crashing backend (250ms delay + exception) returns `add_job()` in `< 150ms` and records `failed` asynchronously |
| Print quota is enforced | **MET** | Verified `PrintQuotaExceededError` in `PrintManager` and `403` enforcement for quota, revoked, and missing entitlements on `POST /api/print/jobs` |

---

## 6. Next Phase Readiness

Phase 10 is complete. Ready to proceed to **Phase 11 (Customer/Staff Workflows)** upon approval:
- Wire shared payment/entitlement/session logic and staff-assisted RBAC controls (session restart, retake recovery, printer retry, transaction lookup) into customer/staff desktop workflows, verify touchscreen target sizing and navigation across target Windows resolutions (`1920x1080`, `1366x768`, `1080x1920` portrait kiosk), and add automated Phase 11 end-to-end UI/staff tests.
