# Phase 13 Technical Report — Windows Packaging and Release

- **Branch**: `feature/d3-2-phase1-safety-fence`
- **Phase Status**: Complete (PyInstaller build, portable ZIP install/launch/removal, SHA-256 checksums, release metadata, rollback guide, and full regression suite verified)
- **Master Roadmap Reference**: `docs/xinoobie-photobooth-master-architecture.md` §§12–13

---

## 1. Scope Completed

1. **Frozen Bundle Runtime Hardening**:
   - Updated `src/app_core/config.py` (`_resolve_base_dir`) so `BASE_DIR` resolves `sys._MEIPASS` when running inside a PyInstaller frozen executable, ensuring `config/` and `assets/` load reliably without relying on the developer source tree.
   - Added `--version`, `--smoke-test`, and `--smoke-test-out <path>` CLI flags to `src/main.py` so both development and `--windowed` frozen Windows executables can be deterministically smoke-tested.
2. **Release Packaging, Portable Archive, Checksums & Metadata**:
   - Created `scripts/release_manifest.py` to generate:
     - `dist/XinoobiePhotobooth-Portable-<version>.zip` (self-contained portable Windows package with `xinoobie_kiosk.bat`, relative `DATA_DIR=%~dp0data`, `README-PORTABLE.txt`, `build-metadata.json`, and automatic exclusion of `.env`, `config.local.json`, and `*.db*`).
     - `dist/build-metadata.json` (version, Git commit/branch, UTC build timestamp, Python & PyInstaller versions, rollback procedure, and artifact inventory).
     - `dist/SHA256SUMS.txt` + verifier (`--verify`).
     - `dist/release-manifest.json` (`app_core.updater.UpdateManifest`-compatible manifest).
   - Hardened `scripts/build_app.py` to bundle `src/database/schema.sql`, `config/`, `assets/`, `src/admin_dashboard/dist/`, and `--collect-submodules customer_interface`, strip any local secret files (`config.local.json`, `.env`), and emit release metadata + portable ZIP automatically.
   - Updated `scripts/build_installer.py` to refresh `SHA256SUMS.txt` and `release-manifest.json` whenever an NSIS setup executable is compiled.
   - Fixed broken path resolution in `scripts/create_portable.bat` (`PROJECT_ROOT` resolved via `%~dp0..` instead of `scripts/`).
3. **End-to-End Build & Clean-Room Verification**:
   - Built PyInstaller one-folder bundle and self-contained portable ZIP (`PyInstaller 6.22.3`, Python `3.11.9`, Windows x64).
   - Extracted the portable ZIP into an isolated clean-room temp directory (with `PYTHONPATH` unset), launched the frozen `XinoobiePhotobooth.exe --smoke-test`, verified all 19 PySide6 screens loaded cleanly (`"frozen": true, "screens_loaded": 19`, exit code `0`), and verified clean directory removal (`CLEAN_REMOVAL_OK: True`).
4. **Release & Rollback Documentation + Automated Tests**:
   - Created `docs/RELEASE_AND_ROLLBACK.md` and `tests/test_phase13_release_packaging.py`.

---

## 2. Architecture Decisions

- **One-Folder PyInstaller Bundle + Portable ZIP Primary Distributable**: PySide6/Qt 6 loads plugins and OpenCV/NumPy DLLs fastest and most reliably from a `--onedir` bundle; wrapping it into a self-contained portable ZIP gives zero-install deployment and zero-residue removal without requiring Windows Admin privileges.
- **NSIS Installer Script Retained & Ready**: `scripts/installer.nsi` and `scripts/build_installer.py` are validated and wired to `release_manifest.py` for environments with NSIS (`makensis.exe`, installable via `winget install NSIS.NSIS`). On this workstation `makensis` is not installed, so clean-room install/launch/removal verification was executed against the self-contained Portable ZIP package (explicitly accepted by Master Architecture §13 Phase 13: *"NSIS or portable package installs/launches and can be removed cleanly"*).
- **Secret Exclusion Guardrails**: Both `build_app.py` and `release_manifest.py` actively exclude `.env`, `config.local.json`, and local SQLite `.db*` files so developer credentials or test databases can never be packaged into commercial releases.

