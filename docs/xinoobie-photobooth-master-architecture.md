# Xinoobie Photobooth — Master Architecture Report

**Document status:** Phase 0 (Repository Inspection and Architecture Design)  
**Date:** 2026-12-16  
**Repository:** `D:\PERCODINGAN AI\Xinoobie-Photobooth`  
**Working branch:** `feature/d3-2-phase1-safety-fence`

## 1. Repository Baseline

### 1.1 Repository classification

The repository is already a **partially implemented commercial application**, not an empty or prototype-only codebase.

Evidence of the existing implementation includes:

- A working PySide6 desktop entry point and a multi-screen customer flow.
- A React 18 + TypeScript + Vite administration dashboard.
- A FastAPI local backend with authentication, package, transaction, gallery, printing, and system routes.
- SQLAlchemy/SQLite persistence and a consolidated SQL schema.
- Camera, image-processing, frame, layout, payment, gallery, storage, printing, and session engine modules.
- Windows build and packaging scripts, including PyInstaller and NSIS.
- 412 Python tests passing in the baseline run.
- A successful production build of the administration dashboard.

The project also contains substantial previously recorded implementation and remediation history under `docs/`. This report therefore defines a consolidation and closure architecture rather than a greenfield replacement.

### 1.2 Baseline status

Before this report was created:

- Git reported branch `feature/d3-2-phase1-safety-fence`.
- The working tree contained untracked `.phase1-worktree/` and `nul`.
- Those items were not modified or deleted.
- No Ubuntu server, service, server configuration, or other environment outside the local Windows repository was changed.
- Existing project work was not overwritten.

### 1.3 Verified baseline commands

| Check | Result |
|---|---|
| `venv2\Scripts\python -m pytest tests\ -q` | `412 passed, 54 warnings` |
| `npm run build` in `src/admin_dashboard` | Successful; 109 modules transformed |

The baseline evidence establishes that the repository is suitable for Phase 0 analysis, but it does not by itself prove commercial hardware, external acquirer, or Windows installer readiness.

## 2. Product Architecture

### 2.1 Architectural style

Use a **modular monolith** as the initial product architecture:

```text
PySide6 desktop shell
    |
    +-- Customer interface
    +-- Staff-assisted interface
    |
    +-- Shared application services
            |
            +-- Session state and entitlement
            +-- Payment orchestration
            +-- Camera abstraction
            +-- Image processing
            +-- Frame/layout editor
            +-- Printing queue
            +-- Gallery/QR delivery
            +-- Storage/backup
            |
FastAPI local API <-> SQLite <-> local filesystem
    |
React administration dashboard
```

Keep this modular monolith for local Windows deployment. Avoid introducing Electron or microservices because the repository already uses a verified PySide6 desktop application and FastAPI/React admin architecture. Electron should be treated as a migration option only if a future requirement makes Qt unsuitable.

The desktop application and React admin both communicate with domain services and FastAPI. Business rules must not live in Qt widgets or React components.

### 2.2 Operating modes

Both self-service and staff-assisted modes must use:

- The same payment verification service.
- The same entitlement snapshot.
- The same session quota engine.
- The same capture and editing engine.
- The same printing and gallery services.

The UI mode determines interaction and available controls, not the rules that authorize a session.

## 3. Technology Stack Recommendation

### 3.1 Retain

| Concern | Recommended existing stack | Reason |
|---|---|---|
| Desktop UI | PySide6 / Qt 6 | Touchscreen-friendly, full-screen Windows support, existing implementation |
| API | FastAPI / Uvicorn | Local REST API, existing route modules, future central deployment |
| Database | SQLite + SQLAlchemy async | Local-first, low operational overhead, existing migrations |
| Admin UI | React 18 + TypeScript + Vite | Existing build, clean separation from desktop UI |
| Imaging | OpenCV, Pillow, NumPy | Existing CPU pipeline and beauty processing |
| QR | `qrcode` plus signed/expiring access | Existing QR delivery implementation |
| Packaging | PyInstaller + NSIS | Existing verified Windows build scripts |

### 3.2 Add or complete

