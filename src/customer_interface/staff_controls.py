"""Staff-assisted kiosk controller with RBAC enforcement (Phase 11).

Per Master Architecture §2.2 & §7.2:
- Self-service (``customer``) and staff-assisted (``staff``) modes share the
  exact same payment verification, immutable ``EntitlementSnapshot``,
  ``CaptureWorkflow``, and ``PrintManager`` rules.
- UI mode controls available assistance actions, never session authorization.
- Every staff action verifies a live, unrevoked bearer token and RBAC role.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from app_core import security
from app_core.logging_config import get_logger
from photo_session_engine import CaptureWorkflow, EntitlementError, EntitlementSnapshot
from printing_engine import PrintManager

logger = get_logger("xinoobie.customer_interface.staff")


class OperatingMode:
    CUSTOMER = "customer"
    STAFF = "staff"


class StaffAuthorizationError(PermissionError):
    """Raised when an unauthenticated or under-privileged user attempts a staff action."""


@dataclass(frozen=True)
class StaffSessionContext:
    user_id: int
    role: str
    token: str


class StaffAssistController:
    """RBAC-enforced operator/admin controls shared with the customer desktop UI."""

    def __init__(self) -> None:
        self._staff_session: Optional[StaffSessionContext] = None
        self.action_log: list[dict[str, Any]] = []

    @property
    def current_staff(self) -> Optional[StaffSessionContext]:
        return self._staff_session

    def authenticate_token(self, token: Optional[str]) -> StaffSessionContext:
        """Validate a signed, unexpired, unrevoked bearer token for staff mode."""
        claims = security.verify_auth_token(token)
        if claims is None:
            raise StaffAuthorizationError("Valid staff bearer token required")
        user_id, role = claims
        if not security.role_has_access(role, security.OPERATOR_ROLES):
            raise StaffAuthorizationError(f"Role '{role}' is not permitted for staff mode")
        assert token is not None
        ctx = StaffSessionContext(user_id=user_id, role=role, token=token)
        self._staff_session = ctx
        self._record("staff.authenticated", {"user_id": user_id, "role": role})
        return ctx

    def clear_staff_session(self) -> None:
        self._staff_session = None

    def _require_role(self, allowed: frozenset[str], action_name: str) -> StaffSessionContext:
        if self._staff_session is None:
            raise StaffAuthorizationError(f"Staff authentication required for '{action_name}'")
        # Re-verify token on every action so revoked/expired tokens are rejected immediately.
        claims = security.verify_auth_token(self._staff_session.token)
        if claims is None:
            self._staff_session = None
            raise StaffAuthorizationError("Staff session token expired or revoked")
        user_id, role = claims
        if not security.role_has_access(role, allowed):
            raise StaffAuthorizationError(
                f"Role '{role}' is not authorized to perform '{action_name}'"
            )
        return StaffSessionContext(user_id=user_id, role=role, token=self._staff_session.token)

    def _record(self, action: str, details: dict[str, Any]) -> None:
        self.action_log.append(
            {
                "action": action,
                "details": details,
                "at": datetime.now(timezone.utc).isoformat(),
            }
        )

    # ── shared session authorization (identical for customer & staff modes) ─

    @staticmethod
    def assert_session_authorized(
        entitlement: Optional[EntitlementSnapshot],
    ) -> EntitlementSnapshot:
        """Both customer and staff flows require a verified, unrevoked entitlement."""
        if entitlement is None:
            raise EntitlementError(
                "ENTITLEMENT_REQUIRED",
                "Verified payment entitlement is required before capture",
            )
        entitlement.assert_active()
        return entitlement

    # ── RBAC-protected staff assistance actions ─────────────────────────────

    def restart_session(self, window: Any) -> str:
        """Reset booth session cleanly and return to Welcome (OPERATOR_ROLES)."""
        ctx = self._require_role(security.OPERATOR_ROLES, "restart_session")
        window.reset_session()
        self._record("staff.restart_session", {"user_id": ctx.user_id, "role": ctx.role})
        logger.info("Staff %s (%s) restarted booth session", ctx.user_id, ctx.role)
        return "welcome"

    def recover_retake(
        self,
        workflow: CaptureWorkflow,
        slot_index: int,
        *,
        elapsed_seconds: float = 0.0,
    ) -> int:
        """Trigger a retake through the shared entitlement-enforced workflow (OPERATOR_ROLES)."""
        ctx = self._require_role(security.OPERATOR_ROLES, "recover_retake")
        used = workflow.request_retake(slot_index, elapsed_seconds=elapsed_seconds)
        self._record(
            "staff.recover_retake",
            {
                "user_id": ctx.user_id,
                "role": ctx.role,
                "session_id": workflow.session.session_id,
                "slot_index": slot_index,
                "retakes_used": used,
            },
        )
        return used

    def retry_print(self, print_manager: PrintManager, job_id: str) -> bool:
        """Re-queue a failed/cancelled print job (OPERATOR_ROLES)."""
        ctx = self._require_role(security.OPERATOR_ROLES, "retry_print")
        ok = print_manager.retry_job(job_id)
        self._record(
            "staff.retry_print",
            {"user_id": ctx.user_id, "role": ctx.role, "job_id": job_id, "ok": ok},
        )
        return ok

    def lookup_transaction(
        self,
        fetcher: Callable[[str], Optional[dict[str, Any]]],
        reference: str,
    ) -> Optional[dict[str, Any]]:
        """Read-only transaction lookup for customer assistance (OPERATOR_ROLES)."""
        ctx = self._require_role(security.OPERATOR_ROLES, "lookup_transaction")
        result = fetcher(reference)
        self._record(
            "staff.lookup_transaction",
            {
                "user_id": ctx.user_id,
                "role": ctx.role,
                "reference": reference,
                "found": result is not None,
            },
        )
        return result

    def force_cancel_session(
        self, workflow: CaptureWorkflow, reason: str = "admin_force_cancel"
    ) -> str:
        """Force-cancel an active session (ADMIN_ROLES only — denied to staff/operator)."""
        ctx = self._require_role(security.ADMIN_ROLES, "force_cancel_session")
        state = workflow.cancel(reason)
        self._record(
            "admin.force_cancel_session",
            {
                "user_id": ctx.user_id,
                "role": ctx.role,
                "session_id": workflow.session.session_id,
                "reason": reason,
            },
        )
        return state


__all__ = [
    "OperatingMode",
    "StaffAssistController",
    "StaffAuthorizationError",
    "StaffSessionContext",
]
