"""Optional isolated Sony Camera Remote SDK backend (e.g., Sony ZV-E10).

Per Master Architecture §8:
- Vendor SDK adapters must remain strictly isolated and optional.
- The application must operate cleanly on OpenCV/UVC when no Sony SDK is
  installed or licensed.
- This backend never imports unavailable native libraries eagerly and returns
  ``is_available() == False`` unless explicit SDK activation and runtime
  bindings are present.
"""

from __future__ import annotations

import importlib.util
import os
from typing import Iterable

from app_core.logging_config import get_logger
from ..base import Camera, CameraBackend

logger = get_logger("xinoobie.camera_engine.sony_sdk")


class SonySDKBackend(CameraBackend):
    """Isolated optional vendor SDK backend for Sony cameras (ZV-E10, Alpha)."""

    name = "sony_sdk"

    def __init__(self, sdk_module_name: str = "sony_camera_remote_sdk") -> None:
        self._sdk_module_name = sdk_module_name

    def is_available(self) -> bool:
        """True only when explicitly enabled and the vendor SDK binding exists."""
        if os.environ.get("SONY_CAMERA_SDK_ENABLED", "").strip() != "1":
            return False
        return importlib.util.find_spec(self._sdk_module_name) is not None

    def discover(self, busy_ids: Iterable[str] = ()) -> list[Camera]:
        if not self.is_available():
            return []
        logger.info("Sony SDK backend enabled; vendor discovery hook ready")
        return []


__all__ = ["SonySDKBackend"]
