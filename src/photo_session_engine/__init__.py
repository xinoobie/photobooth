"""Photo Session Engine — session lifecycle and immutable entitlement policy."""

from .entitlement import (
    DEFAULT_DURATION_SECONDS,
    DEFAULT_FILTERS,
    EntitlementError,
    EntitlementSnapshot,
    build_entitlement_snapshot,
)
from .session import PhotoSession, SessionManager, SessionPhoto, SessionState

__all__ = [
    "DEFAULT_DURATION_SECONDS",
    "DEFAULT_FILTERS",
    "EntitlementError",
    "EntitlementSnapshot",
    "PhotoSession",
    "SessionManager",
    "SessionPhoto",
    "SessionState",
    "build_entitlement_snapshot",
]
