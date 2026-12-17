"""Automatic backup & restore (master prompt §13).

Creates a consistent snapshot of the SQLite databases (via the sqlite3 backup
API, safe while the app is running), the config file and the photo storage,
zipped into ``backup_dir``. Restore reverses the process. Old backups are pruned
according to a keep-count policy so disk usage stays bounded.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app_core.config import Config
from app_core.logging_config import get_logger
from app_core.utils import ensure_dir

logger = get_logger("xinoobie.storage_engine.backup")

_SAFE_LABEL_RE = re.compile(r"^[A-Za-z0-9_-]{0,64}$")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class BackupManager:
    def __init__(
        self,
        backup_dir: Optional[str] = None,
        keep: int = 10,
        data_dir: Optional[str] = None,
    ):
        config = Config.instance()
        self.backup_dir = Path(backup_dir or config.backup_dir).resolve()
        ensure_dir(self.backup_dir)
        self.keep = keep
        self.data_dir = Path(data_dir or config.data_dir).resolve()

    def _snapshot_db(self, src: Path, dest: Path) -> bool:
        """Consistent online copy of a SQLite file using the backup API."""
        if not src.exists():
            return False
        source = sqlite3.connect(str(src))
        try:
            target = sqlite3.connect(str(dest))
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        return True

    def create_backup(self, label: str = "", include_photos: bool = True) -> dict:
        clean_label = (label or "").strip()
        if not _SAFE_LABEL_RE.match(clean_label):
            raise ValueError(
                "Invalid backup label: only letters, digits, '-' and '_' (max 64 chars) are allowed"
            )
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        name = f"backup-{stamp}{('-' + clean_label) if clean_label else ''}.zip"
        path = (self.backup_dir / name).resolve()
        if not path.is_relative_to(self.backup_dir):
            raise ValueError("Resolved backup path escapes backup directory")
        tmp = Path(tempfile.mkdtemp(prefix="xinoobie-backup-"))
        try:
            # Consistent DB snapshots.
            self._snapshot_db(self.data_dir / "xinoobie.db", tmp / "xinoobie.db")
            self._snapshot_db(self.data_dir / "delivery.db", tmp / "delivery.db")
            # Config file.
            from app_core.config import BASE_DIR
            cfg = Path(BASE_DIR) / "config" / "config.json"
            if cfg.exists():
                shutil.copy2(cfg, tmp / "config.json")

            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
                for f in tmp.iterdir():
                    zf.write(f, arcname=f.name)
                if include_photos:
                    photos = self.data_dir / "photos"
                    if photos.exists():
                        for root, _dirs, files in os.walk(photos):
                            for fn in files:
                                fp = Path(root) / fn
                                zf.write(fp, arcname=str(fp.relative_to(self.data_dir)))
            info = {"name": name, "path": str(path),
                    "size_bytes": path.stat().st_size,
                    "sha256": _file_sha256(path),
                    "created_at": datetime.now(timezone.utc).isoformat()}
            logger.info("Backup created: %s (%d bytes)", name, info["size_bytes"])
            self.prune()
            return info
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def list_backups(self) -> list[dict]:
        out = []
        for p in sorted(self.backup_dir.glob("backup-*.zip"), reverse=True):
            st = p.stat()
            out.append({
                "name": p.name,
                "size_bytes": st.st_size,
                "sha256": _file_sha256(p),
                "created_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
            })
        return out

    def restore_backup(self, name: str) -> dict:
        if not name or "/" in name or "\\" in name or ".." in name:
            raise FileNotFoundError(f"Backup not found: {name}")
        path = (self.backup_dir / name).resolve()
        if not path.is_relative_to(self.backup_dir) or not path.exists():
            raise FileNotFoundError(f"Backup not found: {name}")
        tmp = Path(tempfile.mkdtemp(prefix="xinoobie-restore-")).resolve()
        restored = []
        try:
            with zipfile.ZipFile(path) as zf:
                # Guard against Zip-Slip path traversal before extracting any member.
                for member in zf.infolist():
                    member_path = Path(member.filename)
                    if member_path.is_absolute():
                        raise ValueError(f"Unsafe archive entry: {member.filename}")
                    dest_path = (tmp / member_path).resolve()
                    if not dest_path.is_relative_to(tmp):
                        raise ValueError(f"Unsafe archive entry: {member.filename}")
                zf.extractall(tmp)
            # Restore databases via the backup API (into the live files).
            for db_name in ("xinoobie.db", "delivery.db"):
                snap = tmp / db_name
                if snap.exists():
                    dest = self.data_dir / db_name
                    ensure_dir(dest.parent)
                    source = sqlite3.connect(str(snap))
                    try:
                        target = sqlite3.connect(str(dest))
                        try:
                            source.backup(target)
                        finally:
                            target.close()
                    finally:
                        source.close()
                    restored.append(db_name)
            # Restore photos.
            photos_src = tmp / "photos"
            if photos_src.exists():
                photos_dest = self.data_dir / "photos"
                ensure_dir(photos_dest)
                shutil.copytree(photos_src, photos_dest, dirs_exist_ok=True)
                restored.append("photos")
            logger.info("Backup restored: %s (%s)", name, ", ".join(restored))
            return {"name": name, "restored": restored}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def prune(self) -> int:
        backups = sorted(self.backup_dir.glob("backup-*.zip"),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        removed = 0
        for old in backups[self.keep:]:
            try:
                old.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("Could not prune %s: %s", old, exc)
        return removed
