# Xinoobie Photobooth — Dependency Rationale & Environment Notes

This document preserves the dependency rationale previously embedded inside `requirements.txt`, keeping `requirements.txt` strictly machine-parseable for `pip install -r requirements.txt` on a clean workstation.

## Core Runtime Dependencies

| Package | Purpose | Notes |
|---|---|---|
| `PySide6` | Desktop GUI framework (Qt 6) | Touchscreen friendly, fullscreen Windows kiosk support |
| `opencv-python-headless` | Camera capture & image processing | Headless build avoids GUI driver conflict in headless/CI tests |
| `Pillow` | Image compositing, overlays, previews | Complementary to OpenCV |
| `numpy` | Array operations for imaging/beauty pipeline | Required by OpenCV |
| `pypng` | PNG utilities | Lightweight PNG encoding |
| `fastapi` + `uvicorn` | Local REST API backend | Serves admin dashboard & future multi-booth clients |
| `pydantic` + `python-multipart` | Request/response validation & file uploads | Used across FastAPI routes |
| `sqlalchemy` + `aiosqlite` + `greenlet` | Async SQLite ORM | Local-first; swappable to PostgreSQL later |
| `qrcode` | QR code generation for digital delivery | Signed/expiring gallery URLs |
| `python-dotenv` | Environment variable loading | Keeps secrets outside source control |
| `PyYAML` + `toml` | Optional config file formats | Supported by `app_core.config` |
| `screeninfo` + `psutil` | Display & system inspection | Windows booth diagnostics |
| `requests` | HTTP client utilities | Updater / scripts |
| `pygrabber` (Windows only) | Friendly UVC camera names | Optional Windows DirectShow helper |

## Packaging & Testing Dependencies

- **Packaging:** `pyinstaller>=6.3.0` (Windows standalone bundle, paired with NSIS installer)
- **Testing:** `pytest`, `pytest-asyncio`, `pytest-cov`, `httpx`, `responses`, `freezegun`

## Notes

- Unused legacy entries (`pylzma`, `cleaner`) were removed from `requirements.txt` because no module in `src/` or `tests/` imports them and `pylzma` breaks clean Windows installs without a C compiler.
- Sony Camera Remote SDK is intentionally excluded until Phase 6 vendor SDK/license validation; the application operates cleanly on OpenCV UVC.

## Clean Workstation Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Admin dashboard
cd src\admin_dashboard
npm install
npm run build
```
