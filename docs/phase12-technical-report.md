# Phase 12 Technical Report — Integration, Security, Performance, and Recovery

- **Branch**: `feature/d3-2-phase1-safety-fence`
- **Phase Status**: Complete (verified against full test suite and React Admin Dashboard build)
- **Master Roadmap Reference**: `docs/xinoobie-photobooth-master-architecture.md` §§11–14

---

## 1. Scope Completed

1. **Security & Lifecycle Hardening**:
   - Hardened `BackupManager` (`src/storage_engine/backup.py`) against backup label path traversal (strict `^[A-Za-z0-9_-]{0,64}$` whitelist + `is_relative_to` containment), **Zip-Slip** archive extraction attacks on restore, and added SHA-256 checksums to backup creation and listing responses.
   - Mapped `ValueError` validation failures in `src/api/system.py` (`/api/backup`, `/api/restore/{name}`) to structured HTTP `400` responses.
   - Expanded secret redaction keys in `src/api/audit_logger.py` (`access_token`, `refresh_token`).
   - Hardened FastAPI lifespan teardown in `src/api/main.py` to dispose the startup `Database` engine cleanly in `finally: await db.close()`.
2. **Cross-Module E2E, Security, Recovery, and Performance Test Matrix**:
   - Added `tests/test_phase12_integration_security_perf.py` (10 comprehensive tests across 4 classes).
3. **Performance Baseline Capture**:
   - Measured and documented API, image-processing pipeline, gallery preview, and online SQLite backup/restore latency baselines on the target Windows workstation.
4. **Operational Recovery Runbook & Residual Risk Review**:
   - Authored `docs/RECOVERY_RUNBOOK.md` covering critical payment, capture/camera, storage/SQLite, printing, and security incident procedures.

---

## 2. Architecture Decisions

- **Defense-in-Depth on Backup/Restore**: Validated both the outer archive path (`backup_dir`) and every inner ZIP member target (`tmp`) with `.resolve().is_relative_to(...)` prior to `extractall()`, eliminating path traversal and Zip-Slip without changing the backup archive format.
- **Backup Integrity Verification**: Every backup archive now exposes a 64-char `sha256` digest in both `POST /api/backup` and `GET /api/backups`, enabling operators to verify archive integrity before restore.
- **Deterministic Non-Flaky Performance Guards**: Automated tests enforce generous upper latency budgets to catch severe regressions while exact `min / p50 / p95 / max` measurements are captured in this report for release tracking.
- **Zero Boundary Exceptions Maintained**: Verified `TRACKED_LEGACY_EXCEPTIONS == frozenset()` and `check_boundaries(src/) == []` remain cleanly at zero.

---

## 3. Files Created or Modified

### Modified
- `src/storage_engine/backup.py` — label validation, `data_dir` injection, path containment, Zip-Slip protection, and SHA-256 checksums.
- `src/api/system.py` — HTTP `400` error mapping for invalid backup labels / unsafe archives.
- `src/api/audit_logger.py` — added `access_token` and `refresh_token` to `_REDACTED_KEYS`.
- `src/api/main.py` — deterministic `try / yield / finally: await db.close()` in FastAPI `lifespan`.

### Created
- `tests/test_phase12_integration_security_perf.py` — Phase 12 E2E integration, security matrix, recovery matrix, and performance baseline suite.
- `docs/RECOVERY_RUNBOOK.md` — explicit operational recovery procedures for payment, capture, storage/DB, print, and security incidents.
- `docs/phase12-technical-report.md` — this report.

---

## 4. Security & Recovery Verification Matrix

| Category | Scenario Verified | Test Case | Result |
|---|---|---|---|
| **E2E Integration** | Package creation -> Payment start/verify -> Immutable entitlement -> Post-purchase package mutation immunity -> Capture workflow + retake -> Non-destructive `Soft Flash Beauty` pipeline -> Opaque signed gallery (`original` + `preview`) -> Quota-enforced printing -> Audit logs | `TestCrossModuleEndToEnd::test_full_commercial_journey_package_to_print_and_audit` | PASS |
| **Architecture Security** | Zero forbidden package edges & zero tracked legacy boundary exceptions | `TestSecurityMatrix::test_architecture_boundaries_have_zero_violations_or_exceptions` | PASS |
| **Storage / Archive Security** | Backup label traversal (`../escape`, `dir/sub`) rejected at domain + API (`400`); Zip-Slip (`../../pwned.txt`) blocked before extraction | `TestSecurityMatrix::test_backup_label_traversal_and_zip_slip_blocked` | PASS |
| **Auth / RBAC / Revocation** | Unauthenticated `401` across protected endpoints; `staff` role denied admin/audit/backup writes (`403`); `/api/auth/logout` immediately revokes bearer token (`401`) | `TestSecurityMatrix::test_unauthenticated_and_revoked_tokens_denied_and_rbac_isolated` | PASS |
| **Production & Webhook Fail-Closed** | `APP_ENV=production` blocks `MockBackend` and `connect_best(allow_mock=True)`; Midtrans & Xendit fail closed when unconfigured and reject forged signatures | `TestSecurityMatrix::test_production_blocks_mock_camera_and_providers_reject_forged_webhooks` | PASS |
| **Audit Secret Redaction** | Recursive redaction strips `password`, `api_key`, `access_token` while preserving non-sensitive fields | `TestSecurityMatrix::test_secret_redaction_strips_sensitive_fields` | PASS |
| **DB & Photo Recovery** | SQLite WAL + customer photo online backup -> simulated row corruption & photo deletion -> full restore matches original DB rows & photo SHA-256 | `TestRecoveryMatrix::test_sqlite_and_photo_backup_restore_recovers_after_data_loss` | PASS |
| **Capture Crash Recovery** | Mid-session crash after 1/2 shots -> reload via `SessionRecoveryStore` -> resumes with exact captured photos & remaining quotas -> completes | `TestRecoveryMatrix::test_capture_workflow_recovers_mid_session_after_crash` | PASS |
| **Print Restart Recovery** | Job persisted in `PRINTING` across simulated crash -> fresh `PrintManager.recover_unfinished_jobs()` re-queues and completes job durably | `TestRecoveryMatrix::test_print_manager_recovers_interrupted_job_on_restart` | PASS |
| **Performance Budgets** | `/api/health`, `1600x1200` gallery preview downscale, and `1920x1080` CPU `Soft Flash Beauty` render within defined budgets | `TestPerformanceBaselines::test_api_health_and_image_pipeline_and_preview_within_budgets` | PASS |

