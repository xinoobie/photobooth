"""Phase 2 tests: SQLite pragmas, ORM parity, versioned migrations, and API contracts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient

from api.main import CORRELATION_HEADER, app
from database import Database, Migration, MigrationManager
from database.models import (
    Entitlement,
    PaymentEvent,
    SchemaVersion,
    Session as SessionModel,
    Transaction,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def authed_client(test_db):
    with TestClient(app) as c:
        r = c.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        assert r.status_code == 200, r.text
        c.headers["Authorization"] = f"Bearer {r.json()['token']}"
        yield c


class TestSQLitePragmasAndORM:
    @pytest.mark.asyncio
    async def test_wal_mode_and_foreign_keys_enabled(self, tmp_path: Path):
        db = Database(tmp_path / "pragmas.db")
        await db.init_db(create_tables=True)
        try:
            async with db.engine.connect() as conn:
                jm = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()
                fk = (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one()
                assert str(jm).lower() == "wal"
                assert int(fk) == 1

            # Foreign key violation must be rejected by SQLite.
            async with db.session_factory() as session:
                session.add(
                    SessionModel(
                        session_id="FK-FAIL-1",
                        user_id=999999,
                        status="active",
                    )
                )
                with pytest.raises(IntegrityError):
                    await session.commit()
                await session.rollback()
        finally:
            await db.close()

    @pytest.mark.asyncio
    async def test_orm_models_sync_with_migrated_tables(self, tmp_path: Path):
        db = Database(tmp_path / "orm_sync.db")
        await db.init_db(create_tables=True)
        try:
            async with db.session_factory() as session:
                ent = Entitlement(
                    entitlement_id="ENT-P2-1",
                    session_id="900",
                    transaction_id=900,
                    package_id=900,
                    package_snapshot='{"name": "Basic"}',
                    capture_quota=4,
                    retake_quota=2,
                    duration_seconds=600,
                    print_quota=1,
                    created_at="2026-12-17T00:00:00Z",
                )
                ev = PaymentEvent(
                    order_ref="ORD-P2-1",
                    event_type="payment.success",
                    payload="{}",
                    signature_valid=1,
                    received_at="2026-12-17T00:00:00Z",
                    provider_id="simulation",
                    provider_currency="IDR",
                    validation_status="accepted",
                )
                session.add_all([ent, ev])
                await session.commit()

                fetched_ent = (
                    await session.execute(
                        select(Entitlement).where(
                            Entitlement.entitlement_id == "ENT-P2-1"
                        )
                    )
                ).scalar_one()
                assert fetched_ent.transaction_id == 900
                assert fetched_ent.package_id == 900
                assert fetched_ent.capture_quota == 4

                versions = (
                    await session.execute(select(SchemaVersion.version))
                ).scalars().all()
                assert "001_initial_schema" in versions
                assert "004_phase2_entitlement_links_and_wal" in versions
        finally:
            await db.close()


class TestVersionedMigrations:
    @pytest.mark.asyncio
    async def test_legacy_db_upgrade_preserves_data_and_adds_entitlement_links(
        self, tmp_path: Path
    ):
        db_path = tmp_path / "legacy_p2.db"
        con = sqlite3.connect(db_path)
        con.execute(
            """CREATE TABLE entitlements (
                entitlement_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL UNIQUE,
                package_snapshot TEXT NOT NULL DEFAULT '{}',
                capture_quota INTEGER NOT NULL DEFAULT 0,
                retake_quota INTEGER NOT NULL DEFAULT 0,
                duration_seconds INTEGER NOT NULL DEFAULT 0,
                print_quota INTEGER NOT NULL DEFAULT 0,
                filters TEXT NOT NULL DEFAULT '[]',
                frames TEXT NOT NULL DEFAULT '{}',
                effects TEXT NOT NULL DEFAULT '{}',
                gallery_entitled INTEGER NOT NULL DEFAULT 0,
                gallery_expires_at TEXT,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )"""
        )
        con.execute(
            "INSERT INTO entitlements (entitlement_id, session_id, capture_quota, created_at) "
            "VALUES ('ENT-LEGACY', 'S-LEG', 6, '2026-11-01T00:00:00Z')"
        )
        con.commit()
        con.close()

        db = Database(db_path)
        await db.init_db(create_tables=True)
        # Repeat init on a new instance to verify idempotency.
        db2 = Database(db_path)
        await db2.init_db(create_tables=True)
        try:
            con = sqlite3.connect(db_path)
            cols = {r[1] for r in con.execute("PRAGMA table_info(entitlements)")}
            assert "transaction_id" in cols
            assert "package_id" in cols
            row = con.execute(
                "SELECT entitlement_id, capture_quota FROM entitlements "
                "WHERE entitlement_id = 'ENT-LEGACY'"
            ).fetchone()
            con.close()
            assert row == ("ENT-LEGACY", 6)
        finally:
            await db.close()
            await db2.close()

    @pytest.mark.asyncio
    async def test_migrate_idempotent_and_reversible_rollback(self, tmp_path: Path):
        db = Database(tmp_path / "mig_cycle.db")
        await db.init_db(create_tables=True)
        try:
            m1 = Migration(
                version="100_create_demo_notes",
                description="Create demo_notes table",
                up_sql=(
                    "CREATE TABLE demo_notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL);\n"
                    "CREATE INDEX idx_demo_notes_body ON demo_notes(body);"
                ),
                down_sql="DROP TABLE IF EXISTS demo_notes;",
            )
            m2 = Migration(
                version="101_add_demo_tag",
                description="Add tag column",
                up_sql="CREATE TABLE demo_tags (id INTEGER PRIMARY KEY, name TEXT);",
                down_sql="DROP TABLE IF EXISTS demo_tags;",
            )
            mgr = MigrationManager(db, migrations=[m1, m2])

            applied = await mgr.migrate()
            assert applied == ["100_create_demo_notes", "101_add_demo_tag"]
            # Repeating migrate() must be a no-op.
            assert await mgr.migrate() == []
            assert await mgr.pending_migrations() == []

            # Roll back 101 only.
            reverted = await mgr.rollback("100_create_demo_notes")
            assert reverted == ["101_add_demo_tag"]
            versions = await mgr.applied_versions()
            assert "100_create_demo_notes" in versions
            assert "101_add_demo_tag" not in versions

            # Re-apply 101 cleanly.
            assert await mgr.migrate() == ["101_add_demo_tag"]
        finally:
            await db.close()

    @pytest.mark.asyncio
    async def test_irreversible_rollback_rejected_and_sql_dir_not_duplicated(
        self, tmp_path: Path
    ):
        mig_dir = tmp_path / "sql_migs"
        mig_dir.mkdir()
        (mig_dir / "200_from_file.sql").write_text(
            "-- MIGRATION: Create file table\n"
            "CREATE TABLE file_mig_test (id INTEGER PRIMARY KEY);\n",
            encoding="utf-8",
        )

        db = Database(tmp_path / "mig_dir.db")
        await db.init_db(create_tables=True)
        try:
            mgr = MigrationManager(db, migrations_dir=mig_dir)
            applied = await mgr.migrate()
            assert applied == ["200_from_file"]

            with pytest.raises(ValueError, match="irreversible"):
                await mgr.rollback("000")
        finally:
            await db.close()


class TestAPIContracts:
    def test_legacy_main_phase1_retired(self):
        assert not (REPO_ROOT / "src" / "api" / "main_phase1.py").exists()

    def test_health_returns_utc_timestamp_and_correlation_id(self, authed_client):
        r = authed_client.get(
            "/api/health", headers={CORRELATION_HEADER: "corr-test-123"}
        )
        assert r.status_code == 200
        assert r.headers.get(CORRELATION_HEADER) == "corr-test-123"
        body = r.json()
        assert body["status"] == "ok"
        assert body["database"] == "connected"
        assert "T" in body["timestamp"]

    def test_error_envelopes_consistent_with_correlation_id(self, authed_client):
        r404 = authed_client.get(
            "/api/sessions/DOES-NOT-EXIST",
            headers={CORRELATION_HEADER: "corr-404"},
        )
        assert r404.status_code == 404
        assert r404.headers.get(CORRELATION_HEADER) == "corr-404"
        body404 = r404.json()
        assert body404["detail"] == "Session not found"
        assert body404["error"]["code"] == "http_404"
        assert body404["error"]["status"] == 404
        assert body404["error"]["correlation_id"] == "corr-404"

        r422 = authed_client.get("/api/sessions?limit=9999")
        assert r422.status_code == 422
        assert r422.headers.get(CORRELATION_HEADER)
        body422 = r422.json()
        assert body422["error"]["code"] == "validation_error"
        assert body422["error"]["status"] == 422

    def test_bounded_pagination_and_session_create_validation(self, authed_client):
        # Create valid session
        r = authed_client.post(
            "/api/sessions",
            json={"session_id": "S-P2-NEW", "user_id": 1, "package_id": 900},
        )
        assert r.status_code == 200
        data = r.json()
        assert data["session_id"] == "S-P2-NEW"
        assert "capture_quota" in data

        # Duplicate session_id -> 409 Conflict with structured error envelope
        dup = authed_client.post(
            "/api/sessions",
            json={"session_id": "S-P2-NEW", "user_id": 1, "package_id": 900},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "http_409"

        # Invalid foreign key -> 400 Bad Request
        bad_fk = authed_client.post(
            "/api/sessions",
            json={"session_id": "S-P2-BADFK", "user_id": 999999, "package_id": 900},
        )
        assert bad_fk.status_code == 400

        # Pagination limit & offset
        page1 = authed_client.get("/api/sessions?limit=1&offset=0").json()
        page2 = authed_client.get("/api/sessions?limit=1&offset=1").json()
        assert len(page1) == 1
        assert len(page2) == 1
        assert page1[0]["session_id"] != page2[0]["session_id"]

        # Negative offset rejected
        assert authed_client.get("/api/transactions?offset=-1").status_code == 422
        assert authed_client.get("/api/packages?limit=0").status_code == 422
        assert authed_client.get("/api/vouchers?limit=501").status_code == 422
