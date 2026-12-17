"""Phase 10 tests: Durable restart recovery, non-blocking worker, bounded retries, print quota."""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from api import printing as printing_api
from api.main import app
from printing_engine import (
    PaperSize,
    PrintHistoryStore,
    PrintJob,
    PrintManager,
    PrintQuotaExceededError,
    PrintStatus,
)
from printing_engine.printer_backend import PrinterBackend


class _WorkingBackend(PrinterBackend):
    name = "working-test"

    def connect(self) -> bool:
        return True

    def disconnect(self) -> bool:
        return True

    def print(self, job: PrintJob) -> bool:
        job.progress = 100.0
        return True

    def cancel(self) -> bool:
        return True

    def get_status(self) -> dict:
        return {"name": self.name}


class _SlowCrashingBackend(PrinterBackend):
    name = "slow-crash-test"

    def connect(self) -> bool:
        return True

    def disconnect(self) -> bool:
        return True

    def print(self, job: PrintJob) -> bool:
        time.sleep(0.25)
        raise RuntimeError("paper jam")

    def cancel(self) -> bool:
        return True

    def get_status(self) -> dict:
        return {"name": self.name}


def _wait_status(
    job: PrintJob,
    expected: str,
    store: PrintHistoryStore | None = None,
    timeout: float = 5.0,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if job.status == expected:
            if store is None:
                break
            rec = store.get(job.job_id)
            if rec is not None and rec["status"] == expected:
                break
        time.sleep(0.02)


class TestPrintDurabilityAndRestartRecovery:
    def test_unfinished_jobs_survive_restart_and_resume(self, tmp_path: Path):
        db_file = str(tmp_path / "print_restart.db")
        store = PrintHistoryStore(db_path=db_file)

        # Simulate jobs persisted right before an abrupt process crash:
        # 1) pending job (0/3 attempts) -> should recover and complete
        # 2) printing job (1/3 attempts) -> should recover and complete
        # 3) printing job already at max attempts (2/2) -> should fail cleanly
        j_pending = PrintJob(
            job_id="JOB-PEND-1",
            session_id="S-REC",
            photo_path="/tmp/a.png",
            status=PrintStatus.PENDING,
            attempts=0,
            max_attempts=3,
        )
        j_printing = PrintJob(
            job_id="JOB-MID-2",
            session_id="S-REC",
            photo_path="/tmp/b.png",
            status=PrintStatus.PRINTING,
            attempts=1,
            max_attempts=3,
        )
        j_exhausted = PrintJob(
            job_id="JOB-EXH-3",
            session_id="S-REC",
            photo_path="/tmp/c.png",
            status=PrintStatus.PRINTING,
            attempts=2,
            max_attempts=2,
        )
        for j in (j_pending, j_printing, j_exhausted):
            store.record(j)

        # Fresh PrintManager instance after simulated restart
        fresh_store = PrintHistoryStore(db_path=db_file)
        mgr = PrintManager(backend=_WorkingBackend(), history=fresh_store)
        try:
            recovered = mgr.recover_unfinished_jobs()
            assert {j.job_id for j in recovered} == {"JOB-PEND-1", "JOB-MID-2"}

            for j in recovered:
                _wait_status(j, PrintStatus.COMPLETED, store=fresh_store)
                assert j.status == PrintStatus.COMPLETED
                assert fresh_store.get(j.job_id)["status"] == PrintStatus.COMPLETED

            exh_rec = fresh_store.get("JOB-EXH-3")
            assert exh_rec["status"] == PrintStatus.FAILED
            assert "attempts_exhausted" in (exh_rec["error"] or "")
        finally:
            mgr.stop()


class TestNonBlockingAndPrintQuota:
    def test_slow_crashing_printer_never_blocks_caller_thread(self, tmp_path: Path):
        store = PrintHistoryStore(db_path=str(tmp_path / "nonblock.db"))
        mgr = PrintManager(backend=_SlowCrashingBackend(), history=store)
        mgr._retry_backoff = 0.01
        try:
            t0 = time.monotonic()
            job = mgr.add_job("S-NB", "/tmp/x.png", max_attempts=1)
            elapsed = time.monotonic() - t0
            # Enqueue must return immediately without waiting for the 250ms printer call
            assert elapsed < 0.15

            _wait_status(job, PrintStatus.FAILED)
            assert job.status == PrintStatus.FAILED
            assert "paper jam" in (job.error or "")
        finally:
            mgr.stop()

    def test_print_quota_enforced_in_manager(self, tmp_path: Path):
        store = PrintHistoryStore(db_path=str(tmp_path / "quota.db"))
        mgr = PrintManager(backend=_WorkingBackend(), history=store)
        try:
            j1 = mgr.add_job("S-Q", "/tmp/1.png", quantity=1, print_quota=2)
            _wait_status(j1, PrintStatus.COMPLETED)
            j2 = mgr.add_job("S-Q", "/tmp/2.png", quantity=1, print_quota=2)
            _wait_status(j2, PrintStatus.COMPLETED)

            with pytest.raises(PrintQuotaExceededError) as exc_info:
                mgr.add_job("S-Q", "/tmp/3.png", quantity=1, print_quota=2)
            assert exc_info.value.code == "PRINT_QUOTA_EXCEEDED"
            assert store.session_printed_quantity("S-Q") == 2
        finally:
            mgr.stop()

    def test_api_enforces_entitlement_print_quota_and_revocation(
        self, tmp_path: Path, monkeypatch
    ):
        store = PrintHistoryStore(db_path=str(tmp_path / "api_quota.db"))
        mgr = PrintManager(backend=_WorkingBackend(), history=store)
        monkeypatch.setattr(printing_api, "get_print_manager", lambda: mgr)

        ent_state = {"S-ENT-1": (1, False), "S-REV": (5, True)}
        monkeypatch.setattr(
            printing_api,
            "_lookup_entitlement_print_quota",
            lambda sid: ent_state.get(sid),
        )

        try:
            with TestClient(app) as client:
                tok = client.post(
                    "/api/auth/login",
                    json={"username": "admin", "password": "admin123"},
                ).json()["token"]
                headers = {"Authorization": f"Bearer {tok}"}

                # 1st print within quota=1 succeeds
                r1 = client.post(
                    "/api/print/jobs",
                    json={"session_id": "S-ENT-1", "photo_path": "/tmp/p.png", "quantity": 1},
                    headers=headers,
                )
                assert r1.status_code == 200, r1.text

                # 2nd print exceeds quota=1 -> 403 PRINT_QUOTA_EXCEEDED
                r2 = client.post(
                    "/api/print/jobs",
                    json={"session_id": "S-ENT-1", "photo_path": "/tmp/p.png", "quantity": 1},
                    headers=headers,
                )
                assert r2.status_code == 403
                assert r2.json()["detail"]["code"] == "PRINT_QUOTA_EXCEEDED"

                # Revoked entitlement -> 403 ENTITLEMENT_REVOKED
                r_rev = client.post(
                    "/api/print/jobs",
                    json={"session_id": "S-REV", "photo_path": "/tmp/p.png", "quantity": 1},
                    headers=headers,
                )
                assert r_rev.status_code == 403
                assert r_rev.json()["detail"]["code"] == "ENTITLEMENT_REVOKED"

                # Missing entitlement when enforce_entitlement=True -> 403 ENTITLEMENT_REQUIRED
                r_missing = client.post(
                    "/api/print/jobs",
                    json={
                        "session_id": "S-UNPAID",
                        "photo_path": "/tmp/p.png",
                        "enforce_entitlement": True,
                    },
                    headers=headers,
                )
                assert r_missing.status_code == 403
                assert r_missing.json()["detail"]["code"] == "ENTITLEMENT_REQUIRED"
        finally:
            mgr.stop()
