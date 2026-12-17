"""Photo Session Engine — session lifecycle, entitlements, and capture workflow."""

from .entitlement import (
    DEFAULT_DURATION_SECONDS,
    DEFAULT_FILTERS,
    EntitlementError,
    EntitlementSnapshot,
    build_entitlement_snapshot,
)
from .session import PhotoSession, SessionManager, SessionPhoto, SessionState
from .workflow import (
    CaptureWorkflow,
    SessionRecoveryStore,
    TERMINAL_STATES,
    VALID_TRANSITIONS,
    WorkflowState,
    WorkflowTransitionError,
)

__all__ = [
    "CaptureWorkflow",
    "DEFAULT_DURATION_SECONDS",
    "DEFAULT_FILTERS",
    "EntitlementError",
    "EntitlementSnapshot",
    "PhotoSession",
    "SessionManager",
    "SessionPhoto",
    "SessionRecoveryStore",
    "SessionState",
    "TERMINAL_STATES",
    "VALID_TRANSITIONS",
    "WorkflowState",
    "WorkflowTransitionError",
    "build_entitlement_snapshot",
]
