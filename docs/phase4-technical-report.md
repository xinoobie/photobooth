# Xinoobie Photobooth — Phase 4 Technical Report

**Phase:** Phase 4 — Package and Immutable Entitlement  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 4 establishes the immutable entitlement domain model and policy enforcement layer across packages, payment settlement, photo sessions, and FastAPI routes, while closing the remaining Desktop UI -> Persistence boundary exception (`package_screen.py -> database`).

---

## 2. Architecture Decisions

1. **Frozen domain snapshot (`EntitlementSnapshot`):** Implemented as a `@dataclass(frozen=True)` inside `photo_session_engine.entitlement` (Domain layer, zero UI/API dependencies). Once issued, neither in-memory callers nor subsequent admin edits to the package catalogue can mutate purchased terms.
2. **Single issuance bound to payment:** `_grant_entitlement` checks for an existing entitlement by `session_id` before inserting (`INSERT OR IGNORE` on `UNIQUE(session_id)`) and records `transaction_id` and `package_id` alongside all policy columns. No client-callable endpoint can mint entitlements directly.
3. **Unified 8-rule runtime policy evaluator:** Capture quota, retake quota, session duration, print quota, allowed filters, allowed frames, allowed effects, and digital gallery entitlement/expiration are evaluated identically inside `PhotoSession` and via server-side `POST /api/entitlements/{session_id}/authorize`.
4. **Desktop UI boundary closure:** Removed unused `database` imports from `src/customer_interface/screens/package_screen.py` and deleted the legacy exception from `src/app_core/boundaries.py`.

---

## 3. Implementation Summary

### 3.1 Domain Layer (`photo_session_engine`)
- `src/photo_session_engine/entitlement.py`: added `EntitlementSnapshot`, `EntitlementError`, and `build_entitlement_snapshot()`, enforcing capture, retake, duration, print, filter, frame, effect, gallery, and revocation rules.
- `src/photo_session_engine/session.py` & `__init__.py`: added `bind_entitlement()` (single-bind immutable guard), `elapsed_seconds()`, `record_retake()`, `record_print()`, `validate_creative_choice()`, `validate_gallery_access()`, and entitlement-enforced `add_photo()`.

### 3.2 Persistence & API Layer
- `src/database/models.py` & `src/database/database.py`: added package entitlement policy columns (`duration_seconds`, `print_quota`, `allowed_filters`, `allowed_frames`, `allowed_effects`, `gallery_entitled`) and idempotent migration `006_phase4_package_policy_columns`.
- `src/api/schemas.py`: extended `PackageBase`/`PackageUpdate` with policy fields and added `EntitlementAuthorizeRequest`/`EntitlementAuthorizeResponse`.
- `src/api/payment.py`: wired `_grant_entitlement` to `build_entitlement_snapshot()`, persisted `transaction_id` & `package_id`, synced session quota columns, and exposed `transaction_id`/`package_id` on `GET /api/payment/{session_id}/entitlement`.
- `src/api/main.py`: wired policy fields on `POST/PUT /api/packages`, added read-only `GET /api/entitlements/{session_id}` (resolving string `session_id` or numeric DB `id`), and added `POST /api/entitlements/{session_id}/authorize`.

### 3.3 Boundary Tightening
- `src/customer_interface/screens/package_screen.py`: removed direct `database` imports.
- `src/app_core/boundaries.py`: removed `package_screen.py -> database` from `TRACKED_LEGACY_EXCEPTIONS` (Desktop UI now has zero direct persistence imports).

---

## 4. Files Created or Modified

### Created
- `docs/phase4-technical-report.md`
- `src/photo_session_engine/entitlement.py`
- `tests/test_phase4_entitlements.py`

### Modified
- `src/api/main.py`
- `src/api/payment.py`
- `src/api/schemas.py`
- `src/app_core/boundaries.py`
- `src/customer_interface/screens/package_screen.py`
- `src/database/database.py`
- `src/database/models.py`
- `src/photo_session_engine/__init__.py`
- `src/photo_session_engine/session.py`

---

## 5. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 4 Entitlement & Boundary Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase4_entitlements.py tests/test_payment_api.py tests/test_phase1_foundation.py -v` | **28 passed**, 1 warning |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **443 passed**, 0 failed |

---

## 6. Phase 4 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Payment success creates exactly one entitlement | **MET** | Verified single row under repeated verify + reconcile, bound to `transaction_id` & `package_id`, and no client mint endpoint |
| Package updates do not alter purchased entitlements | **MET** | Admin edits all package quotas, price, filters, frames, effects, and gallery flag post-purchase; entitlement snapshot remains 100% unchanged |
| Capture, retake, duration, print, filter, frame, effect, and gallery rules are enforced | **MET** | Verified all 8 rules + revocation both in `PhotoSession`/`EntitlementSnapshot` domain tests and via `POST /api/entitlements/{session_id}/authorize` |

---

## 7. Next Phase Readiness

Phase 4 is complete. Ready to proceed to **Phase 5 (Payment Lifecycle and Provider Abstraction)** upon approval:
- Eliminate the remaining `payment_engine -> api` reverse imports (`reconciliation_claim.py`, `reconciliation_service.py`) by extracting the reconciliation audit/persistence contracts into `payment_engine` (closing another tracked legacy boundary exception).
- Harden Midtrans & Xendit sandbox provider adapters (real SHA-512 Midtrans & `x-callback-token` Xendit signature verification, amount/currency/provider identity validation, fail-closed missing credentials, and strict test-mode gating for simulation).