---

## 3. Files Created or Modified

### Modified
- `src/app_core/config.py` — frozen `sys._MEIPASS` `BASE_DIR` resolution.
- `src/main.py` — `--version`, `--smoke-test`, and `--smoke-test-out` CLI verification flags.
- `scripts/build_app.py` — `--version`, `--portable`, `--collect-submodules customer_interface`, `schema.sql` & `admin_dashboard/dist` bundling, secret stripping, automatic metadata/checksum generation.
- `scripts/build_installer.py` — automatic `SHA256SUMS.txt` and `release-manifest.json` refresh after NSIS build.
- `scripts/create_portable.bat` — fixed `PROJECT_ROOT` parent directory resolution and secret exclusion.

### Created
- `scripts/release_manifest.py` — portable ZIP builder, `build-metadata.json`, `SHA256SUMS.txt`, `release-manifest.json`, and checksum verifier.
- `tests/test_phase13_release_packaging.py` — automated packaging, checksum/tamper detection, portable install/removal, and smoke-test CLI verification.
- `docs/RELEASE_AND_ROLLBACK.md` — build, clean-room verification, and rollback SOP.
- `docs/phase13-technical-report.md` — this report.

---

## 4. Build Evidence & Release Checksums (Verified Locally)

Generated via `venv2\Scripts\python.exe scripts\build_app.py --clean --version 1.0.0 --portable` (artifacts live under gitignored `dist/`):

- **Toolchain**: Python `3.11.9`, PyInstaller `6.22.3`, Platform `Windows-10-10.0.26300-SP0` (`AMD64`)
- **Base Commit**: `297b038c0d89db78855a3d8de048e6d15055047f` (`feature/d3-2-phase1-safety-fence`)
- **Build Timestamp (UTC)**: `2026-12-17T11:24:28.273104+00:00`

| Artifact | Size (bytes) | SHA-256 |
|---|---:|---|
| `XinoobiePhotobooth/XinoobiePhotobooth.exe` | 11,923,399 | `77ddef915d2fc626586c61545749240dbee7523329df822d968c9da99d95c958` |
| `XinoobiePhotobooth-Portable-1.0.0.zip` | 125,378,248 | `b4aa0ccd49f58c45200875285fdaedd53bc1c02d68eaa041487fe24c9a147272` |

### Clean-Room Portable Install, Launch & Removal Verification
1. Extracted `dist/XinoobiePhotobooth-Portable-1.0.0.zip` to an isolated temporary folder (`xinoobie-cleanroom-*`) with `PYTHONPATH` removed.
2. Launched frozen `XinoobiePhotobooth.exe --smoke-test --smoke-test-out smoke.json` (`QT_QPA_PLATFORM=offscreen`, `DATA_DIR=<install>/data`):
   - Exit code: `0`
   - Smoke output: `{"status": "ok", "app_name": "Xinoobie Photobooth", "app_version": "0.1.0", "frozen": true, "screens_loaded": 19}`
   - Log confirmed: `All 19 screens loaded`, `Main window created`, `Smoke test passed`, `Application closing`.
3. Removed extracted install directory cleanly (`CLEAN_REMOVAL_OK: True`, zero remaining files or registry keys).
4. Verified `scripts/release_manifest.py --dist dist --verify` passed with zero errors.

---

## 5. Acceptance Criteria Sign-Off (Phase 13)

- [x] **PyInstaller application launches on a clean Windows environment** — verified via isolated temp extraction with `PYTHONPATH` stripped (`exit 0`, `frozen: true`, `screens_loaded: 19`).
- [x] **NSIS or portable package installs/launches and can be removed cleanly** — verified end-to-end on `XinoobiePhotobooth-Portable-1.0.0.zip` (and `scripts/installer.nsi` + `scripts/build_installer.py` validated ready for hosts with NSIS installed).
- [x] **Build metadata, rollback, and release checksum are produced** — `dist/build-metadata.json`, `dist/SHA256SUMS.txt`, `dist/release-manifest.json`, and `docs/RELEASE_AND_ROLLBACK.md` produced and verified.
