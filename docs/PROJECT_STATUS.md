# Xinoobie Photobooth — Project Status

- **Last Updated**: 2026-12-30
- **Active Branch**: `main` (v1.1.0 Commercial Polish)
- **Architecture Stack**: PySide6 (Qt 6) Desktop Kiosk + FastAPI Backend + SQLite (WAL) + OpenCV/Pillow Image Engine + React/TypeScript Admin Dashboard + Cloudflare Public QR Tunnel + PyInstaller/Portable Windows Packaging
- **Automated Verification**: All automated unit, integration, security, recovery, and UI smoke suites passing (`513 passed, 0 failed`), React Admin Dashboard production build clean, PyInstaller clean-room launch verified.

---

## 1. Consolidation Roadmap Status (Phases 0–13 + Master Prompt Alignment)

| Phase | Scope | Status | Primary Evidence |
|---|---|---|---|
| Phase 0 | Discovery, audit & master architecture | Complete | `docs/xinoobie-photobooth-master-architecture.md` |
| Phase 1 | Foundation, package boundaries & traceability | Complete | `src/app_core/boundaries.py`, `docs/phase1-technical-report.md` |
| Phase 2 | SQLite WAL/FK, migrations & FastAPI contracts | Complete | `src/database/migrations.py`, `docs/phase2-technical-report.md` |
| Phase 3 | 4-role RBAC, token revocation & audit logs | Complete | `src/api/auth.py`, `src/api/audit.py`, `docs/phase3-technical-report.md` |
| Phase 4 | Package policies & immutable entitlements | Complete | `src/photo_session_engine/entitlement.py`, `docs/phase4-technical-report.md` |
| Phase 5 | Payment lifecycle, reconciliation & providers | Complete | `src/payment_engine/lifecycle.py`, `docs/phase5-technical-report.md` |
| Phase 6 | Camera engine, production guard & Sony SDK | Complete | `src/camera_engine/manager.py`, `docs/phase6-technical-report.md` |
| Phase 7 | Capture workflow state machine & crash recovery | Complete | `src/photo_session_engine/workflow.py`, `docs/phase7-technical-report.md` |
| Phase 8 | Non-destructive image pipeline & creative API | Complete | `src/image_processing_engine/pipeline.py`, `docs/phase8-technical-report.md` |
| Phase 9 | Opaque signed gallery, preview/original & QR | Complete | `src/qr_engine/manager.py`, `src/api/delivery.py`, `docs/phase9-technical-report.md` |
| Phase 10 | Durable printing engine, retries & print quota | Complete | `src/printing_engine/printer_manager.py`, `docs/phase10-technical-report.md` |
| Phase 11 | Customer/staff RBAC workflows & multi-resolution | Complete | `src/customer_interface/staff_controls.py`, `docs/phase11-technical-report.md` |
| Phase 12 | E2E, security, recovery runbook & perf baselines | Complete | `docs/RECOVERY_RUNBOOK.md`, `docs/phase12-technical-report.md` |
| Phase 13 | Windows PyInstaller/portable packaging & rollback | Complete | `scripts/release_manifest.py`, `docs/RELEASE_AND_ROLLBACK.md` |
| Alignment | Midtrans Core API v2 QRIS + auto-polling, 12 Master filters, PID-2 Option A, Gallery Share Code/ZIP/Rate Limit/Mobile UI, Admin Filter/Template/Payment pages | Complete | `tests/test_midtrans_qris_integration.py`, `tests/test_master_prompt_compliance.py` |
| v1.1 Polish | All 19 scrollable studio filters + Before/After toggle + studio shutter flash + live Mirror toggle + Boomerang GIF generator + Voucher & PIN Operator Unlock + PIN Kiosk Operator Menu + Korean-studio mobile gallery (Strip + GIF + HD + ZIP) + Direct PNG Frame Upload + Live DB-synced Kiosk Packages + Cloudflare Quick Tunnel | Complete | `tests/test_v11_commercial_polish.py`, `tests/test_public_tunnel.py` |

---

## 2. Explicit Remaining On-Site Commercial Go-Live Gates

Software implementation and automated testing are complete. Per Master Prompt §15 & §19, the following **physical hardware & live financial gates** require on-site sign-off before accepting live commercial customer payments:

1. **Physical Camera Hardware Test**: Validate live preview, shutter capture, and USB unplug/replug recovery on target Windows booth PC with physical UVC/DSLR camera (`scripts/camera_probe.py`).
2. **Physical Printer Hardware Test**: Print physical 4x6 and 2x6 strips on target Windows thermal/dye-sub printer and verify paper-jam recovery.
3. **Authorized Live Payment Transaction**: Configure merchant `MIDTRANS_SERVER_KEY` with `MIDTRANS_IS_PRODUCTION=true` and `APP_ENV=production` in `.env` (outside source control), execute one authorized real QRIS transaction (DANA/GoPay/M-Banking), and confirm settlement + refund.
4. **Initial Operator Provisioning**: Rotate default `admin` password/PIN immediately upon first login.