- Typed provider adapters for Midtrans and Xendit.
- Structured payment and entitlement repository contracts.
- Explicit migration tooling and migration history.
- A worker-based printing queue and durable job storage.
- Test-only camera/image backends.
- Centralized structured application observability.
- Optional GPU acceleration isolated behind an image processor interface.

### 3.3 Future migration

- SQLite can remain local and become a read/cache store if centralized PostgreSQL is adopted.
- The FastAPI API can remain the boundary for desktop and admin clients.
- PostgreSQL, object storage, and multi-booth coordination require explicit deployment approval and should not be activated in this phase.

## 4. Module Breakdown

### 4.1 Existing domain modules

| Module | Responsibility | Phase 0 assessment |
|---|---|---|
| `customer_interface` | Qt customer/staff screens | Implemented; needs quota/entitlement integration review |
| `admin_dashboard` | React administration UI | Implemented core pages; requires feature-completeness matrix |
| `api` | FastAPI routes and schemas | Implemented; cross-route authorization and contract review required |
| `app_core` | Config, security, logging, updater | Implemented; secret and environment validation required |
| `database` | SQLAlchemy models, migrations, SQLite | Implemented; migration and entitlement schema gaps require audit |
| `camera_engine` | Camera discovery and capture abstractions | OpenCV adapter exists; vendor SDK adapters are future work |
| `image_processing_engine` | Filters, beauty, editor, composition | Implemented substantial processing; GPU optional |
| `frame_engine` | Frame metadata and assets | Implemented basic module; admin asset workflow requires closure |
| `layout_engine` | Photo strip/layout composition | Implemented basic module |
| `payment_engine` | Provider, lifecycle, reconciliation | Implemented abstractions and advanced lifecycle work; real providers need credentials and sandbox verification |
| `qr_engine` | QR and access controls | Implemented signed/expiring gallery support |
| `storage_engine` | Local storage, backup, upload queue | Implemented substantial support |
| `printing_engine` | Printer detection, queue, preview, history | Implemented substantial support; hardware certification remains |
| `photo_session_engine` | Session lifecycle | Implemented core state services; entitlement enforcement review required |

### 4.2 Required package boundaries

```text
src/
  desktop/
  application/
  domains/
    sessions/
    packages/
    payments/
    cameras/
    processing/
    galleries/
    printing/
  infrastructure/
    sqlite/
    acquirers/
    printers/
    storage/
  api/
  interfaces/
```

The exact directories may be introduced incrementally; the objective is to prevent UI, database, and hardware-specific code from becoming transitive dependencies.

## 5. Database Design Proposal

### 5.1 Existing core entities

The current schema already contains users, roles, sessions, packages, session photos, frames, filters, layouts, transactions, printers, print jobs, galleries, vouchers, and system settings.

Retain SQLite for initial commercial deployment, with WAL mode, controlled write transactions, foreign-key enforcement, and idempotent migrations.

### 5.2 Required entitlement snapshot

Every successful payment must create an immutable entitlement record containing the purchased package snapshot:

```text
entitlements
  id
  entitlement_id
  session_id
  transaction_id
  package_id
  package_snapshot_json
  capture_quota
  retake_quota
  duration_seconds
  print_quota
  allowed_filters_json
  allowed_frames_json
  allowed_effects_json
  gallery_entitled
  gallery_expires_at
  created_at
  revoked_at
```

Package edits must never mutate existing entitlement snapshots. Runtime authorization must read the entitlement, not the current package row.

### 5.3 Additional lifecycle tables

The master design should include or verify:

- `payment_events`: provider event id, provider identity, raw hash/signature outcome, and processing state.
- `audit_logs`: actor, action, entity, before/after state, and UTC timestamp.
- `creative_assets`: type, metadata, file hash, version, and enabled state.
- `camera_devices`: stable device identity, backend, resolution, and reconnect state.
- `print_queue_items`: durable job state, retries, and terminal state.
- `backups`, `restore_history`, and `app_recovery_events` where operational requirements justify them.

### 5.4 Migration policy

- Forward-only named migrations.
- Migration version table.
- Destructive operations require backup and an explicit restore plan.
- Package/entitlement data migration must preserve historical values.
- Test migration from the latest known legacy database to the target schema.

## 6. API Design Proposal

### 6.1 API principle

FastAPI is the server-side authority for:

