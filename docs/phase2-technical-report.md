# Xinoobie Photobooth — Phase 2 Technical Report

**Phase:** Phase 2 — SQLite Models, Migrations, and Backend API  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 2 hardens the SQLite persistence layer, synchronizes ORM models with migrated tables and columns, activates repeatable and reversible versioned migrations (`schema_versions`), retires legacy dead API code, and standardizes FastAPI contracts (Pydantic schemas, UTC timestamps, bounded pagination, `X-Correlation-ID` propagation, and structured error envelopes).

---

## 2. Architecture Decisions

1. **SQLite connection hardening:** Every SQLAlchemy async SQLite connection enforces `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, and `PRAGMA busy_timeout=5000` via an engine `connect` listener.
2. **Versioned migration ledger:** `Database.init_db()` records the canonical baseline schema milestones (`001_initial_schema` through `004_phase2_entitlement_links_and_wal`) in `schema_versions`. `MigrationManager` provides idempotent forward migrations with SHA-256 checksums and explicit `rollback(target_version)` for migrations defining `down_sql`.
3. **Backward-compatible error envelopes:** Global HTTP and validation exception handlers preserve top-level `detail` (for existing callers/tests) while adding a standardized `error` envelope (`code`, `message`, `status`, `correlation_id`, `timestamp` in UTC) and `X-Correlation-ID` response header.
4. **ORM parity without destructive schema rewrites:** Added `Entitlement`, `PaymentEvent`, and `SchemaVersion` ORM models and synced migrated columns onto `Session` and `Transaction`, preserving 100% compatibility with existing raw SQL payment/reconciliation routes.

---

## 3. Implementation Summary

### 3.1 Persistence & Migrations
- `src/database/database.py`:
  - Configured SQLite WAL, foreign-key enforcement, and busy timeout pragmas on connection open.
  - Fixed latent bug where `entitlements` table-existence check reused `payment_events` column names.
  - Added idempotent additive columns `entitlements.transaction_id` and `entitlements.package_id`.
  - Created and seeded `schema_versions` ledger on `init_db()`.
  - Removed unused `import log_utils`.
- `src/database/migrations.py`:
  - Fixed missing `import logging` (`NameError`) and eliminated duplicate `.sql` discovery.
  - Added multi-statement SQL splitting (`sqlite3.complete_statement`), SHA-256 checksums, `applied_versions()`, `pending_migrations()`, atomic `migrate()`, and `rollback(target_version)` with irreversible-migration guard.
- `src/database/models.py`:
  - Synced `Session` (`capture_quota`, `retake_quota`, `print_quota`) and `Transaction` (`currency`, `provider_transaction_id`).
  - Added `Entitlement`, `PaymentEvent`, and `SchemaVersion` declarative ORM models.
- `src/database/__init__.py`: exported `Migration`, `MigrationManager`, `get_migration_manager`.
- `tests/conftest.py`: extended Windows teardown cleanup to include `-wal` and `-shm` sidecar files.

### 3.2 Backend API Contracts
- Removed dead legacy `src/api/main_phase1.py` (0 references in codebase).
- `src/api/schemas.py`: added `ErrorDetail`, `ErrorEnvelope`, `HealthResponse`, `SessionCreate`, `EntitlementResponse`, `PaymentEventResponse`, and synced quota/currency/provider fields on session/transaction schemas.
- `src/api/main.py`:
  - Added `X-Correlation-ID` HTTP middleware and structured error handlers (`StarletteHTTPException`, `RequestValidationError`).
  - Added bounded pagination (`limit` 1..500, `offset >= 0`) on `/api/sessions`, `/api/packages`, `/api/transactions`, `/api/vouchers`.
  - Fixed async SQLAlchemy lazy-load crash (`MissingGreenlet`) in `_serialize_session()` when serializing newly created sessions (`POST /api/sessions`).
  - Handled duplicate `session_id` (`409 Conflict`) and invalid foreign keys (`400 Bad Request`) cleanly on `POST /api/sessions`.
  - Standardized UTC timestamps in `/api/health` and `/api/analytics`.

---

## 4. Files Created, Modified, or Removed

### Created
- `docs/phase2-technical-report.md`
- `tests/test_phase2_db_and_api.py`

### Modified
- `src/api/main.py`
- `src/api/schemas.py`
- `src/database/__init__.py`
- `src/database/database.py`
- `src/database/migrations.py`
- `src/database/models.py`
- `tests/conftest.py`

### Removed
- `src/api/main_phase1.py`

---

## 5. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 2 DB & API Contract Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase2_db_and_api.py -v` | **9 passed** |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **431 passed**, 0 failed |
| React Admin Dashboard Build | `npm run build` in `src/admin_dashboard` | **PASSED** (`109 modules transformed`, 5.17s) |

---

## 6. Phase 2 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Database migration is repeatable and reversible where required | **MET** | Verified idempotent `init_db()`, legacy DB data-preserving upgrade, multi-statement forward `migrate()`, `rollback(target_version)`, and irreversible guard |
| API schemas validate input and serialize domain state | **MET** | Validated `SessionCreate`, bounded `limit`/`offset`, UTC `HealthResponse`, structured `ErrorEnvelope`, and fixed async serialization |
| API behavior tests pass | **MET** | `431 passed` across full suite including all API, migration, payment, and boundary tests |

---

## 7. Next Phase Readiness

Phase 2 is complete. Ready to proceed to **Phase 3 (Authentication and Administration Foundation)** upon approval:
- Expand RBAC roles to Owner, Administrator, Staff, and Creative Operator with route-level enforcement.
- Add session logout / token revocation & rotation, plus first-login credential-change enforcement for the seeded admin account.
- Persist structured before/after audit records (`activity_logs`) for all sensitive admin, user, package, payment, and system mutations, and expose a paginated audit log API + Admin UI page.
