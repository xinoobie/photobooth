# Xinoobie Photobooth — Phase 7 Technical Report

**Phase:** Phase 7 — Capture Workflow  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 7 establishes a deterministic, entitlement-driven capture workflow state machine (`CaptureWorkflow`) and crash-safe atomic recovery store (`SessionRecoveryStore`) inside `photo_session_engine`, plus fixes the retake-counter reset defect in the desktop `RetakeScreen`.

---

## 2. Architecture Decisions

1. **Strict finite-state capture machine (`CaptureWorkflow`):** Enforces explicit transitions across `CREATED -> READY -> COUNTDOWN -> CAPTURING -> (COUNTDOWN | REVIEW) -> RETAKING -> COMPLETED`, with deterministic terminal states (`COMPLETED`, `CANCELLED`, `TIMED_OUT`) rejecting invalid or post-terminal transitions via `WorkflowTransitionError`.
2. **Quota-authoritative capture & slot-replacement retake:** Capture and retake limits are evaluated strictly against the bound immutable `EntitlementSnapshot`. Retaking a slot replaces that exact index while archiving the prior file path in `replaced_photos` so total photo count never exceeds `capture_quota`.
3. **Crash-safe atomic recovery (`SessionRecoveryStore`):** Every active state transition persists a JSON checkpoint atomically via `app_core.utils.atomic_save()` and clears it on terminal completion/cancellation/timeout. Reloading after interruption enters `RECOVERED` with exact preserved photos and remaining capture/retake quotas — restarting mid-session never grants extra free shots.
4. **Desktop retake counter persistence:** Fixed `RetakeScreen.showEvent` so remaining retakes persist per `session_id` across `capture <-> retake` navigation instead of resetting to `package.retake_limit`.

---

## 3. Files Created or Modified

### Created
- `docs/phase7-technical-report.md`
- `src/photo_session_engine/workflow.py`
- `tests/test_phase7_capture_workflow.py`

### Modified
- `src/customer_interface/screens/retake_screen.py`
- `src/photo_session_engine/__init__.py`

---

## 4. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 7 Capture Workflow, Boundary & Customer Flow Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase7_capture_workflow.py tests/test_phase1_foundation.py tests/test_customer_flow.py -v` | **19 passed**, 1 warning |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **462 passed**, 1 warning, 0 failed |

---

## 5. Phase 7 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| End-to-end capture sequence follows purchased quotas | **MET** | Verified `CREATED -> READY -> COUNTDOWN -> CAPTURING -> REVIEW -> COMPLETED` honoring `capture_quota`, `retake_quota`, and `duration_seconds` |
| Retake, timeout, cancellation, and recovery behavior are deterministic | **MET** | Verified slot-replacing retakes, quota exhaustion errors, deterministic `TIMED_OUT`/`CANCELLED` terminal transitions, and crash recovery preserving exact remaining quotas |

---

## 6. Next Phase Readiness

Phase 7 is complete. Ready to proceed to **Phase 8 (Creative and Image-Processing Engine)** upon approval:
- Verify original photo immutability, canonical preview/output parity across filters (`SOFT FLASH BEAUTY`), non-destructive intensity/overlay operations, CPU fallback, and creative asset validation/management API.