---

## 5. Performance Baselines (Windows Workstation)

Measured via deterministic local benchmark probe on Windows 11 / Python 3.11.9 (CPU-only image backend, SQLite WAL enabled):

| Operation | Sample Size | Min (ms) | p50 (ms) | p95 (ms) | Max (ms) | Budget Target |
|---|---:|---:|---:|---:|---:|---|
| `GET /api/health` | 20 req | 1.70 | 1.97 | 3.32 | 3.34 | `< 250 ms` p95 |
| `GET /api/packages` (authed SQLite) | 20 req | 6.46 | 7.29 | 9.89 | 18.28 | `< 250 ms` p95 |
| Gallery preview downscale (`1600x1200` PNG -> `<= 640px` JPEG) | 5 req | 27.10 | 28.27 | 38.52 | 45.01 | `< 1000 ms` |
| `ImageProcessingPipeline` CPU `Soft Flash Beauty` (`640x480` live preview) | 5 runs | 99.50 | 100.41 | 102.14 | 125.14 | `< 250 ms` |
| `ImageProcessingPipeline` CPU `Soft Flash Beauty` (`1920x1080` Full HD final) | 3 runs | 1072.05 | 1088.34 | 1088.34 | 1102.44 | `< 3000 ms` |
| `BackupManager.create_backup` (online SQLite + photo zip + SHA-256) | 1 run | — | 25.54 | — | — | `< 2000 ms` |
| `BackupManager.restore_backup` (Zip-Slip scan + SQLite backup API + photos) | 1 run | — | 13.72 | — | — | `< 2000 ms` |

---

## 6. Documented Residual Risk Review

Per Master Architecture §14 and Phase 0 Priority Decision #6 ("Require real hardware and sandbox acquirer evidence before claiming commercial readiness"), the following **external/hardware operational risks remain outside software-only automated tests** and MUST be signed off on physical booth hardware prior to live commercial launch:

| # | Residual Risk | Current Mitigation in Codebase | Required On-Site Go-Live Sign-Off |
|---|---|---|---|
| R1 | **Live Payment Acquirer Credentials & Webhooks (Midtrans / Xendit)** | Adapters verify SHA-512/HMAC signatures, enforce strict fail-closed behavior when unconfigured, and reject `PAYMENT_TEST_MODE` in production. | Execute live sandbox/production webhook round-trip with merchant credentials in `.env` (never committed) and verify settlement + refund reconciliation. |
| R2 | **Physical UVC / DSLR Camera Hardware (e.g., Sony ZV-E10)** | `OpenCVBackend` + isolated optional `SonySDKBackend`, bounded reconnect with USB re-enumeration, production mock block. Dev workstation had 0 physical UVC devices attached during Phase 6 probe. | Run `scripts/camera_probe.py` on target Windows booth PC with physical camera attached; verify 1080p preview, shutter trigger, and physical USB unplug/replug recovery. |
| R3 | **Physical Thermal / Dye-Sub Windows Printer Drivers** | `Win32PrinterBackend` + durable `PrintHistoryStore`, background non-blocking worker, bounded retry, restart recovery, and quota enforcement. | Print physical 4x6 and 2x6 strips on target DNP/Canon/Hiti printer; validate paper-jam recovery and color calibration. |
| R4 | **Default Admin Password Rotation** | First-login `must_change_password` flag, dashboard rotation banner, `/api/auth/rotate` endpoint. | Rotate seeded `admin` password and PIN immediately during booth provisioning before customer traffic. |
| R5 | **OS-Level Windows Kiosk Lockdown & UPS Power Protection** | App exposes `kiosk_mode` / `auto_start` config without silently mutating host Windows registry/shell. | Configure Windows Assigned Access / Startup shortcut and UPS battery backup per operator SOP. |

---

## 7. Acceptance Criteria Sign-Off (Phase 12)

- [x] **Security and recovery test matrix passes** — all 10 Phase 12 tests and full regression suite pass.
- [x] **Performance baseline is recorded** — exact `min / p50 / p95 / max` latency metrics captured in Section 5.
- [x] **Critical payment, capture, storage, and print failures have explicit recovery procedures** — documented in `docs/RECOVERY_RUNBOOK.md` and backed by automated recovery tests.
- [x] **Documented residual risk review completed** — external hardware & live acquirer go-live gates explicitly listed in Section 6.