- Authentication and authorization.
- Package validation.
- Payment verification and webhook processing.
- Entitlement creation and quota enforcement.
- Gallery access authorization.
- Printing job creation and management.
- Audit events and operational configuration.

The Qt and React frontends are untrusted clients.

### 6.2 Route domains

| Domain | Example routes |
|---|---|
| Auth | `/api/auth/login`, `/api/auth/session`, `/api/auth/logout`, `/api/auth/password` |
| Sessions | `GET/POST/PATCH /api/sessions` |
| Packages | `GET/POST/PUT /api/packages` |
| Entitlements | `GET /api/entitlements/{session_id}`, internal issuance only |
| Payments | create order, reconcile, refund, provider webhook |
| Galleries | public signed download, admin management |
| Printing | printer discovery, preview, job create/list/retry |
| Creative assets | frame, sticker, text preset, LUT asset management |
| Camera | discovery/status/configuration |
| System | settings, backup, restore, retention |
| Audit | paginated audit and security events |

### 6.3 Contract rules

- Pydantic models for every request and response.
- UTC timestamps.
- Cursor or bounded page pagination for large lists.
- Stable error envelopes.
- Correlation IDs for payment, print, session, and webhook operations.
- Idempotency keys for order creation and state-changing operations.
- No frontend endpoint may mark a transaction paid or create an entitlement.

## 7. Frontend Navigation Structure

### 7.1 Customer desktop flow

1. Welcome
2. Language and operating mode
3. Package selection
4. Layout/frame preselection where applicable
5. Payment and server verification
6. Entitlement activation
7. Camera preview
8. Countdown and capture
9. Retake and quota check
10. Photo selection
11. Creative editor
12. Final preview
13. QR/gallery delivery
14. Optional printing
15. Thank-you and reset

The UI must reflect entitlement quotas even if a user navigates backward or reaches the flow through staff assistance.

### 7.2 Staff interface

Staff screens should share customer screens but expose assistance controls such as restart, retake recovery, printer retry, and transaction lookup, subject to RBAC.

### 7.3 Admin dashboard

- Overview
- Revenue and analytics
- Sessions
- Transactions and reconciliation
- Packages and entitlements
- Cameras and hardware
- Filters and effects
- Frames, stickers, layouts, logos, and LUT assets
- Galleries and delivery
- Printers and print history
- Users and roles
- System settings
- Audit logs
- Backup and restore

## 8. Camera Integration Architecture

### 8.1 Abstraction

All UI code uses `CameraManager`, while individual cameras implement the existing `Camera` and `CameraBackend` abstractions.

Required adapters:

- OpenCV/UVC webcam.
- Future DSLR/mirrorless SDK adapter.
- Sony Camera Remote SDK adapter, including ZV-E10 only after SDK/license validation.
- Mock camera for deterministic tests.

Sony support must remain optional. The application must work on the OpenCV adapter if no Sony SDK is available.

### 8.2 Hardware lifecycle

- Discovery and stable device identity.
- Backend registration.
- Best-camera and preferred-camera selection.
- Preview start/stop.
- Fresh-frame capture.
- Resolution selection.
- Reconnection and fallback policy.
- Shutdown and device release.
- Capability checks instead of assuming autofocus/exposure support.

### 8.3 Acceptance constraint

Mock fallback must be disabled in production. A customer-facing session must never receive synthetic photos as the result of a disconnected camera.

## 9. Payment Architecture

### 9.1 Provider boundary

Implement one provider-neutral orchestrator and one adapter per provider:

```text
PaymentClient
  -> active provider adapter
  -> Midtrans sandbox adapter
  -> Xendit sandbox adapter
  -> simulation adapter (test mode only)
```

### 9.2 Verification lifecycle

1. Create order with server-side amount, currency, package, and session identity.
2. Return QR/checkout information only after provider validation.
3. Receive webhook over a public or local loopback route according to deployment model.
4. Verify signature and provider identity.
5. Validate amount, currency, transaction identity, and expected session/package.
6. Persist event idempotently.
7. Transition transaction once to a terminal paid state.
8. Create an immutable entitlement snapshot.
9. Activate the session.

Frontend confirmation or polling alone must never grant entitlement.

### 9.3 Reconciliation and lifecycle

