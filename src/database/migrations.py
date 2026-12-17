"""Versioned database migration manager for Xinoobie Photobooth.

Supports forward-only named migrations (recorded in ``schema_versions`` with
SHA-256 checksums) and explicit rollback for migrations that supply ``down_sql``.
Multi-statement SQL scripts are split safely using ``sqlite3.complete_statement``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy import text

from .database import Database

logger = logging.getLogger("xinoobie.database.migrations")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def _split_sql_statements(sql: str) -> list[str]:
    """Split a SQL script into individual statements for aiosqlite execution."""
    statements: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt:
                statements.append(stmt)
            buf = ""
    leftover = "\n".join(
        ln for ln in buf.splitlines()
        if ln.strip() and not ln.strip().startswith("--")
    ).strip()
    if leftover:
        statements.append(leftover)
    return statements


class Migration:
    """Represents a single named database migration."""

    def __init__(
        self,
        version: str,
        description: str,
        up_sql: str,
        down_sql: Optional[str] = None,
    ) -> None:
        self.version = version
        self.description = description
        self.up_sql = up_sql
        self.down_sql = down_sql

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.up_sql.encode("utf-8")).hexdigest()

    def __lt__(self, other: "Migration") -> bool:
        return self.version < other.version


class MigrationManager:
    """Manages repeatable forward migrations and explicit rollbacks."""

    def __init__(
        self,
        db: Database,
        *,
        migrations_dir: Optional[Path] = None,
        migrations: Optional[Iterable[Migration]] = None,
    ) -> None:
        self._db = db
        self._migrations_dir = migrations_dir or MIGRATIONS_DIR
        self._inline_migrations: Optional[list[Migration]] = (
            list(migrations) if migrations is not None else None
        )
        self._versions_table = "schema_versions"

    async def _ensure_versions_table(self) -> None:
        """Create the schema_versions ledger table if it does not exist."""
        async with self._db.engine.begin() as conn:
            await conn.exec_driver_sql(
                f"""CREATE TABLE IF NOT EXISTS {self._versions_table} (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version TEXT NOT NULL UNIQUE,
                    description TEXT,
                    checksum TEXT,
                    applied_at TEXT NOT NULL
                )"""
            )
            # Upgrade legacy schema_versions lacking checksum column.
            cols = await conn.exec_driver_sql(
                f"PRAGMA table_info({self._versions_table})"
            )
            names = {row[1] for row in cols.fetchall()}
            if "checksum" not in names:
                await conn.exec_driver_sql(
                    f"ALTER TABLE {self._versions_table} ADD COLUMN checksum TEXT"
                )

    async def applied_versions(self) -> list[str]:
        """Return applied version strings in application order."""
        await self._ensure_versions_table()
        async with self._db.engine.begin() as conn:
            result = await conn.execute(
                text(f"SELECT version FROM {self._versions_table} ORDER BY version ASC")
            )
            return [row[0] for row in result.fetchall()]

    async def _get_all_migrations(self) -> list[Migration]:
        """Load migrations from explicit list or migrations directory (no duplicates)."""
        if self._inline_migrations is not None:
            return sorted(self._inline_migrations, key=lambda m: m.version)

        discovered: dict[str, Migration] = {}
        if self._migrations_dir.exists():
            # Python migration modules take precedence over same-stem SQL files.
            for py_file in sorted(self._migrations_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                version = py_file.stem
                spec = importlib.util.spec_from_file_location(
                    f"migration_{version}", py_file
                )
                if spec is None or spec.loader is None:
                    continue
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                mod_migration = getattr(module, "migration", None)
                if isinstance(mod_migration, Migration):
                    discovered[mod_migration.version] = mod_migration

            for sql_file in sorted(self._migrations_dir.glob("*.sql")):
                version = sql_file.stem
                if version in discovered:
                    continue
                sql = sql_file.read_text(encoding="utf-8")
                description = ""
                for line in sql.splitlines():
                    if line.strip().startswith("-- MIGRATION:"):
                        description = line.split(":", 1)[1].strip()
                        break
                discovered[version] = Migration(version, description, sql)

        return sorted(discovered.values(), key=lambda m: m.version)

    async def pending_migrations(self) -> list[Migration]:
        """Return migrations that have not yet been applied."""
        applied = set(await self.applied_versions())
        all_m = await self._get_all_migrations()
        return [m for m in all_m if m.version not in applied]

    async def migrate(self) -> list[str]:
        """Apply all pending migrations atomically. Returns applied versions."""
        await self._ensure_versions_table()
        pending = await self.pending_migrations()
        applied_versions: list[str] = []

        for migration in pending:
            logger.info(
                "Applying migration %s: %s", migration.version, migration.description
            )
            now_utc = datetime.now(timezone.utc).isoformat()
            statements = _split_sql_statements(migration.up_sql)
            async with self._db.engine.begin() as conn:
                for stmt in statements:
                    await conn.exec_driver_sql(stmt)
                await conn.exec_driver_sql(
                    f"INSERT INTO {self._versions_table} "
                    f"(version, description, checksum, applied_at) VALUES (?, ?, ?, ?)",
                    (
                        migration.version,
                        migration.description,
                        migration.checksum,
                        now_utc,
                    ),
                )
            applied_versions.append(migration.version)
            logger.info("Migration %s applied successfully", migration.version)

        return applied_versions

    async def rollback(self, target_version: str) -> list[str]:
        """Roll back applied migrations strictly newer than ``target_version``.

        Pass ``target_version=""`` to roll back all reversible migrations in the
        manager's registry. Raises ``ValueError`` if any migration to roll back
        does not define ``down_sql``.
        """
        await self._ensure_versions_table()
        applied = set(await self.applied_versions())
        all_m = {m.version: m for m in await self._get_all_migrations()}
        to_revert = sorted(
            (v for v in applied if v in all_m and v > target_version),
            reverse=True,
        )

        for version in to_revert:
            if not all_m[version].down_sql:
                raise ValueError(
                    f"Migration '{version}' is irreversible (down_sql not defined)"
                )

        reverted: list[str] = []
        for version in to_revert:
            migration = all_m[version]
            assert migration.down_sql is not None
            logger.info("Rolling back migration %s", version)
            statements = _split_sql_statements(migration.down_sql)
            async with self._db.engine.begin() as conn:
                for stmt in statements:
                    await conn.exec_driver_sql(stmt)
                await conn.exec_driver_sql(
                    f"DELETE FROM {self._versions_table} WHERE version = ?",
                    (version,),
                )
            reverted.append(version)

        return reverted


_migration_manager: MigrationManager | None = None


def get_migration_manager(db: Optional[Database] = None) -> MigrationManager:
    global _migration_manager
    if _migration_manager is None:
        if db is None:
            from .database import get_db

            db = get_db()
        _migration_manager = MigrationManager(db)
    return _migration_manager


__all__ = ["Migration", "MigrationManager", "get_migration_manager", "MIGRATIONS_DIR"]
