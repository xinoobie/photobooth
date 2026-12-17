"""Phase 7 tests: Capture workflow state machine, quotas, countdown, retake, timeout, recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from photo_session_engine import (
    CaptureWorkflow,
    EntitlementError,
    PhotoSession,
    SessionRecoveryStore,
    WorkflowState,
    WorkflowTransitionError,
    build_entitlement_snapshot,
)


def _make_workflow(
    tmp_path: Path,
    *,
    session_id: str = "S-P7-001",
    capture_quota: int = 2,
    retake_quota: int = 1,
    duration_seconds: int = 180,
    countdown_seconds: int = 3,
):
    store = SessionRecoveryStore(tmp_path / "recovery")
    ent = build_entitlement_snapshot(
        entitlement_id=f"ENT-{session_id}",
        session_id=session_id,
        transaction_id=101,
        package={
            "id": 5,
            "name": "Phase7 Strip",
            "price": 35000,
            "photo_count": capture_quota,
            "retake_limit": retake_quota,
            "duration_seconds": duration_seconds,
            "print_quota": 1,
        },
        amount_paid=35000,
    )
    sess = PhotoSession(
        session_id=session_id,
        user_id="1",
        package=dict(ent.package_snapshot),
        layout="2x6",
        frame="default",
        filter="soft_flash_beauty",
    )
    wf = CaptureWorkflow(
        sess,
        ent,
        countdown_seconds=countdown_seconds,
        recovery_store=store,
    )
    return wf, store


class TestCaptureWorkflowSequenceAndQuotas:
    def test_end_to_end_capture_sequence_follows_purchased_quota(self, tmp_path: Path):
        wf, store = _make_workflow(tmp_path, capture_quota=2, retake_quota=1, countdown_seconds=3)
        assert wf.state == WorkflowState.CREATED
        assert wf.remaining_captures == 2
        assert wf.remaining_retakes == 1

        # Cannot capture before preparing/counting down
        with pytest.raises(WorkflowTransitionError):
            wf.complete_capture("/tmp/early.jpg")

        assert wf.prepare(elapsed_seconds=1.0) == WorkflowState.READY
        assert wf.start_countdown(elapsed_seconds=2.0) == 3
        assert wf.state == WorkflowState.COUNTDOWN

        # Deterministic countdown ticks
        assert wf.tick_countdown(1, elapsed_seconds=3.0) == WorkflowState.COUNTDOWN
        assert wf.countdown_remaining == 2
        assert wf.tick_countdown(2, elapsed_seconds=5.0) == WorkflowState.CAPTURING
        assert wf.countdown_remaining == 0

        # Shot 1 of 2 -> automatically returns to COUNTDOWN for shot 2
        p1 = wf.complete_capture("/tmp/shot1.jpg", elapsed_seconds=6.0)
        assert p1.file_path == "/tmp/shot1.jpg"
        assert wf.state == WorkflowState.COUNTDOWN
        assert wf.remaining_captures == 1
        assert "S-P7-001" in store.list_recoverable()

        # Shot 2 of 2 -> fills quota and transitions to REVIEW
        assert wf.tick_countdown(3, elapsed_seconds=9.0) == WorkflowState.CAPTURING
        p2 = wf.complete_capture("/tmp/shot2.jpg", elapsed_seconds=10.0)
        assert p2.file_path == "/tmp/shot2.jpg"
        assert wf.state == WorkflowState.REVIEW
        assert wf.remaining_captures == 0

        # Complete session -> terminal COMPLETED and recovery checkpoint cleaned up
        assert wf.complete() == WorkflowState.COMPLETED
        assert store.list_recoverable() == []
        assert len(wf.session.photos) == 2

        # Terminal state blocks further transitions
        with pytest.raises(WorkflowTransitionError):
            wf.request_retake(0)

    def test_retake_replaces_slot_and_enforces_retake_quota(self, tmp_path: Path):
        wf, _store = _make_workflow(tmp_path, capture_quota=2, retake_quota=1, countdown_seconds=1)
        wf.prepare()
        wf.start_countdown()
        wf.tick_countdown(1)
        wf.complete_capture("/tmp/s1_orig.jpg")
        wf.tick_countdown(1)
        wf.complete_capture("/tmp/s2_orig.jpg")
        assert wf.state == WorkflowState.REVIEW

        # Out-of-bounds slot rejected
        with pytest.raises(IndexError):
            wf.request_retake(5)

        # Retake slot 0 (consumes 1/1 retake quota)
        assert wf.request_retake(0, elapsed_seconds=20.0) == 1
        assert wf.state == WorkflowState.RETAKING
        assert wf.remaining_retakes == 0

        wf.start_countdown(elapsed_seconds=21.0)
        wf.tick_countdown(1, elapsed_seconds=22.0)
        replaced = wf.complete_capture("/tmp/s1_retake.jpg", elapsed_seconds=23.0)
        assert replaced.file_path == "/tmp/s1_retake.jpg"
        assert replaced.captures == 2
        assert wf.state == WorkflowState.REVIEW
        assert [p.file_path for p in wf.session.photos] == [
            "/tmp/s1_retake.jpg",
            "/tmp/s2_orig.jpg",
        ]
        assert wf.replaced_photos == ["/tmp/s1_orig.jpg"]

        # Second retake exceeds quota (1/1 used)
        with pytest.raises(EntitlementError) as exc_info:
            wf.request_retake(1, elapsed_seconds=25.0)
        assert exc_info.value.code == "RETAKE_QUOTA_EXCEEDED"


class TestTimeoutCancellationAndRecovery:
    def test_timeout_transitions_deterministically_and_blocks_further_capture(
        self, tmp_path: Path
    ):
        wf, store = _make_workflow(
            tmp_path, session_id="S-TIMEOUT", capture_quota=2, duration_seconds=60, countdown_seconds=2
        )
        wf.prepare(elapsed_seconds=0.0)
        wf.start_countdown(elapsed_seconds=10.0)
        wf.tick_countdown(2, elapsed_seconds=12.0)
        wf.complete_capture("/tmp/before_timeout.jpg", elapsed_seconds=15.0)

        # Duration expires during countdown for shot 2
        assert wf.tick_countdown(1, elapsed_seconds=65.0) == WorkflowState.TIMED_OUT
        assert wf.state == WorkflowState.TIMED_OUT
        assert len(wf.session.photos) == 1  # already-captured photo preserved
        assert store.list_recoverable() == []

        with pytest.raises(EntitlementError) as exc_info:
            wf.start_countdown(elapsed_seconds=70.0)
        assert exc_info.value.code == "SESSION_DURATION_EXPIRED"

    def test_cancellation_is_deterministic_and_terminal(self, tmp_path: Path):
        wf, store = _make_workflow(tmp_path, session_id="S-CANCEL")
        wf.prepare()
        wf.start_countdown()
        assert wf.cancel("customer_pressed_exit") == WorkflowState.CANCELLED
        assert wf.session.cancelled is True
        assert wf.cancel_reason == "customer_pressed_exit"
        assert store.list_recoverable() == []

        # Idempotent cancel stays CANCELLED; capture is blocked
        assert wf.cancel("repeat") == WorkflowState.CANCELLED
        with pytest.raises(WorkflowTransitionError):
            wf.prepare()

    def test_crash_recovery_preserves_exact_photos_and_remaining_quotas(
        self, tmp_path: Path
    ):
        wf, store = _make_workflow(
            tmp_path, session_id="S-CRASH", capture_quota=2, retake_quota=1, countdown_seconds=1
        )
        wf.prepare()
        wf.start_countdown()
        wf.tick_countdown(1)
        wf.complete_capture("/tmp/crash_shot1.jpg")
        # Simulated crash right here after 1/2 captures!

        assert store.list_recoverable() == ["S-CRASH"]

        # New process reloads from atomic checkpoint
        recovered = store.load("S-CRASH")
        assert recovered is not None
        assert recovered.state == WorkflowState.RECOVERED
        assert len(recovered.session.photos) == 1
        assert recovered.session.photos[0].file_path == "/tmp/crash_shot1.jpg"
        assert recovered.remaining_captures == 1  # NO extra free shots!
        assert recovered.remaining_retakes == 1

        # Resuming routes to READY because 1 capture remains
        assert recovered.resume_recovered(elapsed_seconds=30.0) == WorkflowState.READY
        recovered.start_countdown(elapsed_seconds=31.0)
        recovered.tick_countdown(1, elapsed_seconds=32.0)
        recovered.complete_capture("/tmp/crash_shot2.jpg", elapsed_seconds=33.0)
        assert recovered.state == WorkflowState.REVIEW
        assert recovered.remaining_captures == 0

        # Simulate a second crash while in REVIEW -> resume routes directly to REVIEW
        recovered2 = store.load("S-CRASH")
        assert recovered2 is not None
        assert recovered2.state == WorkflowState.RECOVERED
        assert recovered2.resume_recovered(elapsed_seconds=40.0) == WorkflowState.REVIEW
        assert recovered2.complete() == WorkflowState.COMPLETED
        assert store.list_recoverable() == []
