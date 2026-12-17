"""Immutable Entitlement Snapshot & Policy Evaluator (Phase 4).

An ``EntitlementSnapshot`` captures the exact commercial terms of a package at
the moment payment is verified. Once issued, subsequent edits to the package
catalogue must never alter an existing entitlement.

Runtime authorization (capture, retake, session duration, print, filter, frame,
effect, and digital gallery access) evaluates exclusively against this snapshot.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional


DEFAULT_DURATION_SECONDS = 900
DEFAULT_FILTERS: tuple[str, ...] = ("soft_flash_beauty",)
_BASELINE_NOOP_KEYS = frozenset({"", "none", "normal", "default"})


class EntitlementError(ValueError):
    """Raised when an operation violates a session's immutable entitlement."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _parse_str_tuple(raw: Any, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if raw is None:
        return default
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return default
        try:
            parsed = json.loads(stripped)
        except ValueError:
            return tuple(p.strip() for p in stripped.split(",") if p.strip())
        raw = parsed
    if isinstance(raw, dict):
        # Accept legacy dict storage by treating keys as allowed items.
        return tuple(str(k).strip() for k in raw.keys() if str(k).strip())
    if isinstance(raw, (list, tuple, set, frozenset)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    return default


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class EntitlementSnapshot:
    """Immutable snapshot of purchased session entitlements."""

    entitlement_id: str
    session_id: str
    transaction_id: Optional[int]
    package_id: Optional[int]
    package_snapshot: Mapping[str, Any]
    capture_quota: int
    retake_quota: int
    duration_seconds: int
    print_quota: int
    allowed_filters: tuple[str, ...]
    allowed_frames: tuple[str, ...]
    allowed_effects: tuple[str, ...]
    gallery_entitled: bool
    gallery_expires_at: Optional[str]
    revoked: bool
    created_at: str

    def assert_active(self) -> None:
        if self.revoked:
            raise EntitlementError(
                "ENTITLEMENT_REVOKED",
                f"Entitlement {self.entitlement_id} has been revoked",
            )

    def assert_within_duration(self, elapsed_seconds: float) -> None:
        self.assert_active()
        if self.duration_seconds > 0 and elapsed_seconds > self.duration_seconds:
            raise EntitlementError(
                "SESSION_DURATION_EXPIRED",
                f"Session duration limit ({self.duration_seconds}s) exceeded",
            )

    def assert_can_capture(
        self, current_captures: int, elapsed_seconds: float = 0.0
    ) -> None:
        self.assert_within_duration(elapsed_seconds)
        if current_captures >= self.capture_quota:
            raise EntitlementError(
                "CAPTURE_QUOTA_EXCEEDED",
                f"Capture quota exhausted ({current_captures}/{self.capture_quota})",
            )

    def assert_can_retake(
        self, current_retakes: int, elapsed_seconds: float = 0.0
    ) -> None:
        self.assert_within_duration(elapsed_seconds)
        if current_retakes >= self.retake_quota:
            raise EntitlementError(
                "RETAKE_QUOTA_EXCEEDED",
                f"Retake quota exhausted ({current_retakes}/{self.retake_quota})",
            )

    def assert_can_print(self, current_prints: int, quantity: int = 1) -> None:
        self.assert_active()
        if quantity < 1:
            raise EntitlementError("INVALID_PRINT_QUANTITY", "Print quantity must be >= 1")
        if current_prints + quantity > self.print_quota:
            raise EntitlementError(
                "PRINT_QUOTA_EXCEEDED",
                f"Print quota exceeded (used={current_prints}, requested={quantity}, "
                f"quota={self.print_quota})",
            )

    def assert_filter_allowed(self, filter_key: str) -> None:
        self.assert_active()
        normalized = (filter_key or "").strip().lower()
        if normalized in _BASELINE_NOOP_KEYS:
            return
        allowed = {f.lower() for f in self.allowed_filters}
        if "*" in allowed or normalized in allowed:
            return
        raise EntitlementError(
            "FILTER_NOT_ALLOWED",
            f"Filter '{filter_key}' is not included in this package entitlement",
        )

    def assert_frame_allowed(self, frame_key: str) -> None:
        self.assert_active()
        normalized = (frame_key or "").strip().lower()
        if normalized in _BASELINE_NOOP_KEYS:
            return
        allowed = {f.lower() for f in self.allowed_frames}
        if "*" in allowed or normalized in allowed:
            return
        raise EntitlementError(
            "FRAME_NOT_ALLOWED",
            f"Frame '{frame_key}' is not included in this package entitlement",
        )

    def assert_effect_allowed(self, effect_key: str) -> None:
        self.assert_active()
        normalized = (effect_key or "").strip().lower()
        if normalized in _BASELINE_NOOP_KEYS:
            return
        allowed = {e.lower() for e in self.allowed_effects}
        if "*" in allowed or normalized in allowed:
            return
        raise EntitlementError(
            "EFFECT_NOT_ALLOWED",
            f"Effect '{effect_key}' is not included in this package entitlement",
        )

    def assert_gallery_allowed(self, now: Optional[datetime] = None) -> None:
        self.assert_active()
        if not self.gallery_entitled:
            raise EntitlementError(
                "GALLERY_NOT_ENTITLED",
                "Digital gallery delivery is not included in this entitlement",
            )
        exp = _parse_iso_utc(self.gallery_expires_at)
        if exp is not None:
            ref = now or datetime.now(timezone.utc)
            if ref.tzinfo is None:
                ref = ref.replace(tzinfo=timezone.utc)
            if ref.astimezone(timezone.utc) > exp:
                raise EntitlementError(
                    "GALLERY_EXPIRED",
                    f"Gallery entitlement expired at {self.gallery_expires_at}",
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "entitlement_id": self.entitlement_id,
            "session_id": self.session_id,
            "transaction_id": self.transaction_id,
            "package_id": self.package_id,
            "package_snapshot": dict(self.package_snapshot),
            "capture_quota": self.capture_quota,
            "retake_quota": self.retake_quota,
            "duration_seconds": self.duration_seconds,
            "print_quota": self.print_quota,
            "filters": list(self.allowed_filters),
            "frames": list(self.allowed_frames),
            "effects": list(self.allowed_effects),
            "gallery_entitled": self.gallery_entitled,
            "gallery_expires_at": self.gallery_expires_at,
            "revoked": self.revoked,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EntitlementSnapshot":
        snap_raw = data.get("package_snapshot", {})
        if isinstance(snap_raw, str):
            try:
                snap_raw = json.loads(snap_raw)
            except ValueError:
                snap_raw = {}
        return cls(
            entitlement_id=str(data["entitlement_id"]),
            session_id=str(data["session_id"]),
            transaction_id=data.get("transaction_id"),
            package_id=data.get("package_id"),
            package_snapshot=dict(snap_raw or {}),
            capture_quota=int(data.get("capture_quota", 0) or 0),
            retake_quota=int(data.get("retake_quota", 0) or 0),
            duration_seconds=int(data.get("duration_seconds", 0) or 0),
            print_quota=int(data.get("print_quota", 0) or 0),
            allowed_filters=_parse_str_tuple(
                data.get("filters", data.get("allowed_filters")), ()
            ),
            allowed_frames=_parse_str_tuple(
                data.get("frames", data.get("allowed_frames")), ()
            ),
            allowed_effects=_parse_str_tuple(
                data.get("effects", data.get("allowed_effects")), ()
            ),
            gallery_entitled=bool(data.get("gallery_entitled", False)),
            gallery_expires_at=data.get("gallery_expires_at"),
            revoked=bool(data.get("revoked", False)),
            created_at=str(data.get("created_at", "")),
        )


def _attr(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def build_entitlement_snapshot(
    *,
    entitlement_id: str,
    session_id: str,
    transaction_id: Optional[int],
    package: Any,
    amount_paid: float,
    package_id: Optional[int] = None,
    created_at: Optional[str] = None,
    gallery_expires_at: Optional[str] = None,
) -> EntitlementSnapshot:
    """Construct a frozen entitlement snapshot from a purchased package."""
    resolved_pkg_id = package_id if package_id is not None else _attr(package, "id")
    capture_quota = int(_attr(package, "photo_count", 3) or 3)
    retake_raw = _attr(package, "retake_limit", None)
    retake_quota = int(retake_raw) if retake_raw is not None else 2
    duration_raw = _attr(package, "duration_seconds", None)
    duration_seconds = (
        int(duration_raw) if duration_raw is not None else DEFAULT_DURATION_SECONDS
    )
    print_raw = _attr(package, "print_quota", None)
    print_quota = int(print_raw) if print_raw is not None else 0

    filters = _parse_str_tuple(
        _attr(package, "allowed_filters", None), DEFAULT_FILTERS
    )
    frames = _parse_str_tuple(_attr(package, "allowed_frames", None), ())
    effects = _parse_str_tuple(_attr(package, "allowed_effects", None), ())
    gallery_raw = _attr(package, "gallery_entitled", None)
    gallery_entitled = True if gallery_raw is None else bool(gallery_raw)

    snapshot_payload = {
        "id": resolved_pkg_id,
        "name": _attr(package, "name", "?") or "?",
        "price": float(amount_paid),
    }

    return EntitlementSnapshot(
        entitlement_id=entitlement_id,
        session_id=str(session_id),
        transaction_id=transaction_id,
        package_id=resolved_pkg_id,
        package_snapshot=snapshot_payload,
        capture_quota=capture_quota,
        retake_quota=retake_quota,
        duration_seconds=duration_seconds,
        print_quota=print_quota,
        allowed_filters=filters,
        allowed_frames=frames,
        allowed_effects=effects,
        gallery_entitled=gallery_entitled,
        gallery_expires_at=gallery_expires_at,
        revoked=False,
        created_at=created_at or datetime.now(timezone.utc).isoformat(),
    )


__all__ = [
    "DEFAULT_DURATION_SECONDS",
    "DEFAULT_FILTERS",
    "EntitlementError",
    "EntitlementSnapshot",
    "build_entitlement_snapshot",
]
