"""Release metadata, portable ZIP packager, and SHA-256 checksum generator (Phase 13).

Produces deterministic release metadata alongside PyInstaller / NSIS / portable
artifacts under ``dist/``:

* ``build-metadata.json``   — Git commit, branch, build timestamp, toolchain, rollback steps
* ``SHA256SUMS.txt``        — Standard SHA-256 checksums for every release artifact
* ``release-manifest.json`` — Updater-compatible manifest (``app_core.updater.UpdateManifest``)
* ``<Name>-Portable-<version>.zip`` — Self-contained Windows portable archive
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_EXCLUDED_PORTABLE_NAMES = frozenset({".env", "config.local.json", "nul"})
_EXCLUDED_PORTABLE_SUFFIXES = frozenset({".db", ".db-wal", ".db-shm", ".db-journal", ".log"})


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_output(args: list[str], cwd: Path = PROJECT_ROOT) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:
        pass
    return "unknown"


def _pyinstaller_version() -> str:
    try:
        import PyInstaller  # type: ignore

        return str(getattr(PyInstaller, "__version__", "unknown"))
    except Exception:
        return "not-installed"


def build_portable_zip(
    bundle_dir: Path,
    output_zip: Path,
    *,
    name: str = "XinoobiePhotobooth",
    version: str = "1.0.0",
    metadata: dict[str, Any] | None = None,
) -> Path:
    """Package a PyInstaller one-folder bundle into a self-contained portable ZIP.

    The portable archive unpacks to a single directory with relative ``DATA_DIR``
    and leaves zero Windows Registry entries so removal is a clean directory delete.
    """
    bundle_dir = Path(bundle_dir).resolve()
    exe_path = bundle_dir / f"{name}.exe"
    if not bundle_dir.is_dir() or not exe_path.exists():
        raise FileNotFoundError(
            f"Built one-folder bundle with {name}.exe not found at {bundle_dir}"
        )

    output_zip = Path(output_zip).resolve()
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    root_folder = f"{name}-Portable-{version}"

    launcher_bat = (
        "@echo off\r\n"
        "setlocal\r\n"
        'set "DATA_DIR=%~dp0data"\r\n'
        'if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"\r\n'
        f'"%~dp0{name}.exe" %*\r\n'
        "endlocal\r\n"
    )
    readme_txt = (
        f"{name} Portable {version}\r\n"
        "========================================\r\n"
        "Install:  Extract this archive to any writable folder.\r\n"
        "Launch:   Double-click xinoobie_kiosk.bat (stores data in .\\data).\r\n"
        "Verify:   xinoobie_kiosk.bat --smoke-test\r\n"
        "Remove:   Close the app and delete this folder (zero registry changes).\r\n"
        "Rollback: Restore the previous portable folder and copy .\\data\\xinoobie.db\r\n"
        "          or restore from your pre-upgrade backup archive (POST /api/backup).\r\n"
    )

    with zipfile.ZipFile(output_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(bundle_dir):
            root_path = Path(root)
            for fn in sorted(files):
                fp = root_path / fn
                if fn.lower() in _EXCLUDED_PORTABLE_NAMES:
                    continue
                if fp.suffix.lower() in _EXCLUDED_PORTABLE_SUFFIXES:
                    continue
                rel = fp.relative_to(bundle_dir).as_posix()
                zf.write(fp, arcname=f"{root_folder}/{rel}")

        zf.writestr(f"{root_folder}/xinoobie_kiosk.bat", launcher_bat)
        zf.writestr(f"{root_folder}/README-PORTABLE.txt", readme_txt)
        if metadata is not None:
            zf.writestr(
                f"{root_folder}/build-metadata.json",
                json.dumps(metadata, indent=2),
            )

    return output_zip


def generate_release_metadata(
    dist_dir: Path,
    *,
    name: str = "XinoobiePhotobooth",
    version: str = "1.0.0",
    build_portable: bool = False,
    project_root: Path = PROJECT_ROOT,
) -> dict[str, Any]:
    """Generate build-metadata.json, SHA256SUMS.txt, and release-manifest.json."""
    dist_dir = Path(dist_dir).resolve()
    if not dist_dir.is_dir():
        raise FileNotFoundError(f"Distribution directory not found: {dist_dir}")

    built_at = datetime.now(timezone.utc).isoformat()
    base_meta: dict[str, Any] = {
        "app_name": name,
        "version": version,
        "built_at_utc": built_at,
        "git_commit": _git_output(["rev-parse", "HEAD"], cwd=project_root),
        "git_short_commit": _git_output(["rev-parse", "--short", "HEAD"], cwd=project_root),
        "git_branch": _git_output(["rev-parse", "--abbrev-ref", "HEAD"], cwd=project_root),
        "python_version": platform.python_version(),
        "pyinstaller_version": _pyinstaller_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "rollback": {
            "procedure_doc": "docs/RELEASE_AND_ROLLBACK.md",
            "pre_upgrade_backup_endpoint": "POST /api/backup",
            "restore_endpoint": "POST /api/restore/{backup_name}",
            "steps": [
                "Take an online backup via POST /api/backup before upgrading.",
                "Stop XinoobiePhotobooth and verify no background worker holds SQLite handles.",
                "Replace the installation directory (or run Uninstall.exe and reinstall the prior Setup.exe).",
                "Restore the pre-upgrade SQLite snapshot if schema migrations ran.",
                "Run XinoobiePhotobooth.exe --smoke-test and GET /api/health to confirm rollback.",
            ],
        },
        "artifacts": [],
    }

    bundle_dir = dist_dir / name
    if build_portable and bundle_dir.is_dir() and (bundle_dir / f"{name}.exe").exists():
        portable_zip = dist_dir / f"{name}-Portable-{version}.zip"
        build_portable_zip(
            bundle_dir,
            portable_zip,
            name=name,
            version=version,
            metadata=base_meta,
        )

    candidates: list[tuple[str, Path]] = []
    # Main executable (either onedir or onefile)
    onedir_exe = bundle_dir / f"{name}.exe"
    onefile_exe = dist_dir / f"{name}.exe"
    if onedir_exe.exists():
        candidates.append((f"{name}/{name}.exe", onedir_exe))
    elif onefile_exe.exists():
        candidates.append((f"{name}.exe", onefile_exe))

    # Portable ZIP and NSIS setup executables
    for pat in (f"{name}-Portable-*.zip", f"{name}-Setup-*.exe"):
        for match in sorted(dist_dir.glob(pat)):
            if match.is_file():
                candidates.append((match.name, match))

    artifacts: list[dict[str, Any]] = []
    checksum_lines: list[str] = []
    for rel_name, artifact_path in candidates:
        digest = file_sha256(artifact_path)
        size = artifact_path.stat().st_size
        artifacts.append(
            {
                "name": rel_name,
                "size_bytes": size,
                "sha256": digest,
            }
        )
        checksum_lines.append(f"{digest}  {rel_name}")

    base_meta["artifacts"] = artifacts

    metadata_path = dist_dir / "build-metadata.json"
    metadata_path.write_text(json.dumps(base_meta, indent=2), encoding="utf-8")

    sums_path = dist_dir / "SHA256SUMS.txt"
    sums_path.write_text(
        "\n".join(checksum_lines) + ("\n" if checksum_lines else ""),
        encoding="utf-8",
    )

    # Updater-compatible release manifest pointing to primary distributable
    primary = next(
        (a for a in artifacts if a["name"].endswith(".zip") or "Setup-" in a["name"]),
        artifacts[0] if artifacts else None,
    )
    release_manifest = {
        "version": version,
        "url": primary["name"] if primary else "",
        "sha256": primary["sha256"] if primary else "",
        "size": primary["size_bytes"] if primary else 0,
        "release_notes": f"{name} {version} ({base_meta['git_short_commit']})",
        "mandatory": False,
        "built_at_utc": built_at,
        "git_commit": base_meta["git_commit"],
    }
    manifest_path = dist_dir / "release-manifest.json"
    manifest_path.write_text(json.dumps(release_manifest, indent=2), encoding="utf-8")

    return base_meta


def verify_release_checksums(dist_dir: Path) -> list[str]:
    """Verify every artifact listed in ``SHA256SUMS.txt``; return list of errors."""
    dist_dir = Path(dist_dir).resolve()
    sums_path = dist_dir / "SHA256SUMS.txt"
    if not sums_path.exists():
        return [f"Missing checksum file: {sums_path}"]

    errors: list[str] = []
    lines = [
        ln.strip()
        for ln in sums_path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    if not lines:
        return ["SHA256SUMS.txt contains no entries"]

    for line in lines:
        parts = line.split(None, 1)
        if len(parts) != 2:
            errors.append(f"Malformed checksum line: {line}")
            continue
        expected, rel_name = parts[0].strip().lower(), parts[1].strip()
        target = (dist_dir / rel_name).resolve()
        if not target.is_relative_to(dist_dir) or not target.exists():
            errors.append(f"Missing artifact: {rel_name}")
            continue
        actual = file_sha256(target).lower()
        if actual != expected:
            errors.append(
                f"Checksum mismatch for {rel_name}: expected {expected}, got {actual}"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate release metadata, portable ZIP, and SHA-256 checksums."
    )
    parser.add_argument("--dist", default=str(PROJECT_ROOT / "dist"))
    parser.add_argument("--name", default="XinoobiePhotobooth")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Also package a self-contained portable ZIP from the one-folder bundle.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify SHA256SUMS.txt instead of generating metadata.",
    )
    args = parser.parse_args(argv)
    dist_dir = Path(args.dist)

    if args.verify:
        errors = verify_release_checksums(dist_dir)
        if errors:
            for err in errors:
                print(f"[ERROR] {err}", file=sys.stderr)
            return 1
        print(f"All release checksums verified in {dist_dir}")
        return 0

    meta = generate_release_metadata(
        dist_dir,
        name=args.name,
        version=args.version,
        build_portable=args.portable,
    )
    print(f"Release metadata generated for {meta['app_name']} {meta['version']}:")
    for art in meta["artifacts"]:
        print(f"  * {art['name']} ({art['size_bytes']} bytes) sha256={art['sha256'][:16]}...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
