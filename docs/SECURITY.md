# Xinoobie Photobooth — Security Architecture & Controls

> Implements Master Prompt §8, §9, §14, and Phase 3 / Phase 5 / Phase 9 / Phase 12 security guarantees.

---

## 1. Authentication, Authorization & Session Security

- **4-Role RBAC Hierarchy** (`src/app_core/security.py`, `src/api/auth.py`):
  - `owner` (level 4) > `admin` (level 3) > `creative_operator` (level 2) > `staff` / legacy `operator` (level 1).
  - Non-public API routes are uniformly protected via FastAPI dependency injection (`require_operator`, `require_creative`, `require_admin`, `require_owner`), enforced by automated full-route sweeps.
  - Anti-privilege-escalation guard prevents `admin` from creating or modifying `owner` accounts.
- **Token Management & Immediate Revocation**:
  - Signed bearer tokens include a unique `jti` claim.
  - `POST /api/auth/logout` persists revoked `jti` entries in `revoked_tokens.json`, immediately invalidating logged-out tokens across requests and staff-assist flows.
  - Seeded default `admin` carries `must_change_password = true`, surfaced in the Admin Dashboard with rotation via `POST /api/auth/rotate`.

---

## 2. Payment Security (PID-2 Option A — Single Active Provider)

- **Single Active Provider Policy**: Only one payment provider (`midtrans`, `xendit`, `simulation`, or `none`) may be active at a time (`src/payment_engine/providers.py:resolve_active_provider`, `GET/PUT /api/payment/config`). The system **never silently falls back** to another provider or simulation.
- **Fail-Closed Production Gating**:
  - Under `APP_ENV=production`, `simulation` is strictly rejected (`400` in API, `SimulationNotAllowedError` in domain).
  - Unconfigured providers fail closed (`ProviderNotConfiguredError`) and reject all webhooks (`verify_signature -> False`).
- **Cryptographic Webhook & Polling Verification**:
  - Midtrans: official `SHA-512(order_id + status_code + gross_amount + server_key)` and keyed HMAC-SHA512.
  - Xendit: `x-callback-token` and keyed HMAC-SHA256 (unkeyed SHA-256 rejected).
  - Server-side auto-polling (`POST /api/payment/{session_id}/poll`) independently verifies Midtrans `gross_amount` and `currency` before invoking the idempotent settlement lifecycle.
  - Frontend "Continue" button cannot bypass live Midtrans QRIS verification (`PaymentScreen._on_pay`).
- **Secret Handling**: Payment keys (`MIDTRANS_SERVER_KEY`, `XENDIT_API_KEY`, `XENDIT_WEBHOOK_TOKEN`) are read exclusively from environment variables (`.env` gitignored) and never stored in frontend code, SQLite, or audit logs.

---

## 3. Gallery, File Storage & Backup Security

- **Opaque Signed Tokens & Share Codes** (`src/qr_engine/`, `src/api/delivery.py`):
  - Customer gallery URLs expose opaque gallery IDs, random 6-character share codes, and HMAC-signed tokens — **never** local filesystem paths.
  - Cross-gallery tokens, invalid passwords, deactivated galleries, and expired links are denied (`401` / `410`).
  - Public gallery endpoints enforce sliding-window per-IP rate limiting (`429 Too Many Requests`).
  - Mobile HTML gallery escapes all dynamic values via `html.escape()` to prevent XSS.
- **Path Traversal & Zip-Slip Protection**:
  - All file-serving and creative upload paths enforce strict `Path.resolve().is_relative_to(root)` containment (`delivery.py`, `printing.py`, `creative.py`).
  - `BackupManager` (`src/storage_engine/backup.py`) restricts labels to `^[A-Za-z0-9_-]{0,64}$`, validates every ZIP member against `tmp.resolve()` prior to extraction (Zip-Slip protection), and emits SHA-256 archive digests.

---

## 4. Camera Production Guard, Audit Logging & Package Boundaries

- **Production Camera Guard**: `APP_ENV=production` blocks `MockBackend`, `MockCamera`, and `connect_best(allow_mock=True)`.
- **Redacted Audit Logs**: `src/api/audit_logger.py` recursively redacts `password`, `password_hash`, `pin`, `token`, `access_token`, `refresh_token`, `secret`, `authorization`, `api_key`, and `server_key` to `[REDACTED]`. Every HTTP response includes `X-Correlation-ID`.
- **AST Dependency Boundaries**: `src/app_core/boundaries.py` enforces clean architectural layering with `0` violations and `0` tracked legacy exceptions.
