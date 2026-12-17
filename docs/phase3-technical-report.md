# Xinoobie Photobooth — Phase 3 Technical Report

**Phase:** Phase 3 — Authentication and Administration Foundation  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 3 delivers the full security and administration foundation required by Master Architecture Section 11.1 and Section 7.3:
- 4-role RBAC hierarchy (`owner`, `admin`, `creative_operator`, `staff`, plus legacy `operator` alias) with route-level guards.
- Session logout and token rotation backed by persistent token revocation (`jti` tracking).
- First-login credential-rotation flag (`must_change_password`) on the seeded administrator account, cleared upon password rotation.
- Redacted, structured before/after audit logging (`activity_logs`) across authentication, user, package, transaction, voucher, settings, cleanup, backup, and restore operations.
- Paginated admin-only `GET /api/audit-logs` API and React Admin Dashboard **Audit Logs** page + 4-role **Users** UI + password rotation banner.

---

## 2. Architecture Decisions

1. **Acyclic audit module split:** Separated the database audit writer (`src/api/audit_logger.py`) from the admin read router (`src/api/audit.py`) so `api.audit -> api.auth -> api.audit_logger` remains strictly acyclic and adheres to Phase 1 boundary checks.
2. **Backward-compatible token upgrade:** Bearer tokens now carry a unique `jti` (`<user_id>:<role>:<expiry>:<jti>.<hmac>`) while `verify_auth_token` remains compatible with legacy 3-part tokens. Revoked tokens are stored atomically in `revoked_tokens.json` with automatic expiry pruning.
3. **Privilege-escalation protection:** Only `owner` accounts may assign or create the `owner` role; `admin` accounts cannot escalate themselves or others to `owner`.
4. **Secret-safe audit serialization:** `sanitize_audit_payload()` recursively redacts `password`, `pin`, `token`, `secret`, `authorization`, and key fields so credentials can never leak into `activity_logs`.

---

## 3. Implementation Summary

### 3.1 Security & Persistence
- `src/app_core/security.py`:
  - Added canonical RBAC role hierarchy (`OWNER_ROLES`, `ADMIN_ROLES`, `CREATIVE_ROLES`, `OPERATOR_ROLES`, `CANONICAL_ROLE_DEFS`, `role_has_access`).
  - Added unique `jti` generation to `issue_auth_token()` and persistent token revocation (`revoke_auth_token`, `is_token_revoked`, `clear_revoked_tokens`) enforced in `verify_auth_token()`.
- `src/database/models.py` & `src/database/database.py`:
  - Added `User.must_change_password` column and idempotent migration `005_phase3_rbac_and_must_change_password`.

### 3.2 Backend Auth & Audit APIs
- `src/api/audit_logger.py`: implemented `sanitize_audit_payload()` and `record_audit()` writing UTC before/after JSON payloads + correlation ID + IP/user-agent into `activity_logs`.
- `src/api/audit.py`: added admin-only paginated `GET /api/audit-logs` (filterable by `action`, `target_type`, `user_id`).
- `src/api/auth.py`:
  - Seeded all canonical RBAC roles + `must_change_password=True` on default `admin`.
  - Added `require_owner`, `require_creative`, `POST /api/auth/logout`, `POST /api/auth/rotate`, and `GET /api/roles`.
  - Cleared `must_change_password` in `POST /api/auth/change-password`.
  - Wired audit logging into login success/failure, PIN login success/failure, logout, token rotation, password change, and user create/update.
- `src/api/main.py` & `src/api/system.py`:
  - Registered `audit_router`.
  - Wired before/after audit logging into package create/update/delete, transaction verify/refund, voucher create/update, settings/retention update, storage cleanup, backup creation, and backup restore.

### 3.3 React Admin Dashboard
- Added `src/admin_dashboard/src/pages/AuditLogs.tsx` and registered `/audit` in `App.tsx` and `Layout.tsx`.
- Updated `src/admin_dashboard/src/pages/Users.tsx` with a full RBAC role selector (`owner`, `admin`, `creative_operator`, `staff`, `operator`).
- Updated `src/admin_dashboard/src/components/Layout.tsx` to invoke server-side `api.logout()` on sign-out and surface a rotation reminder banner when `must_change_password` is active.
- Extended `src/admin_dashboard/src/types/index.ts` and `src/admin_dashboard/src/api/client.ts`.

---

## 4. Files Created or Modified

### Created
- `docs/phase3-technical-report.md`
- `src/api/audit.py`
- `src/api/audit_logger.py`
- `src/admin_dashboard/src/pages/AuditLogs.tsx`
- `tests/test_phase3_rbac_and_audit.py`

### Modified
- `src/app_core/security.py`
- `src/api/auth.py`
- `src/api/main.py`
- `src/api/system.py`
- `src/database/database.py`
- `src/database/models.py`
- `src/admin_dashboard/src/App.tsx`
- `src/admin_dashboard/src/api/client.ts`
- `src/admin_dashboard/src/components/Layout.tsx`
- `src/admin_dashboard/src/pages/Users.tsx`
- `src/admin_dashboard/src/types/index.ts`

---

## 5. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 3 RBAC, Revocation & Audit Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase3_rbac_and_audit.py tests/test_security.py -v` | **23 passed** (8 new Phase 3 + 15 existing security) |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **439 passed**, 0 failed |
| React Admin Dashboard Production Build | `npm run build` in `src/admin_dashboard` | **PASSED** (`110 modules transformed`, 1.65s) |

---

## 6. Phase 3 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Authentication rejects invalid credentials | **MET** | Invalid password, wrong PIN, missing/revoked/rotated bearer tokens all return `401` and failed attempts are audited |
| Every admin route is role-protected | **MET** | Automated route sweep (`test_every_non_public_api_route_has_auth_dependency`) + 4-role RBAC enforcement tests (`owner`, `admin`, `creative_operator`, `staff`) |
| Audit-sensitive actions create audit records | **MET** | Verified `activity_logs` records with redacted before/after diffs across auth, user, package, voucher, transaction, and system mutations |

---

## 7. Next Phase Readiness

Phase 3 is complete. Ready to proceed to **Phase 4 (Package and Immutable Entitlement)** upon approval:
- Enforce single immutable entitlement snapshot issuance per paid session (bound to `transaction_id` & `package_id`), ensuring subsequent package edits never alter existing entitlements.
- Enforce capture, retake, duration, print, filter, frame, effect, and gallery rules through a shared entitlement service consumed by both API and desktop flows (and remove the legacy `package_screen.py -> database` direct import).
