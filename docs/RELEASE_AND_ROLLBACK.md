# Xinoobie Photobooth — Windows Release & Rollback Guide

> **Target Platform**: Windows 10 / Windows 11 (x64) local commercial photobooth stations.

---

## 1. Prerequisites (Build Workstation)

- Windows 10/11 (x64)
- Python 3.11+ virtual environment with `requirements.txt` and `pyinstaller` installed
- Node.js 18+ (for building the React Admin Dashboard prior to bundling)
- Optional: NSIS (`winget install NSIS.NSIS`) for compiling the Windows `.exe` setup installer

---

## 2. Standard Release Build Procedure

1. **Build the React Admin Dashboard**:
   ```powershell
   npm --prefix src/admin_dashboard run build
   ```
2. **Build the PyInstaller bundle, Portable ZIP, Build Metadata & SHA-256 Checksums**:
   ```powershell
   venv2\Scripts\python.exe scripts\build_app.py --clean --version 1.0.0 --portable
   ```
   This produces under `dist/`:
   - `dist/XinoobiePhotobooth/XinoobiePhotobooth.exe` (PyInstaller one-folder bundle with Qt plugins, `config/`, `assets/`, `database/schema.sql`, and built `admin_dashboard/dist/`)
   - `dist/XinoobiePhotobooth-Portable-1.0.0.zip` (self-contained portable Windows package with `xinoobie_kiosk.bat`, relative `DATA_DIR`, and zero registry changes)
   - `dist/build-metadata.json` (version, Git SHA, branch, UTC build time, Python/PyInstaller versions, rollback steps, and artifact inventory)
   - `dist/SHA256SUMS.txt` (SHA-256 digests for all release artifacts)
   - `dist/release-manifest.json` (`app_core.updater.UpdateManifest`-compatible manifest)
3. **(Optional) Build the NSIS Windows Installer**:
   ```powershell
   venv2\Scripts\python.exe scripts\build_installer.py --version 1.0.0
   ```
   Produces `dist/XinoobiePhotobooth-Setup-1.0.0.exe` and automatically refreshes `dist/SHA256SUMS.txt` and `dist/release-manifest.json`.
4. **Verify Release Checksums**:
   ```powershell
   venv2\Scripts\python.exe scripts\release_manifest.py --dist dist --verify
   ```

---

## 3. Clean-Room Verification Checklist (Install, Launch, Remove)

### Portable Package (`XinoobiePhotobooth-Portable-<version>.zip`)
1. Verify archive digest matches `SHA256SUMS.txt`.
2. Extract to a clean directory (e.g., `C:\XinoobieBooth\`).
3. Verify launch via headless smoke test:
   ```powershell
   $env:QT_QPA_PLATFORM = "offscreen"
   .\XinoobiePhotobooth-Portable-1.0.0\xinoobie_kiosk.bat --smoke-test
   ```
   Confirm exit code `0` and JSON output `"status": "ok"`, `"frozen": true`, `"screens_loaded": 19`.
4. Launch interactively (`xinoobie_kiosk.bat`) and verify no missing DLL / Qt platform errors.
5. **Clean Removal**: Close the app and delete the extracted folder — zero files or Windows Registry keys remain.

### NSIS Installer (`XinoobiePhotobooth-Setup-<version>.exe`)
1. Run `XinoobiePhotobooth-Setup-<version>.exe` (installs under `C:\Program Files\XinoobiePhotobooth` with Start Menu, Desktop shortcut, and Add/Remove Programs entry).
2. Launch `XinoobiePhotobooth.exe` from the installed directory.
3. **Clean Removal**: Run `Uninstall.exe` (or Windows Settings → Installed Apps → Uninstall) and verify shortcuts, install directory, and `HKLM\Software\XinoobiePhotobooth` registry keys are removed.

---

## 4. Rollback Procedure

If a newly deployed release fails smoke testing or exhibits a regression on a booth station:

1. **Before upgrading (mandatory)**:
   - Create a verified online snapshot via `POST /api/backup` (`{"label": "pre_upgrade_<old_version>", "include_photos": true}`) and record the archive filename and `sha256` checksum.
   - Keep the previous known-good release folder/installer and its `SHA256SUMS.txt` archived on local recovery media.
2. **Stop the running application**:
   - Close `XinoobiePhotobooth.exe` and the API server (`run_server.py`) so no process holds open SQLite WAL handles.
3. **Revert application binaries**:
   - **Portable deployment**: Rename or delete the failed release directory and restore the previous `XinoobiePhotobooth-Portable-<old_version>` folder. Preserve the booth's `data/` directory unless schema rollback is required.
   - **NSIS deployment**: Run `Uninstall.exe` for the failed version and install `XinoobiePhotobooth-Setup-<old_version>.exe` (after verifying its SHA-256 digest).
4. **Revert database (only if a forward schema migration ran)**:
   - Either run `MigrationManager(db_path).rollback(target_version)` OR restore the pre-upgrade snapshot via `POST /api/restore/<backup_name>` (see `docs/RECOVERY_RUNBOOK.md` §3.2–3.3).
5. **Post-rollback verification**:
   - Run `XinoobiePhotobooth.exe --smoke-test` (confirm exit code `0`).
   - Verify `GET /api/health` returns `{"status": "ok", "database": "connected"}`.
   - Verify existing packages, sessions, and entitlements load before reopening the booth.
