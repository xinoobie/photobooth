# Xinoobie Photobooth — Test & Verification Report

> Per Master Prompt §15, all evidence below clearly distinguishes **Unit/Mock**, **Simulation**, **Hardware**, and **Production Integration** verification.

---

## 1. Verification Matrix by Category

| Category | Scope Covered | Execution Mode | Status |
|---|---|---|---|
| **Unit & Domain Tests** | Entitlement 8-rule snapshot immutability, capture workflow state machine, 19 algorithmic filters + before/after + Boomerang GIF generator + CPU fallback, PID-2 single provider enforcement, RBAC & PIN verification & secret redaction, SQLite WAL/FK migrations & rollback, Cloudflare Quick Tunnel URL extraction, release manifest/SHA-256 verification | Automated (`pytest`, isolated `tmp_path` DBs) | **PASS** |
| **API & Cross-Module Integration** | FastAPI contracts, auth/RBAC sweep, Midtrans Core API v2 HTTP contract (mocked transport), `/api/payment/{id}/start` & `/poll`, gallery share code + animated GIF preview + ZIP archive + rate limiting + mobile HTML, direct PNG frame upload & creative assets API, public kiosk package catalog, print restart recovery & quota enforcement | Automated (`TestClient` + isolated SQLite + mocked HTTP transport) | **PASS** |
| **Desktop UI & Headless E2E** | PySide6 19-screen bootstrap, multi-resolution (`1920x1080`, `1366x768`, `1080x1920`), `StaffAssistController` RBAC flows, `PaymentScreen` Midtrans auto-polling, voucher & PIN operator unlock, studio flash overlay, live mirror toggle, scrollable 19-filter UI, Before/After toggle, full pay-before-capture session UI flow | Automated (`QT_QPA_PLATFORM=offscreen`) | **PASS** |
| **Packaging & Clean-Room Launch** | PyInstaller 6.22.3 one-folder build, `XinoobiePhotobooth-Portable-1.1.0.zip` extraction to clean directory (no `PYTHONPATH`), frozen `XinoobiePhotobooth.exe --smoke-test` (`frozen: true`, `19` screens), clean deletion, `SHA256SUMS.txt` verification | Executed locally on Windows 11 x64 | **PASS** |
| **Admin Dashboard Build** | TypeScript strict compilation (`tsc -b`) + Vite production bundle (16 pages including Filter, Template, and Payment Management) | Executed locally (`npm run build`) | **PASS** |
| **Physical Hardware Tests** | Physical UVC/Sony ZV-E10 camera capture & physical thermal/dye-sub printer output | **Not yet executed** (0 physical booth cameras/printers attached on dev host; UVC probe verified `OpenCVBackend` discovery = `[]`) | **PENDING ON-SITE** |
| **Live Financial Integration** | Real Midtrans Production QRIS settlement & refund with live merchant credentials | **Not yet executed** (no live merchant credentials committed or authorized on dev host) | **PENDING ON-SITE** |

---

## 2. Performance Baselines (Windows 11 x64, Python 3.11.9)

| Benchmark | p50 | p95 | Target Budget |
|---|---:|---:|---|
| `GET /api/health` (20 req) | 1.97 ms | 3.32 ms | `< 250 ms` |
| `GET /api/packages` (20 req, authed SQLite) | 7.29 ms | 9.89 ms | `< 250 ms` |
| Gallery preview downscale (`1600x1200` -> `<= 640px` JPEG) | 28.27 ms | 38.52 ms | `< 1000 ms` |
| CPU `Soft Flash Beauty` (`640x480` preview) | 100.41 ms | 102.14 ms | `< 250 ms` |
| CPU `Soft Flash Beauty` (`1920x1080` Full HD final) | 1088.34 ms | 1088.34 ms | `< 3000 ms` |
| Online SQLite + photo backup create / restore | 25.54 ms / 13.72 ms | — | `< 2000 ms` |

---

## 3. How to Re-Run Full Verification

```powershell
# Full Python automated test suite
$env:PYTHONPATH = "src"
$env:QT_QPA_PLATFORM = "offscreen"
venv2\Scripts\python.exe -m pytest tests/ -q

# React Admin Dashboard TypeScript & Vite production build
npm --prefix src/admin_dashboard run build

# Release checksum verification (after scripts/build_app.py --portable)
venv2\Scripts\python.exe scripts/release_manifest.py --dist dist --verify
```
