"""Countdown screen: big glowing ring, then the camera fires."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel

from app_core.config import Config
from camera_engine import get_camera_manager

from ..theme import heading
from ..widgets import CountdownRing
from .base_screen import BaseScreen


class CountdownScreen(BaseScreen):
    """3 - 2 - 1, then triggers real camera capture and moves to capture review."""

    START_VALUE = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self._countdown_timer = QTimer(self)
        self._countdown_timer.timeout.connect(self._countdown_tick)
        self._countdown_value = self.START_VALUE

    def setup_ui(self):
        lay = self.build_page(dark=True, shadow=False)
        lay.addStretch(1)
        self.ring = CountdownRing(self.START_VALUE)
        lay.addWidget(self.ring, 3, alignment=Qt.AlignCenter)
        self.ready_label = QLabel("Get Ready!")
        self.ready_label.setAlignment(Qt.AlignCenter)
        self.ready_label.setStyleSheet(heading(56, "#FFFFFF", 800))
        lay.addWidget(self.ready_label)
        lay.addStretch(1)

    def showEvent(self, event):
        """Every visit starts a fresh 3-2-1."""
        super().showEvent(event)
        self._countdown_value = self.START_VALUE
        self.ring.set_value(self._countdown_value)
        self._countdown_timer.start(1000)

    def hideEvent(self, event):
        self._countdown_timer.stop()
        super().hideEvent(event)

    def _countdown_tick(self):
        """Decrement countdown every second."""
        self._countdown_value -= 1
        if self._countdown_value <= 0:
            self._countdown_value = 0
            self._on_countdown_complete()
            return
        self.ring.set_value(self._countdown_value)
        self.logger.info("Countdown: %d", self._countdown_value)

    def _capture_from_camera(self) -> None:
        """Capture real photo(s) from the active camera into ``main_window.captured_photos``."""
        mw = self.main_window()
        if mw is None:
            return
        cam_mgr = get_camera_manager()
        if not cam_mgr.is_camera_connected():
            self.logger.warning(
                "Countdown finished with no connected camera; captured_photos left empty"
            )
            if not getattr(mw, "captured_photos", None):
                mw.captured_photos = []
            return

        session_id = getattr(mw, "session_id", None) or "session"
        save_dir = Config.instance().data_dir / "photos" / str(session_id)
        save_dir.mkdir(parents=True, exist_ok=True)

        retake_idx = getattr(mw, "_retake_index", None)
        existing = list(getattr(mw, "captured_photos", None) or [])
        if retake_idx is not None:
            mw._retake_index = None
            path = cam_mgr.capture(save_dir=save_dir, prefix=f"retake_{retake_idx + 1}")
            if path:
                if 0 <= retake_idx < len(existing):
                    existing[retake_idx] = path
                else:
                    existing.append(path)
                mw.captured_photos = existing
                self.logger.info("Retake photo %d captured: %s", retake_idx + 1, path)
            return

        pkg = getattr(mw, "package", None) or {}
        target_count = max(1, int(pkg.get("photo_count", 2)))
        shots: list[str] = []
        for idx in range(target_count):
            path = cam_mgr.capture(save_dir=save_dir, prefix=f"shot_{idx + 1}")
            if path:
                shots.append(path)
        mw.captured_photos = shots
        self.logger.info("Captured %d/%d real camera photo(s)", len(shots), target_count)

    def _on_countdown_complete(self):
        self._countdown_timer.stop()
        self.ring.set_value(0)
        self.logger.info("Countdown complete - trigger capture")
        self._capture_from_camera()
        self._transition_to_capture()

    def _transition_to_capture(self):
        self.go("capture")


class CountDownStageScreen(CountdownScreen):
    """Kept for backwards compatibility with the screens registry."""
