"""Deterministic Capture Workflow State Machine & Crash Recovery Store (Phase 7).

Orchestrates the end-to-end capture sequence driven strictly by a session's
immutable ``EntitlementSnapshot``:

    CREATED -> READY -> COUNTDOWN -> CAPTURING -> (COUNTDOWN | REVIEW)
    REVIEW  -> RETAKING -> COUNTDOWN -> CAPTURING -> REVIEW
    REVIEW  -> COMPLETED
    any non-terminal -> CANCELLED | TIMED_OUT
    crash/restart -> RECOVERED -> (READY | REVIEW | COMPLETED | CANCELLED)

Every state change is persisted atomically via ``SessionRecoveryStore`` so an
interrupted booth session recovers with its exact remaining capture and retake
quotas (never granting extra shots on restart).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app_core.config import Config
from app_core.logging_config import get_logger
from app_core.utils import atomic_save, ensure_dir
from .entitlement import EntitlementError, EntitlementSnapshot
from .session import PhotoSession, SessionPhoto, SessionState

logger = get_logger("xinoobie.photo_session_engine.workflow")


class WorkflowState:
    """Canonical capture workflow states."""

    CREATED = SessionState.CREATED
    READY = SessionState.READY
    COUNTDOWN = SessionState.COUNTDOWN
    CAPTURING = SessionState.CAPTURING
    REVIEW = "review"
    RETAKING = "retaking"
    COMPLETED = SessionState.COMPLETED
    CANCELLED = SessionState.CANCELLED
    TIMED_OUT = "timed_out"
    RECOVERED = SessionState.RECOVERED


TERMINAL_STATES: frozenset[str] = frozenset(
    {WorkflowState.COMPLETED, WorkflowState.CANCELLED, WorkflowState.TIMED_OUT}
)

VALID_TRANSITIONS: dict[str, frozenset[str]] = {
    WorkflowState.CREATED: frozenset(
        {WorkflowState.READY, WorkflowState.CANCELLED, WorkflowState.TIMED_OUT}
    ),
    WorkflowState.READY: frozenset(
        {WorkflowState.COUNTDOWN, WorkflowState.CANCELLED, WorkflowState.TIMED_OUT}
    ),
    WorkflowState.COUNTDOWN: frozenset(
        {WorkflowState.CAPTURING, WorkflowState.CANCELLED, WorkflowState.TIMED_OUT}
    ),
    WorkflowState.CAPTURING: frozenset(
        {
            WorkflowState.COUNTDOWN,
            WorkflowState.REVIEW,
            WorkflowState.CANCELLED,
            WorkflowState.TIMED_OUT,
        }
    ),
    WorkflowState.REVIEW: frozenset(
        {
            WorkflowState.RETAKING,
            WorkflowState.COMPLETED,
            WorkflowState.CANCELLED,
            WorkflowState.TIMED_OUT,
        }
    ),
    WorkflowState.RETAKING: frozenset(
        {
            WorkflowState.COUNTDOWN,
            WorkflowState.REVIEW,
            WorkflowState.CANCELLED,
            WorkflowState.TIMED_OUT,
        }
    ),
    WorkflowState.RECOVERED: frozenset(
        {
            WorkflowState.READY,
            WorkflowState.REVIEW,
            WorkflowState.COMPLETED,
            WorkflowState.CANCELLED,
            WorkflowState.TIMED_OUT,
        }
    ),
    WorkflowState.COMPLETED: frozenset(),
    WorkflowState.CANCELLED: frozenset(),
    WorkflowState.TIMED_OUT: frozenset(),
}


class WorkflowTransitionError(ValueError):
    """Raised when an invalid capture workflow state transition is attempted."""

    def __init__(self, current: str, target: str, reason: str = "") -> None:
        msg = f"Invalid workflow transition {current!r} -> {target!r}"
        if reason:
            msg += f": {reason}"
        super().__init__(msg)
        self.current = current
        self.target = target
        self.reason = reason


class SessionRecoveryStore:
    """Crash-safe atomic JSON checkpoint store for interrupted capture sessions."""

    def __init__(self, recovery_dir: Optional[Path] = None) -> None:
        self._dir = Path(recovery_dir or (Config.instance().data_dir / "recovery"))
        ensure_dir(self._dir)

    @property
    def recovery_dir(self) -> Path:
        return self._dir

    def _path_for(self, session_id: str) -> Path:
        safe = "".join(c for c in session_id if c.isalnum() or c in ("-", "_"))
        if not safe:
            raise ValueError("Invalid session_id for recovery checkpoint")
        return self._dir / f"{safe}.recovery.json"

    def save(self, workflow: "CaptureWorkflow") -> Path:
        payload = workflow.to_checkpoint()
        data = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8")
        return atomic_save(self._path_for(workflow.session.session_id), data)

    def clear(self, session_id: str) -> None:
        path = self._path_for(session_id)
        if path.exists():
            path.unlink(missing_ok=True)

    def list_recoverable(self) -> list[str]:
        ids: list[str] = []
        for path in sorted(self._dir.glob("*.recovery.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if raw.get("state") not in TERMINAL_STATES and raw.get("session_id"):
                    ids.append(str(raw["session_id"]))
            except Exception:
                logger.warning("Ignoring corrupt recovery file: %s", path)
        return ids

    def load(self, session_id: str) -> Optional["CaptureWorkflow"]:
        path = self._path_for(session_id)
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        return CaptureWorkflow.from_checkpoint(raw, recovery_store=self)


class CaptureWorkflow:
    """Deterministic capture workflow controller enforcing purchased entitlements."""

    def __init__(
        self,
        session: PhotoSession,
        entitlement: EntitlementSnapshot,
        *,
        countdown_seconds: int = 3,
        recovery_store: Optional[SessionRecoveryStore] = None,
        initial_state: str = WorkflowState.CREATED,
    ) -> None:
        session.bind_entitlement(entitlement)
        self.session = session
        self.entitlement = entitlement
        self.countdown_seconds = max(1, int(countdown_seconds))
        self.countdown_remaining: int = 0
        self.retake_target_index: Optional[int] = None
        self.replaced_photos: list[str] = []
        self.cancel_reason: Optional[str] = None
        self.history: list[dict[str, Any]] = []
        self._recovery_store = recovery_store
        self.state = initial_state
        self.session.state = initial_state

    # ---- derived quota views ---------------------------------------------
    @property
    def remaining_captures(self) -> int:
        return max(0, self.entitlement.capture_quota - len(self.session.photos))

    @property
    def remaining_retakes(self) -> int:
        return max(0, self.entitlement.retake_quota - self.session.retakes)

    def remaining_seconds(self, elapsed_seconds: float) -> float:
        if self.entitlement.duration_seconds <= 0:
            return float("inf")
        return max(0.0, float(self.entitlement.duration_seconds) - float(elapsed_seconds))

    # ---- internal transition & persistence -------------------------------
    def _transition(self, target: str, note: str = "") -> None:
        allowed = VALID_TRANSITIONS.get(self.state, frozenset())
        if target not in allowed:
            raise WorkflowTransitionError(self.state, target, note)
        prev = self.state
        self.state = target
        self.session.state = target
        self.history.append(
            {
                "from": prev,
                "to": target,
                "note": note,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        if self._recovery_store is not None:
            if target in TERMINAL_STATES:
                self._recovery_store.clear(self.session.session_id)
            else:
                self._recovery_store.save(self)

    # ---- lifecycle actions -----------------------------------------------
    def prepare(self, *, elapsed_seconds: float = 0.0) -> str:
        """Transition CREATED/RECOVERED -> READY after validating active entitlement."""
        self.entitlement.assert_within_duration(elapsed_seconds)
        if self.session.start_time is None:
            self.session.start_time = datetime.now(timezone.utc)
        self._transition(WorkflowState.READY, "session_prepared")
        return self.state

    def resume_recovered(self, *, elapsed_seconds: float = 0.0) -> str:
        """Deterministically route a RECOVERED workflow back to READY or REVIEW."""
        if self.state != WorkflowState.RECOVERED:
            raise WorkflowTransitionError(
                self.state, WorkflowState.READY, "only RECOVERED workflows can resume"
            )
        if self.check_timeout(elapsed_seconds):
            return self.state
        if self.remaining_captures > 0:
            self._transition(WorkflowState.READY, "recovered_with_remaining_captures")
        else:
            self._transition(WorkflowState.REVIEW, "recovered_to_review")
        return self.state

    def start_countdown(
        self,
        countdown_seconds: Optional[int] = None,
        *,
        elapsed_seconds: float = 0.0,
    ) -> int:
        """Enter COUNTDOWN for the next capture or scheduled retake."""
        if self.check_timeout(elapsed_seconds):
            raise EntitlementError(
                "SESSION_DURATION_EXPIRED",
                f"Session duration limit ({self.entitlement.duration_seconds}s) exceeded",
            )
        if self.retake_target_index is None:
            self.entitlement.assert_can_capture(len(self.session.photos), elapsed_seconds)
        else:
            self.entitlement.assert_within_duration(elapsed_seconds)
        seconds = max(
            1,
            int(self.countdown_seconds if countdown_seconds is None else countdown_seconds),
        )
        self.countdown_remaining = seconds
        self._transition(WorkflowState.COUNTDOWN, f"countdown={seconds}s")
        return self.countdown_remaining

    def tick_countdown(self, seconds: int = 1, *, elapsed_seconds: float = 0.0) -> str:
        """Advance countdown deterministically; enters CAPTURING at 0."""
        if self.state != WorkflowState.COUNTDOWN:
            raise WorkflowTransitionError(
                self.state, WorkflowState.CAPTURING, "countdown is not active"
            )
        if self.check_timeout(elapsed_seconds):
            return self.state
        self.countdown_remaining = max(0, self.countdown_remaining - max(1, int(seconds)))
        if self.countdown_remaining == 0:
            self._transition(WorkflowState.CAPTURING, "countdown_complete")
        elif self._recovery_store is not None:
            self._recovery_store.save(self)
        return self.state

    def complete_capture(self, file_path: str, *, elapsed_seconds: float = 0.0) -> SessionPhoto:
        """Record a captured photo and advance deterministically to COUNTDOWN or REVIEW."""
        if self.state != WorkflowState.CAPTURING:
            raise WorkflowTransitionError(
                self.state, WorkflowState.REVIEW, "not currently in CAPTURING state"
            )
        if self.check_timeout(elapsed_seconds):
            raise EntitlementError(
                "SESSION_DURATION_EXPIRED",
                f"Session duration limit ({self.entitlement.duration_seconds}s) exceeded",
            )

        if self.retake_target_index is not None:
            idx = self.retake_target_index
            old = self.session.photos[idx]
            self.replaced_photos.append(old.file_path)
            replacement = SessionPhoto(
                photo_id=old.photo_id,
                file_path=file_path,
                captures=old.captures + 1,
                plate_number=old.plate_number,
                capture_time=datetime.now(timezone.utc),
                order=old.order,
            )
            self.session.photos[idx] = replacement
            self.retake_target_index = None
            self._transition(WorkflowState.REVIEW, f"retake_slot={idx}")
            return replacement

        photo = self.session.add_photo(
            file_path,
            order=len(self.session.photos),
            elapsed_seconds=elapsed_seconds,
        )
        if self.remaining_captures > 0:
            self.countdown_remaining = self.countdown_seconds
            self._transition(
                WorkflowState.COUNTDOWN,
                f"shot={len(self.session.photos)}/{self.entitlement.capture_quota}",
            )
        else:
            self._transition(WorkflowState.REVIEW, "capture_quota_filled")
        return photo

    def request_retake(self, slot_index: int, *, elapsed_seconds: float = 0.0) -> int:
        """Consume one retake quota slot and prepare to reshoot ``slot_index``."""
        if self.state != WorkflowState.REVIEW:
            raise WorkflowTransitionError(
                self.state, WorkflowState.RETAKING, "retake only allowed from REVIEW"
            )
        if self.check_timeout(elapsed_seconds):
            raise EntitlementError(
                "SESSION_DURATION_EXPIRED",
                f"Session duration limit ({self.entitlement.duration_seconds}s) exceeded",
            )
        if slot_index < 0 or slot_index >= len(self.session.photos):
            raise IndexError(
                f"Invalid photo slot {slot_index} (have {len(self.session.photos)})"
            )
        used = self.session.record_retake(elapsed_seconds=elapsed_seconds)
        self.retake_target_index = slot_index
        self._transition(WorkflowState.RETAKING, f"slot={slot_index},retake={used}")
        return used

    def check_timeout(self, elapsed_seconds: float) -> bool:
        """Transition to TIMED_OUT if duration limit has been exceeded."""
        if self.state in TERMINAL_STATES:
            return self.state == WorkflowState.TIMED_OUT
        if (
            self.entitlement.duration_seconds > 0
            and elapsed_seconds > self.entitlement.duration_seconds
        ):
            self.session.end_time = datetime.now(timezone.utc)
            self._transition(
                WorkflowState.TIMED_OUT,
                f"elapsed={elapsed_seconds:.1f}s>limit={self.entitlement.duration_seconds}s",
            )
            return True
        return False

    def cancel(self, reason: str = "user_cancelled") -> str:
        """Deterministically cancel the capture workflow."""
        if self.state == WorkflowState.CANCELLED:
            return self.state
        self.cancel_reason = reason
        self.session.cancelled = True
        self.session.end_time = datetime.now(timezone.utc)
        self._transition(WorkflowState.CANCELLED, reason)
        return self.state

    def complete(self) -> str:
        """Finalize capture workflow once photos are captured and reviewed."""
        if not self.session.photos:
            raise WorkflowTransitionError(
                self.state, WorkflowState.COMPLETED, "cannot complete with 0 photos"
            )
        self.session.end_time = datetime.now(timezone.utc)
        self._transition(WorkflowState.COMPLETED, f"photos={len(self.session.photos)}")
        return self.state

    # ---- checkpoint serialization ----------------------------------------
    def to_checkpoint(self) -> dict[str, Any]:
        return {
            "session_id": self.session.session_id,
            "user_id": self.session.user_id,
            "layout": self.session.layout,
            "frame": self.session.frame,
            "filter": self.session.filter,
            "state": self.state,
            "countdown_seconds": self.countdown_seconds,
            "countdown_remaining": self.countdown_remaining,
            "retake_target_index": self.retake_target_index,
            "retakes": self.session.retakes,
            "prints_used": self.session.prints_used,
            "replaced_photos": list(self.replaced_photos),
            "entitlement": self.entitlement.to_dict(),
            "photos": [
                {
                    "photo_id": p.photo_id,
                    "file_path": p.file_path,
                    "captures": p.captures,
                    "plate_number": p.plate_number,
                    "capture_time": p.capture_time.isoformat(),
                    "order": p.order,
                }
                for p in self.session.photos
            ],
            "history": list(self.history),
        }

    @classmethod
    def from_checkpoint(
        cls,
        data: dict[str, Any],
        *,
        recovery_store: Optional[SessionRecoveryStore] = None,
    ) -> "CaptureWorkflow":
        entitlement = EntitlementSnapshot.from_dict(data["entitlement"])
        photos = [
            SessionPhoto(
                photo_id=p["photo_id"],
                file_path=p["file_path"],
                captures=int(p.get("captures", 1)),
                plate_number=str(p.get("plate_number", "")),
                capture_time=datetime.fromisoformat(p["capture_time"]),
                order=int(p.get("order", 0)),
            )
            for p in data.get("photos", [])
        ]
        session = PhotoSession(
            session_id=str(data["session_id"]),
            user_id=str(data.get("user_id", "")),
            package=dict(entitlement.package_snapshot),
            layout=str(data.get("layout", "2x6")),
            frame=str(data.get("frame", "default")),
            filter=str(data.get("filter", "none")),
            state=WorkflowState.RECOVERED,
            photos=photos,
            retakes=int(data.get("retakes", 0)),
            max_retakes=entitlement.retake_quota,
            prints_used=int(data.get("prints_used", 0)),
            start_time=datetime.now(timezone.utc),
        )
        wf = cls(
            session=session,
            entitlement=entitlement,
            countdown_seconds=int(data.get("countdown_seconds", 3)),
            recovery_store=recovery_store,
            initial_state=WorkflowState.RECOVERED,
        )
        wf.replaced_photos = list(data.get("replaced_photos", []))
        wf.history = list(data.get("history", []))
        wf.history.append(
            {
                "from": str(data.get("state", "unknown")),
                "to": WorkflowState.RECOVERED,
                "note": "recovered_from_checkpoint",
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return wf


__all__ = [
    "CaptureWorkflow",
    "SessionRecoveryStore",
    "TERMINAL_STATES",
    "VALID_TRANSITIONS",
    "WorkflowState",
    "WorkflowTransitionError",
]
