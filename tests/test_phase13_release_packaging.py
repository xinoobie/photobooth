"""Phase 13 tests: Windows packaging, release metadata, portable ZIP install/remove, and checksums."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from app_core.updater import UpdateManifest, verify_checksum  # noqa: E402
from release_manifest import (  # noqa: E402
    build_portable_zip,
    file_sha256,
    generate_release_metadata,
    verify_release_checksums,
)


class TestReleasePackagingContract:
    def test_packaging_scripts_and_nsis_template_exist_and_are_well_formed(self):
        build_app = (SCRIPTS_DIR / "build_app.py").read_text(encoding="utf-8")
        build_installer = (SCRIPTS_DIR / "build_installer.py").read_text(encoding="utf-8")
        nsis = (SCRIPTS_DIR / "installer.nsi").read_text(encoding="utf-8")
        portable_bat = (SCRIPTS_DIR / "create_portable.bat").read_text(encoding="utf-8")

        # PyInstaller script bundles config, assets, schema.sql, and emits checksums
        assert "schema.sql" in build_app
        assert "generate_release_metadata" in build_app
        assert "config.local.json" in build_app

        # NSIS script installs, registers uninstaller, and removes cleanly
        assert 'WriteUninstaller "$INSTDIR\\Uninstall.exe"' in nsis
        assert 'Section "Uninstall"' in nsis
        assert 'RMDir /r "$INSTDIR"' in nsis
        assert "generate_release_metadata" in build_installer

        # Portable batch script resolves parent PROJECT_ROOT (not scripts/)
        assert "PROJECT_ROOT" in portable_bat
        assert "%PROJECT_ROOT%\\requirements.txt" in portable_bat

    def test_portable_zip_install_metadata_checksum_and_clean_removal(self, tmp_path: Path):
        fake_dist = tmp_path / "dist"
        bundle = fake_dist / "XinoobiePhotobooth"
        (bundle / "_internal" / "config").mkdir(parents=True)
        (bundle / "XinoobiePhotobooth.exe").write_bytes(b"MZ-FAKE-EXE-CONTENT-12345")
        (bundle / "_internal" / "config" / "config.json").write_text(
            '{"app":{"version":"1.0.0"}}', encoding="utf-8"
        )
        # Sensitive files must never be included in portable archive
        (bundle / "_internal" / "config" / "config.local.json").write_text(
            '{"secret":"never-ship"}', encoding="utf-8"
        )
        (bundle / ".env").write_text("SECRET=1", encoding="utf-8")
        (bundle / "local.db").write_bytes(b"sqlite")

        meta = generate_release_metadata(
            fake_dist,
            name="XinoobiePhotobooth",
            version="1.0.0",
            build_portable=True,
            project_root=PROJECT_ROOT,
        )

        # Metadata & rollback fields populated
        assert meta["app_name"] == "XinoobiePhotobooth"
        assert meta["version"] == "1.0.0"
        assert meta["git_commit"] != ""
        assert len(meta["rollback"]["steps"]) >= 4

        meta_file = fake_dist / "build-metadata.json"
        sums_file = fake_dist / "SHA256SUMS.txt"
        manifest_file = fake_dist / "release-manifest.json"
        portable_zip = fake_dist / "XinoobiePhotobooth-Portable-1.0.0.zip"
        for required in (meta_file, sums_file, manifest_file, portable_zip):
            assert required.exists(), f"Missing {required.name}"

        # SHA-256 verification succeeds cleanly
        assert verify_release_checksums(fake_dist) == []

        # Updater manifest parses and verifies portable archive digest
        manifest = UpdateManifest.from_dict(json.loads(manifest_file.read_text(encoding="utf-8")))
        assert manifest.version == "1.0.0"
        assert manifest.url == portable_zip.name
        assert verify_checksum(portable_zip, manifest.sha256) is True

        # Extract portable ZIP ("install"), verify contents & no leaked secrets, then remove cleanly
        install_dir = tmp_path / "clean_install"
        with zipfile.ZipFile(portable_zip) as zf:
            names = zf.namelist()
            assert any(n.endswith("/XinoobiePhotobooth.exe") for n in names)
            assert any(n.endswith("/xinoobie_kiosk.bat") for n in names)
            assert any(n.endswith("/README-PORTABLE.txt") for n in names)
            assert any(n.endswith("/build-metadata.json") for n in names)
            assert not any("config.local.json" in n for n in names)
            assert not any(n.endswith("/.env") for n in names)
            assert not any(n.endswith(".db") for n in names)
            zf.extractall(install_dir)

        extracted_root = install_dir / "XinoobiePhotobooth-Portable-1.0.0"
        assert (extracted_root / "XinoobiePhotobooth.exe").exists()
        assert (extracted_root / "xinoobie_kiosk.bat").exists()

        # Clean removal leaves zero files behind
        shutil.rmtree(install_dir)
        assert not install_dir.exists()

    def test_checksum_verification_detects_tampering(self, tmp_path: Path):
        fake_dist = tmp_path / "dist_tamper"
        bundle = fake_dist / "XinoobiePhotobooth"
        bundle.mkdir(parents=True)
        exe = bundle / "XinoobiePhotobooth.exe"
        exe.write_bytes(b"original-binary")

        generate_release_metadata(
            fake_dist,
            name="XinoobiePhotobooth",
            version="1.0.0",
            build_portable=True,
            project_root=PROJECT_ROOT,
        )
        assert verify_release_checksums(fake_dist) == []

        # Corrupt binary -> checksum verification must fail
        exe.write_bytes(b"tampered-binary")
        errors = verify_release_checksums(fake_dist)
        assert len(errors) == 1
        assert "Checksum mismatch" in errors[0]

    def test_main_cli_smoke_test_runs_cleanly(self):
        env = {
            **dict(__import__("os").environ),
            "PYTHONPATH": str(PROJECT_ROOT / "src"),
            "QT_QPA_PLATFORM": "offscreen",
        }
        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "src" / "main.py"), "--smoke-test"],
            cwd=PROJECT_ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        assert payload["status"] == "ok"
        assert payload["screens_loaded"] >= 19
