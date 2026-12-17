# Xinoobie Photobooth — Phase 5 Technical Report

**Phase:** Phase 5 — Payment Lifecycle and Provider Abstraction  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 5 completes the decoupling of the payment domain (`payment_engine`) from the FastAPI transport layer (`api`), closing the final tracked legacy cross-layer boundary exceptions (`TRACKED_LEGACY_EXCEPTIONS` is now empty), and hardens the Midtrans and Xendit sandbox provider adapters with cryptographic signature verification, dynamic environment credential loading, fail-closed missing-credential errors, and strict explicit test-mode gating.

---

## 2. Architecture Decisions

1. **Domain ownership of payment lifecycle & reconciliation audit:** Extracted `payment_engine/reconciliation_audit.py` (out of `api/payment_reconciliation.py`) and `payment_engine/lifecycle.py` (out of `api/payment.py`). `api/payment_reconciliation.py` and `api/payment.py` retain thin re-exports for backward compatibility while eliminating all reverse `payment_engine -> api` imports.
2. **Zero legacy boundary exceptions:** Removed the final two entries from `TRACKED_LEGACY_EXCEPTIONS` in `src/app_core/boundaries.py`; all 16 Python packages under `src/` now pass AST architectural boundary enforcement with zero exceptions.
3. **Cryptographic webhook verification:**
   - `MidtransSandboxProvider` verifies official Midtrans `SHA-512(order_id + status_code + gross_amount + server_key)` digests as well as keyed `HMAC-SHA512(server_key, payload)` (`SHA512=` prefix supported), and implements `parse_webhook()`.
   - `XenditSandboxProvider` replaces the insecure unkeyed `SHA-256(payload)` check with constant-time `XENDIT_WEBHOOK_TOKEN` (`x-callback-token`) and keyed `HMAC-SHA256(XENDIT_API_KEY, payload)` verification, and implements `parse_webhook()`.
4. **Fail-closed sandbox gating:** Both `MidtransSandboxProvider` and `XenditSandboxProvider` load credentials dynamically from environment variables, fail closed with `ProviderNotConfiguredError` when credentials are absent, and fail closed with `SimulationNotAllowedError` (and stay hidden from `list_providers()`/`available_providers()`) unless explicit test mode (`PAYMENT_TEST_MODE=1` or `payment.mode == "test"`) is active.

---

## 3. Files Created or Modified

### Created
- `docs/phase5-technical-report.md`
- `src/payment_engine/lifecycle.py`
- `src/payment_engine/reconciliation_audit.py`
- `tests/test_phase5_payment_providers.py`

### Modified
- `src/api/payment.py`
- `src/api/payment_reconciliation.py`
- `src/app_core/boundaries.py`
- `src/payment_engine/providers.py`
- `src/payment_engine/reconciliation_claim.py`
- `src/payment_engine/reconciliation_service.py`
- `tests/test_d32_reconciliation_service.py`
- `tests/test_d32_reconciliation_trigger.py`

---

## 4. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 5 Provider, Boundary & Reconciliation Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase5_payment_providers.py tests/test_phase1_foundation.py tests/test_d32_safety_fence.py tests/test_d32_reconciliation_service.py tests/test_d32_lifecycle_commit_contract.py -v` | **65 passed**, 1 warning |
| Reconciliation Trigger Suite | `venv2\Scripts\python.exe -m pytest tests/test_d32_reconciliation_trigger.py -v` | **9 passed**, 1 warning |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **450 passed**, 1 warning, 0 failed |

---

## 5. Phase 5 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Signatures are verified and invalid webhooks return rejected | **MET** | Verified Midtrans SHA-512/HMAC-SHA512, Xendit callback-token/HMAC-SHA256 (rejecting forged unkeyed SHA-256), and webhook 401 rejection tests |
| Amount/currency/session/provider identity mismatches are rejected | **MET** | Verified across `test_d3_webhook_business_validation.py`, `test_d32_provider_identity.py`, `test_d32_reconciliation_service.py`, and `test_payment_api.py` |
| Duplicate events create no duplicate entitlement or charge | **MET** | Verified across `test_d31_idempotency_scenarios.py`, `test_d31_concurrency.py`, `test_d32_concurrency.py`, and `test_d32_reconciliation_trigger.py` |
| Sandbox providers only operate in explicit test mode | **MET** | Verified `SimulationProvider`, `MidtransSandboxProvider`, and `XenditSandboxProvider` all fail closed outside explicit test mode |

---

## 6. Next Phase Readiness

Phase 5 is complete. Ready to proceed to **Phase 6 (Camera Engine)** upon approval:
- Enforce production mock-fallback disable guard (`allow_mock_fallback=False` in production so customer sessions never receive synthetic frames when a camera disconnects).
- Harden UVC discovery, stable device identity, reconnection & device-loss recovery, capability checks, and optional Sony SDK adapter boundary.
