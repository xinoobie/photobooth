# Xinoobie Photobooth — Operational Recovery Runbook

> **Scope**: Explicit incident recovery procedures for critical **Payment**, **Capture/Camera**, **Storage/SQLite**, **Printing**, and **Security/Auth** failures on local Windows commercial photobooth stations.

---

## 1. Payment Failures

### 1.1 Customer Paid at Acquirer, but Session Did Not Activate (Webhook Missed or Delayed)
1. **Verify transaction & session status** (Staff/Admin):
   - Query `GET /api/transactions` or open **Admin Dashboard → Transactions** using the customer's `order_ref` or `session_id`.
   - Check `GET /api/entitlements/{session_id}` (returns `404` if entitlement was not yet created).
2. **Trigger idempotent reconciliation**:
   - Call `POST /api/payments/{order_ref}/reconcile` (Admin/Operator) or trigger **Reconcile** in the dashboard.
   - Reconciliation queries the configured provider adapter (`transactions.provider_id`), validates amount/currency/provider identity, transitions the transaction to `paid`, and grants **exactly one** immutable `entitlements` record.
3. **Confirm idempotency**:
   - Re-running reconciliation or receiving a delayed duplicate webhook is safe and will never create a second entitlement or duplicate charge.

### 1.2 Invalid Webhook Signature or Amount/Currency Mismatch
1. **Expected behavior**: The payment engine rejects forged signatures, unknown providers, or mismatched amounts/currencies (`validation_outcome = rejected`) without activating the session.
2. **Action**:
   - Inspect `payment_events` and `GET /api/audit-logs` filtered by `X-Correlation-ID`.
   - Verify environment variables (`MIDTRANS_SERVER_KEY`, `XENDIT_WEBHOOK_TOKEN`) are configured outside source code and that `PAYMENT_TEST_MODE` is unset (`0`) in production.

### 1.3 Post-Payment Refund or Forced Cancellation
1. Admin issues refund via `POST /api/payment/{txn_id}/refund` (or `StaffAssistController.force_cancel_session` for admin-only cancellation).
2. Confirm entitlement is marked `revoked = true` via `GET /api/entitlements/{session_id}` so subsequent capture/print/gallery actions return `403 ENTITLEMENT_REVOKED`.

---

## 2. Capture & Camera Failures

### 2.1 USB / UVC Camera Disconnected Mid-Session
1. **Automatic behavior**: `CameraManager.reconnect_active()` retries direct reconnection with bounded backoff and re-enumerates USB/UVC backends by stable `device_id` / `display_name`. Under `APP_ENV=production`, mock fallback is strictly blocked.
2. **Operator action**:
   - Re-seat the USB cable / power-cycle the camera.
   - Verify camera health via **Admin Dashboard → Hardware** or `CameraManager.get_health()`.
   - If the customer missed a shot during disconnect, a staff member authenticates and uses **Staff Assist → Recover Retake** (`StaffAssistController.recover_retake`) rather than restarting payment.

### 2.2 Application Crash or Power Loss Mid-Capture
1. **Automatic checkpointing**: Every capture transition atomically writes recovery state to `SessionRecoveryStore` (`<data_dir>/recovery/<session_id>.json`).
2. **Recovery procedure**:
   - Relaunch the Xinoobie Photobooth application.
   - Load recoverable sessions via `SessionRecoveryStore.list_recoverable()` and restore via `store.load(session_id)` (`WorkflowState.RECOVERED`).
   - Call `workflow.resume_recovered()`:
     - If captures remain, routes to `READY` with **exact remaining capture & retake quotas** (no lost photos, no extra free shots).
     - If capture quota is already full, routes directly to `REVIEW` so the customer can finish editing/printing.

---

## 3. Storage & SQLite Database Failures

### 3.1 Routine & Pre-Maintenance Backup
1. **Create verified online snapshot** (safe while API/kiosk is running because it uses SQLite's online backup API):
   - Call `POST /api/backup` with `{"label": "pre_maintenance", "include_photos": true}` (Admin only).
   - Record the returned archive `name` and 64-character `sha256` checksum.
2. **Verify backup inventory**:
   - `GET /api/backups` lists all `backup-*.zip` archives with byte size and `sha256` digest.

### 3.2 Database Corruption or Accidental Data/Photo Loss
1. **Pause customer intake** (switch kiosk to maintenance / stop accepting new sessions).
2. **Identify last known-good backup** via `GET /api/backups` and confirm its `sha256` checksum.
3. **Execute restore**:
   - Call `POST /api/restore/{backup_name}` (Admin only).
   - `BackupManager.restore_backup()` validates archive paths (Zip-Slip protection), restores `xinoobie.db` and `delivery.db` via SQLite's backup API, and restores `photos/`.
   - Confirm `system.backup_restored` appears in `GET /api/audit-logs`.
4. **Verify integrity**:
   - Check `GET /api/health` returns `{"status": "ok", "database": "connected"}`.
   - Confirm recent sessions and entitlements load cleanly before reopening the booth.

### 3.3 Failed Schema Migration Rollback
1. Before running migrations, always take a `POST /api/backup` snapshot.
2. If a migration must be reverted, run `MigrationManager(db_path).rollback(target_version)` to execute registered `DOWN` SQL scripts and update `schema_versions`.
3. If the rollback itself encounters a filesystem error, restore the pre-migration SQLite snapshot from §3.2.

### 3.4 Disk Space Exhaustion
1. Verify retention window via `GET /api/settings/retention` (default `90` days; configurable via `PUT /api/settings/retention`).
2. Trigger retention cleanup via `POST /api/storage/cleanup` (Admin only); `BackupManager.prune()` automatically bounds backup archive count (`keep=10`).

---

## 4. Printing Engine Failures

### 4.1 Paper Jam, Offline Printer, or Spooler Error
1. **UI isolation**: Print jobs execute on a background worker thread; printer failures never freeze the PySide6 kiosk touchscreen.
2. **Automatic bounded retry**: Transient failures retry up to `max_attempts` (default `3`) with observable error details persisted in `PrintHistoryStore`.
3. **Operator action**:
   - Clear the paper jam / replenish media ribbon.
   - Authenticate as `staff`/`admin` and trigger **Retry Print** (`StaffAssistController.retry_print` or `POST /api/print/jobs/{job_id}/retry`).
   - Print quota is always enforced against the session's immutable entitlement (`PRINT_QUOTA_EXCEEDED` blocks unauthorized extra prints).

### 4.2 Interrupted Print Jobs After Application Restart
1. All jobs persist in `PrintHistoryStore` (`print_history.db`).
2. After restart, call `POST /api/print/recover` (or `PrintManager.recover_unfinished_jobs()`):
   - Unfinished `pending` / `printing` jobs under `max_attempts` are automatically re-queued and completed.
   - Jobs already at `max_attempts` transition cleanly to `failed` for manual staff review without infinite retry loops.

---

## 5. Security Incident & Forensic Response

1. **Immediate token invalidation**:
   - Compromised user logs out via `POST /api/auth/logout` (persisted in `revoked_tokens.json` by `jti`).
   - Admin deactivates the user via `PUT /api/users/{id}` (`is_active: false`) and rotates passwords (`POST /api/auth/rotate` or `POST /api/auth/change-password`).
2. **Forensic audit trail**:
   - Every HTTP request carries `X-Correlation-ID` in response headers and error envelopes.
   - Query `GET /api/audit-logs?action=...&user_id=...` (Admin/Owner only) to reconstruct who performed what action and before/after diffs (all secrets/tokens/passwords are automatically redacted to `[REDACTED]`).
