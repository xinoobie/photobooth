"""Countdown screen: live preview + big glowing ring per shot (multi-pose)."""

from __future__ import annotations

import cv2
import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from app_core.config import Config
from camera_engine import get_camera_manager

from .. import art
from ..theme import heading, text_style
from ..widgets import CountdownRing
from .base_screen import BaseScreen


class CountdownScreen(BaseScreen):
    """Per-shot 3-2-1 countdown with live camera preview for every pose.

    For a 2-photo or 4-photo package, runs a separate 3-2-1 countdown for each
    pose so the customer can change poses between shots instead of snapping all
    photos at once. For retakes (``main_window._retake_index``), runs a single
    3-2-1 countdown and replaces only that slot.
    """

    START_VALUE = 3
    INTER_SHOT_DELAY_MS = 900
    PREVIEW_INTERVAL_MS = 33

    def __init__(self, parent=None):
        super().__init__(parent)
        self._countdown_timer = QTimer(self)
        self._countdown_timer.timeout.connect(self._countdown_tick)
        self._pause_timer = QTimer(self)
        self._pause_timer.setSingleShot(True)
        self._pause_timer.timeout.connect(self._begin_next_shot)
        self._preview_timer = QTimer(self)
        self._preview_timer.timeout.connect(self._on_preview_tick)
        self._flash_timer = QTimer(self)
        self._flash_timer.timeout.connect(self._tick_flash)
        self._flash_alpha = 0.0
        self._flash_overlay: QWidget | None = None

        self._countdown_value = self.START_VALUE
        self._current_shot = 1
        self._total_shots = 1
        self._retake_index = None
        self._shots_taken: list[str] = []
        self._last_frame_id = -1

    def setup_ui(self):
        lay = self.build_page(dark=True, shadow=False, margins=(48, 32, 48, 32))

        body = QHBoxLayout()
        body.setSpacing(36)

        # Left column: compact captured-shot thumbnail strip at top + live camera preview below
        left = QVBoxLayout()
        left.setSpacing(14)

        self._thumb_strip = QHBoxLayout()
        self._thumb_strip.setSpacing(12)
        self._thumb_strip.setContentsMargins(0, 0, 0, 0)
        self._thumb_labels: list[QLabel] = []
        left.addLayout(self._thumb_strip)

        self._preview_label = QLabel("Siap berpose...")
        self._preview_label.setAlignment(Qt.AlignCenter)
        self._preview_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self._preview_label.setMinimumSize(420, 280)
        self._preview_label.setStyleSheet(
            "background:rgba(255,255,255,0.05);border:1.5px solid rgba(255,255,255,0.18);"
            "border-radius:24px;font-size:22px;color:#CFC8F5;"
        )
        left.addWidget(self._preview_label, 1)
        body.addLayout(left, 6)

        # Right: shot counter + big countdown ring + status message
        right = QVBoxLayout()
        right.setSpacing(18)
        right.addStretch(1)

        self._shot_badge = QLabel("Foto 1 dari 2")
        self._shot_badge.setAlignment(Qt.AlignCenter)
        self._shot_badge.setStyleSheet(
            "color:#FFFFFF;font-size:24px;font-weight:700;"
            "background:rgba(124,108,242,0.35);border:1.5px solid rgba(167,139,250,0.7);"
            "border-radius:18px;padding:10px 24px;"
        )
        right.addWidget(self._shot_badge, alignment=Qt.AlignCenter)

        self.ring = CountdownRing(self.START_VALUE)
        right.addWidget(self.ring, 0, alignment=Qt.AlignCenter)

        self.ready_label = QLabel("Siap Berpose!")
        self.ready_label.setAlignment(Qt.AlignCenter)
        self.ready_label.setWordWrap(True)
        self.ready_label.setStyleSheet(heading(40, "#FFFFFF", 800))
        right.addWidget(self.ready_label)

        self._sub_hint = QLabel("Ubah pose tiap hitung mundur")
        self._sub_hint.setAlignment(Qt.AlignCenter)
        self._sub_hint.setStyleSheet(text_style(20, "#CFC8F5", 500))
        right.addWidget(self._sub_hint)

        right.addStretch(1)
        body.addLayout(right, 4)
        lay.addLayout(body, 1)

        # Full-screen studio shutter flash overlay (invisible until capture)
        self._flash_overlay = QWidget(self)
        self._flash_overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._flash_overlay.setStyleSheet("background:rgba(255,255,255,0);")
        self._flash_overlay.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._flash_overlay is not None:
            self._flash_overlay.setGeometry(self.rect())

    def _trigger_flash(self):
        """Brief full-screen white studio flash on shutter capture (~240ms fade)."""
        if self._flash_overlay is None:
            return
        self._flash_alpha = 0.92
        self._flash_overlay.setGeometry(self.rect())
        self._flash_overlay.setStyleSheet(
            f"background:rgba(255,255,255,{int(self._flash_alpha * 255)});"
        )
        self._flash_overlay.show()
        self._flash_overlay.raise_()
        self._flash_timer.start(30)

    def _tick_flash(self):
        self._flash_alpha = max(0.0, self._flash_alpha - 0.14)
        if self._flash_overlay is None or self._flash_alpha <= 0.02:
            self._flash_timer.stop()
            if self._flash_overlay is not None:
                self._flash_overlay.hide()
            return
        self._flash_overlay.setStyleSheet(
            f"background:rgba(255,255,255,{int(self._flash_alpha * 255)});"
        )

    def showEvent(self, event):
        """Every visit starts a fresh multi-pose sequence (only after payment)."""
        super().showEvent(event)
        self._countdown_timer.stop()
        self._pause_timer.stop()

        mw = self.main_window()
        if mw is not None and not getattr(mw, "payment_verified", False):
            self.logger.warning("Unpaid session reached countdown; redirecting to payment")
            QTimer.singleShot(0, lambda: self.go("payment"))
            return
        pkg = getattr(mw, "package", None) or {}
        self._retake_index = getattr(mw, "_retake_index", None) if mw is not None else None
        if self._retake_index is not None:
            self._total_shots = 1
        else:
            self._total_shots = max(1, int(pkg.get("photo_count", 2)))
            if mw is not None:
                mw.captured_photos = []

        self._current_shot = 1
        self._shots_taken = []
        self._last_frame_id = -1
        self._rebuild_thumb_strip()
        self._start_shot_countdown()
        self._preview_timer.start(self.PREVIEW_INTERVAL_MS)

    def _rebuild_thumb_strip(self):
        """Render small compact thumbnail slots at the top for each take."""
        while self._thumb_strip.count():
            item = self._thumb_strip.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._thumb_labels = []

        mw = self.main_window()
        existing = list(getattr(mw, "captured_photos", None) or []) if mw is not None else []
        slot_count = max(self._total_shots, len(existing)) if self._retake_index is not None else self._total_shots
        slot_count = max(1, slot_count)

        for idx in range(slot_count):
            lbl = QLabel(str(idx + 1))
            lbl.setFixedSize(104, 74)
            lbl.setAlignment(Qt.AlignCenter)
            self._thumb_strip.addWidget(lbl)
            self._thumb_labels.append(lbl)
        self._thumb_strip.addStretch(1)
        self._refresh_thumb_strip()

    def _refresh_thumb_strip(self):
        """Populate taken shots as small thumbnails and highlight the active slot."""
        mw = self.main_window()
        captured = list(getattr(mw, "captured_photos", None) or []) if mw is not None else []
        active_idx = (
            self._retake_index
            if self._retake_index is not None
            else (self._current_shot - 1)
        )
        for idx, lbl in enumerate(self._thumb_labels):
            has_img = idx < len(captured) and bool(captured[idx])
            if has_img:
                img = QImage(str(captured[idx]))
                if not img.isNull():
                    lbl.setPixmap(art.rounded_pixmap(img, 100, 70, 10))
                    lbl.setText("")
                    border = "#A78BFA" if idx == active_idx else "#22C55E"
                    lbl.setStyleSheet(
                        f"background:rgba(15,23,42,0.7);border:2px solid {border};"
                        "border-radius:12px;padding:1px;"
                    )
                    continue
            lbl.clear()
            lbl.setText(f"#{idx + 1}")
            if idx == active_idx:
                lbl.setStyleSheet(
                    "background:rgba(124,108,242,0.28);border:2px solid #A78BFA;"
                    "border-radius:12px;color:#FFFFFF;font-size:16px;font-weight:700;"
                )
            else:
                lbl.setStyleSheet(
                    "background:rgba(255,255,255,0.06);border:1.5px dashed rgba(255,255,255,0.25);"
                    "border-radius:12px;color:#94A3B8;font-size:15px;font-weight:600;"
                )

    def hideEvent(self, event):
        self._countdown_timer.stop()
        self._pause_timer.stop()
        self._preview_timer.stop()
        self._flash_timer.stop()
        if self._flash_overlay is not None:
            self._flash_overlay.hide()
        super().hideEvent(event)

    def _start_shot_countdown(self):
        self._countdown_value = self.START_VALUE
        self.ring.set_value(self._countdown_value)
        if self._retake_index is not None:
            self._shot_badge.setText(f"Ulangi Foto #{self._retake_index + 1}")
        else:
            self._shot_badge.setText(f"Foto {self._current_shot} dari {self._total_shots}")
        self.ready_label.setText("Siap Berpose!")
        self._refresh_thumb_strip()
        self._countdown_timer.start(1000)

    def _begin_next_shot(self):
        self._current_shot += 1
        self._start_shot_countdown()

    def _on_preview_tick(self):
        cam_mgr = get_camera_manager()
        if not cam_mgr.is_camera_connected():
            return
        fid = cam_mgr.frame_id()
        if fid == self._last_frame_id:
            return
        frame = cam_mgr.read_frame()
        if frame is None:
            return
        self._last_frame_id = fid
        lw, lh = self._preview_label.width(), self._preview_label.height()
        if lw < 2 or lh < 2:
            return
        h, w = frame.shape[:2]
        scale = min(lw / w, lh / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        frame = cv2.resize(
            frame, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
        )
        if bool(Config.instance().camera_settings.get("mirror_preview", True)):
            frame = cv2.flip(frame, 1)
        rgb = np.ascontiguousarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        image = QImage(rgb.data, nw, nh, rgb.strides[0], QImage.Format_RGB888).copy()
        self._preview_label.setPixmap(art.rounded_pixmap(image, nw, nh, 24))

    def _countdown_tick(self):
        """Decrement countdown every second."""
        self._countdown_value -= 1
        if self._countdown_value <= 0:
            self._countdown_value = 0
            self._on_countdown_complete()
            return
        self.ring.set_value(self._countdown_value)
        self.logger.info(
            "Countdown (shot %d/%d): %d",
            self._current_shot,
            self._total_shots,
            self._countdown_value,
        )

    def _capture_single_shot(self) -> None:
        """Capture ONE real photo for the current pose into ``main_window.captured_photos``."""
        mw = self.main_window()
        if mw is None:
            return
        cam_mgr = get_camera_manager()
        if not cam_mgr.is_camera_connected():
            self.logger.warning(
                "Shot %d/%d finished with no connected camera",
                self._current_shot,
                self._total_shots,
            )
            return

        session_id = getattr(mw, "session_id", None) or "session"
        save_dir = Config.instance().data_dir / "photos" / str(session_id)
        save_dir.mkdir(parents=True, exist_ok=True)

        existing = list(getattr(mw, "captured_photos", None) or [])
        if self._retake_index is not None:
            idx = self._retake_index
            path = cam_mgr.capture(save_dir=save_dir, prefix=f"retake_{idx + 1}")
            if path:
                if 0 <= idx < len(existing):
                    existing[idx] = path
                else:
                    existing.append(path)
                mw.captured_photos = existing
                self._shots_taken.append(path)
                self.logger.info("Retake photo %d captured: %s", idx + 1, path)
            mw._retake_index = None
            return

        path = cam_mgr.capture(save_dir=save_dir, prefix=f"shot_{self._current_shot}")
        if path:
            existing.append(path)
            mw.captured_photos = existing
            self._shots_taken.append(path)
            self.logger.info(
                "Captured shot %d/%d: %s", self._current_shot, self._total_shots, path
            )

    def _on_countdown_complete(self):
        self._countdown_timer.stop()
        self.ring.set_value(0)
        self.logger.info(
            "Countdown complete - capturing shot %d/%d",
            self._current_shot,
            self._total_shots,
        )
        self._trigger_flash()
        self._capture_single_shot()
        self._refresh_thumb_strip()

        if self._current_shot < self._total_shots:
            self.ready_label.setText(f"Foto {self._current_shot} tersimpan! Ganti pose...")
            if self.INTER_SHOT_DELAY_MS > 0:
                self._pause_timer.start(self.INTER_SHOT_DELAY_MS)
            else:
                self._begin_next_shot()
        else:
            self.ready_label.setText("Selesai!")
            self._transition_to_capture()

    def _transition_to_capture(self):
        self.go("capture")


class CountDownStageScreen(CountdownScreen):
    """Kept for backwards compatibility with the screens registry."""
