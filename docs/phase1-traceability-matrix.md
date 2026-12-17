# Xinoobie Photobooth — Phase 1 Traceability Matrix

**Date:** 2026-12-17  
**Baseline Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

This matrix maps every existing module, database table, API domain, desktop screen, and admin page to the Master Architecture target and identifies the exact closure phase (Phases 2–13) for remaining gaps.

---

## 1. Module-to-Architecture Traceability

| Package (`src/`) | Layer | Current Implementation Status | Key Files | Target Phase for Remaining Gaps |
|---|---|---|---|---|
| `app_core` | Foundation | Config singleton, PBKDF2/HMAC security, structured logging, error handler, atomic save, auto-updater, boundary contract | `config.py`, `security.py`, `logging_config.py`, `error_handler.py`, `utils.py`, `updater.py`, `boundaries.py` | Phase 2 (env/secret fail-closed validation), Phase 3 (key rotation/session revocation) |
| `log_utils` | Foundation | Secondary logger helper (`get_logger`, `setup_logging`) duplicating parts of `app_core.logging_config` | `logger.py`, `__init__.py` | Phase 2 (consolidate under single structured observability pipeline) |
| `database` | Persistence | SQLAlchemy 2.0 async SQLite (`models.py`), `schema.sql`, idempotent in-place `_run_migrations` in `database.py`, unused/broken `migrations.py` (`logging` unimported) | `database.py`, `models.py`, `schema.sql`, `migrations.py` | Phase 2 (versioned forward-only migrations, fix `migrations.py`, WAL + FK pragmas, unify raw tables & ORM) |
| `api` | API Surface | FastAPI app with 50+ routes across auth, sessions, packages, transactions, vouchers, payment, reconciliation, delivery, printing, hardware, storage, analytics, system; legacy `main_phase1.py` still present | `main.py`, `auth.py`, `payment.py`, `payment_validation.py`, `payment_reconciliation.py`, `payment_reconciliation_trigger.py`, `delivery.py`, `printing.py`, `system.py`, `schemas.py` | Phase 2 (retire `main_phase1.py`, pagination/error envelopes/correlation IDs), Phase 3 (4-role RBAC + audit), Phase 4 (entitlement enforcement) |
| `photo_session_engine` | Domain | In-memory `PhotoSession` and `SessionManager` state machine (`CREATED`..`COMPLETED`) | `session.py`, `session_manager.py` | Phase 4 & Phase 7 (persist state, bind immutable entitlement snapshot, enforce quotas/duration/recovery) |
| `payment_engine` | Domain | Provider adapters (`Simulation`, `Midtrans`, `Xendit` stubs/sandbox scaffolding), D3.1/D3.2 provider identity, state, reconciliation policy/claim/service, safety fence | `engine.py`, `manager.py`, `client.py`, `providers.py`, `provider_identity.py`, `provider_state.py`, `reconciliation_*.py` | Phase 5 (decouple `payment_engine -> api` reverse import, complete real Midtrans/Xendit sandbox verification & webhook closure) |
| `camera_engine` | Domain | Abstract `Camera`/`CameraBackend`, OpenCV UVC + Mock adapters, `CameraManager`, camera profiles | `base.py`, `manager.py`, `profiles.py` | Phase 6 (real UVC hardware evidence, reconnect/device-loss hardening, production mock-disable guard, optional Sony SDK boundary) |
| `hardware_abstraction` | Domain | Abstract `CameraInterface`, `PrinterInterface`, `TouchscreenInterface`, `HardwareManager` | `manager.py` | Phase 6 & Phase 10 (align or retire unused stub interfaces vs concrete engine abstractions) |
| `image_processing_engine` | Domain | Filters, permanent `SOFT FLASH BEAUTY` pipeline (`beauty.py`), non-destructive overlays (`overlays.py`), editor, layout composer | `beauty.py`, `overlays.py`, `filters.py`, `editor.py`, `processor.py`, `engine.py`, `layout_composer.py` | Phase 8 (verify preview/output parity, optional GPU interface, creative asset validation) |
| `frame_engine` | Domain | Frame template registry & manager | `frame_manager.py`, `frame_templates.py` | Phase 8 (admin creative asset upload/versioning/validation workflow) |
| `layout_engine` | Domain | Strip/grid layout definitions & manager | `manager.py` | Phase 8 (tie allowed layouts/frames to entitlement snapshot) |
| `qr_engine` | Domain | QR generation, PBKDF2 gallery passwords, signed expiring tokens, `DeliveryStore` | `manager.py`, `security.py`, `store.py` | Phase 9 (break `qr_engine <-> storage_engine` cycle, verify opaque signed URLs & original vs preview separation) |
| `storage_engine` | Domain | Local storage, `LocalCloudProvider` + S3 hook, persistent `UploadQueue`, SQLite+photo backup/restore | `manager.py`, `cloud.py`, `upload_queue.py`, `backup.py` | Phase 9 (break `storage_engine <-> qr_engine` cycle, hash validation & Windows long/non-ASCII path hardening) |
| `printing_engine` | Domain | `PrintManager`, durable `PrintHistoryStore` (`print_history.db`), retry/backoff, DPI preview renderer, printer backends | `printer_manager.py`, `printer_backend.py`, `history.py`, `preview.py`, `print_job.py`, `print_queue.py`, `manager.py` | Phase 10 (enforce print quota from entitlement, crash-recovery queue resume, hardware acceptance matrix) |
| `customer_interface` | Desktop UI | PySide6 touchscreen shell with 20 screens (Welcome -> Language -> Package -> Frame/Layout -> Payment -> Live Preview -> Countdown -> Capture -> Retake -> Selection -> Filter/Editor -> Final Preview -> Printing -> QR -> Thank You) | `main_window.py`, `theme.py`, `widgets.py`, `screens/*.py` | Phase 4 & Phase 11 (remove direct DB import from `package_screen.py`, consume entitlement quotas from API/service, add RBAC staff-assisted controls) |
| `admin_dashboard` | Web Admin UI | React 18 + TypeScript + Vite SPA with 13 pages (Login, Dashboard, Sessions, Transactions, Packages, Vouchers, Hardware, Printing, Delivery, Storage, Analytics, Users, Settings) | `src/App.tsx`, `src/api/client.ts`, `src/pages/*.tsx` | Phase 3 (audit log page, 4-role RBAC UI), Phase 8 (creative asset management UI), Phase 11 (entitlement & reconciliation views) |
| `testing` | Test Harness | Internal test engine helper | `test_engine.py` | Phase 12 (align with integration/recovery suite or archive if superseded by `tests/`) |