Support pending, paid, failed, cancelled, expired, refunded, and reconciliation states. Implement late webhook handling, replay protection, retryable reconciliation, and an explicit refund lifecycle.

Real credentials must remain outside source control and outside test configuration. Development uses test/sandbox mode only.

## 10. Storage Architecture

### 10.1 Local layout

Use application data paths that distinguish:

- Original photos.
- Processed photos.
- Final layouts.
- Temporary preview files.
- QR and gallery assets.
- Frames, stickers, logos, and LUT assets.
- Backups.
- Logs.
- Crash and recovery state.

Paths, especially customer-facing paths, must never appear in QR or public URL content.

### 10.2 File integrity

- Atomic writes.
- Hash validation where practical.
- Image type and dimension validation.
- Upload queue with backoff and terminal states.
- Retention policy for customer photos.
- Consistent backup and restore of database plus selected assets.
- Windows-safe path handling for long and non-ASCII paths.

## 11. Security Architecture

### 11.1 Authentication and authorization

- PBKDF2 password/PIN storage, with secrets never stored in plaintext.
- Signed expiring bearer sessions for the API.
- RBAC roles: Owner, Administrator, Staff, and Creative Operator.
- Route-level enforcement for admin operations.
- Session logout and rotation.
- First-login credential change for the seeded administrator.

### 11.2 Data and payment protection

- Provider secrets loaded from environment or protected local configuration.
- Webhook signature verification.
- Transaction, entitlement, and payment-event idempotency.
- Input validation and file validation.
- Path traversal protection.
- Gallery access tokens and password protection.
- Audit events for sensitive operations.
- No SQL, payment, token, or filesystem path secrets in UI logs.

### 11.3 Operational reliability

- Fail closed for missing live payment credentials.
- Safe application shutdown.
- Camera and printer disconnection handling.
- Database backup before destructive migrations.
- Correlated application, payment, print, and recovery logs.
- Recovery behavior for interrupted sessions and print jobs.

## 12. Development Roadmap

The master prompt's phase plan is retained. Phase 0 does not authorize the next phase.

| Phase | Scope | Primary gate |
|---|---|---|
| 0 | Repository inspection and architecture report | Report accepted |
| 1 | Foundation and application structure | Clean build, tests, explicit package boundaries |
| 2 | SQLite models, migrations, and backend API | API contract tests and migration tests |
| 3 | Authentication and administration foundation | RBAC and audit tests |
| 4 | Package and immutable entitlement | Entitlement snapshot and package-change tests |
| 5 | Payment lifecycle and provider abstraction | Signature, amount, idempotency, refund and reconciliation tests |
| 6 | Camera engine | Mock and real UVC evidence, reconnection tests |
| 7 | Capture workflow | State, quota, countdown, retake and recovery tests |
| 8 | Creative and image-processing engine | Original preservation and deterministic preview/output tests |
| 9 | Gallery and QR sharing | Signed access, expiration, download and storage tests |
| 10 | Printing engine | Queue, retry, preview, history and printer error tests |
| 11 | Customer/staff workflows | Touchscreen end-to-end and staff authorization tests |
| 12 | Integration, security, performance, recovery | Full suite and documented risk review |
| 13 | Windows packaging and release | Installer, portable build, rollback and launch evidence |

Each approved implementation phase must produce:

1. Scope.
2. Architecture decisions.
3. Implementation plan.
4. Files created or modified.
5. Automated tests.
6. Acceptance criteria.
7. Technical report.
8. A Git checkpoint limited to that phase's changes.

## 13. Acceptance Criteria per Phase

### Phase 0

- Repository, dependencies, Git state, existing functionality, and baseline tests inspected.
- Master architecture report produced.
- No implementation phase started.
- No server or external environment modified.

### Phase 1

- Project structure builds from a clean workstation.
- Desktop and API entry points launch.
- React dashboard builds.
- Baseline tests remain green.
- No secret or generated environment is committed.

### Phase 2

- Database migration is repeatable and reversible where required.
- API schemas validate input and serialize domain state.
- API behavior tests pass.

### Phase 3

- Authentication rejects invalid credentials.
- Every admin route is role-protected.
- Audit-sensitive actions create audit records.

### Phase 4