---

## 2. Database Entity Traceability

| Architecture Target Table | Current Status | Location | Closure Phase |
|---|---|---|---|
| `users`, `roles` | Implemented (`models.py`, `schema.sql`), currently 2 seeded roles (`admin`, `operator`) | `src/database/models.py` | Phase 3 (expand RBAC to Owner, Administrator, Staff, Creative Operator + first-login rotation) |
| `sessions`, `session_photos` | Implemented; quota columns added via `_run_migrations` | `src/database/models.py`, `database.py` | Phase 2 & Phase 4 (sync ORM model with migrated quota columns) |
| `packages` | Implemented | `src/database/models.py` | Phase 4 (immutable snapshot isolation) |
| `entitlements` | Created via raw SQL in `_run_migrations` (no ORM model yet; missing `transaction_id`, `package_id` FKs) | `src/database/database.py:165` | Phase 2 & Phase 4 (formalize schema/ORM + enforce across capture/editor/print/gallery) |
| `transactions`, `payment_methods`, `vouchers` | Implemented + `paid_at`, `currency`, `provider_id`, `provider_transaction_id` | `src/database/models.py`, `database.py` | Phase 2 & Phase 5 (sync `currency` & `provider_transaction_id` into ORM) |
| `payment_events` | Created via raw SQL in `_run_migrations` with D3.1 partial unique dedup index | `src/database/database.py:149` | Phase 2 & Phase 5 (ORM mapping + provider event reconciliation) |
| `frames`, `filters`, `layouts` | Implemented | `src/database/models.py` | Phase 8 (`creative_assets` unification/versioning/hashing) |
| `cameras`, `printers`, `print_jobs` | Implemented + separate `print_history.db` in `printing_engine` | `src/database/models.py`, `printing_engine/history.py` | Phase 6 & Phase 10 (durable recovery state & unified observability) |
| `digital_galleries` | Implemented + `DeliveryStore` SQLite table | `src/database/models.py`, `qr_engine/store.py` | Phase 9 (consolidate persistence & signed token metadata) |
| `system_settings`, `activity_logs` | Implemented (`activity_logs` serves as audit base) | `src/database/models.py` | Phase 3 (structured before/after audit logging on all sensitive endpoints) |
| `schema_versions` | Defined in `migrations.py` but unused (broken `logging` import) | `src/database/migrations.py` | Phase 2 (activate formal versioned migration runner) |

---

## 3. Documented Architectural Boundary Exceptions (Tracked Debt)

The Phase 1 boundary contract (`src/app_core/boundaries.py`) and automated test (`tests/test_phase1_foundation.py`) enforce strict layer isolation and block any **new** cross-layer or cyclic imports. Only the following pre-existing edges are grandfathered for scheduled remediation:

| Source Module | Target Module | Violation Type | Scheduled Closure |
|---|---|---|---|
| `payment_engine.reconciliation_claim` | `api.payment_reconciliation` | Domain -> API reverse import | Phase 5 |
| `payment_engine.reconciliation_service` | `api.payment_reconciliation`, `api.payment` | Domain -> API reverse import | Phase 5 |
| `customer_interface.screens.package_screen` | `database.database`, `database.models` | Desktop UI -> Persistence direct import | Phase 4 / Phase 11 |
| `qr_engine.manager` <-> `storage_engine.upload_queue` | Mutual cross-engine cycle | Domain <-> Domain cycle | Phase 9 |

**Resolved in Phase 1:**
- `app_core` <-> `log_utils` circular import eliminated by removing unused `import log_utils` statements from `src/app_core/error_handler.py` and `src/app_core/utils.py`.
- Implicit namespace packages (`database`, `hardware_abstraction`, `testing`) converted to explicit packages with `__init__.py`.
- `requirements.txt` converted from unparseable Markdown prose into a clean, pip-installable requirements specification (rationale preserved in `docs/DEPENDENCIES.md`).