- Payment success creates exactly one entitlement.
- Package updates do not alter purchased entitlements.
- Capture, retake, duration, print, filter, frame, effect, and gallery rules are enforced.

### Phase 5

- Signatures are verified and invalid webhooks return rejected.
- Amount/currency/session/provider identity mismatches are rejected.
- Duplicate events create no duplicate entitlement or charge.
- Sandbox providers only operate in explicit test mode.

### Phase 6

- UVC discovery and capture work in test evidence.
- Mock adapter is never enabled in production.
- Reconnection and device-loss behavior are verified.
- Vendor SDK adapters are isolated and optional.

### Phase 7

- End-to-end capture sequence follows purchased quotas.
- Retake, timeout, cancellation, and recovery behavior are deterministic.

### Phase 8

- Originals remain unchanged.
- Preview and final processing use a shared implementation.
- CPU fallback works.
- Intensity and overlay operations are non-destructive.

### Phase 9

- Gallery links contain opaque signed access data, not filesystem paths.
- Expired or unauthorized access is denied.
- Original and preview delivery are differentiated.

### Phase 10

- Print jobs persist and survive application restart.
- Retries are bounded and observable.
- Printer failures do not block the Qt UI.
- Print quota is enforced.

### Phase 11

- Customer and staff flows share entitlement/payment/session logic.
- Touch targets and navigation work at target Windows resolutions.
- Staff permissions are enforced.

### Phase 12

- Security and recovery test matrix passes.
- Performance baseline is recorded.
- Critical payment, capture, storage, and print failures have explicit recovery procedures.

### Phase 13

- PyInstaller application launches on a clean Windows environment.
- NSIS or portable package installs/launches and can be removed cleanly.
- Build metadata, rollback, and release checksum are produced.

## 14. Risks and Dependencies

| Risk | Impact | Mitigation |
|---|---|---|
| Real payment SDKs are not configured or validated | Payment production readiness cannot be asserted | Sandbox-only Phase 5, adapter contracts, credentials outside source |
| Sony ZV-E10 SDK licensing/availability | Vendor-specific control and capture may be unavailable | UVC abstraction and optional Sony adapter |
| SQLite concurrency and future multi-booth deployment | Locking or data consistency risk | Local write discipline, migrations, future PostgreSQL boundary |
| Existing implementation exceeds the old roadmap and may contain feature gaps | Closure work can duplicate or miss requirements | Create a complete traceability matrix before Phase 1 |
| Customer asset and photo storage growth | Disk exhaustion and retention/privacy risk | Quotas, retention policy, backup monitoring, cleanup |
| Printer vendors differ in Windows behavior | Print jobs fail or render incorrectly | Printer abstraction and hardware acceptance matrix |
| GPU acceleration varies | Preview performance and output mismatch | CPU fallback and shared processing pipeline |
| Untracked worktree files | Accidental overwrite or scope pollution | Use isolated worktrees and explicit file lists |
| External live services or server configuration | Unsafe deployment risk | No deployment or server operations without separate approval |

## 15. Priority Decisions Before Phase 1

Phase 0 recommends the following decisions be confirmed explicitly before implementation resumes:

1. Keep PySide6 rather than migrate to Electron.
2. Keep FastAPI and SQLite for the first local commercial release.
3. Treat the existing implementation as the base, and fill gaps through traceability rather than rebuilding.
4. Require an immutable entitlement snapshot before any capture session activation.
5. Make camera and payment providers optional/adaptable rather than fixed to one vendor.
6. Require real hardware and sandbox acquirer evidence before claiming commercial readiness.
7. Keep `.phase1-worktree/` and `nul` outside the Phase 1 change scope until the repository owner decides their disposition.

## 16. Phase 0 Technical Report

### Scope completed

- Inspected repository structure and Git status.
- Identified existing desktop, API, database, admin, engine, test, and packaging functionality.
- Reviewed core architecture and technical dependencies.
- Reviewed existing roadmap and implementation history.
- Ran the Python test suite and React dashboard build.
- Defined the target consolidation architecture.

### Files created or modified

- Created `docs/xinoobie-photobooth-master-architecture.md`.

### Implementation started

No implementation has started.

### Stop condition

Phase 0 is complete and waiting for explicit approval to begin Phase 1.
