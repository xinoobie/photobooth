"""Retake screen: redo any photo you are not happy with."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from app_core.config import Config
from camera_engine import get_camera_manager

from ..widgets import Button, PhotoTile, title_block
from .base_screen import BaseScreen

config = Config.instance()


def _clear_layout(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget() is not None:
            item.widget().deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


class RetakeScreen(BaseScreen):
    """Pick which photo to retake (limited by the package's retake count)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._retakes_left = 3

    def setup_ui(self):
        self._lay = self.build_page()
        self._title_holder = QVBoxLayout()
        self._lay.addLayout(self._title_holder)
        self._row = QHBoxLayout()
        self._row.setSpacing(28)
        self._row.setAlignment(Qt.AlignCenter)
        self._lay.addLayout(self._row, 1)
        self.add_footer(self._lay, self._on_next, "Lanjut", on_back=self.nav("capture"))

    def showEvent(self, event):
        super().showEvent(event)
        _clear_layout(self._title_holder)
        _clear_layout(self._row)
        mw = self.main_window()
        pkg = getattr(mw, "package", None) or {}
        limit = int(pkg.get("retake_limit", 3))
        if mw is not None:
            session_id = getattr(mw, "session_id", None)
            if getattr(mw, "_retake_session_id", None) != session_id:
                mw._retake_session_id = session_id
                mw._retakes_used = 0
            used = int(getattr(mw, "_retakes_used", 0))
            self._retakes_left = max(0, limit - used)
        else:
            self._retakes_left = limit
        real_photos = list(getattr(mw, "captured_photos", None) or [])
        imgs = self.photos(int(pkg.get("photo_count", 2)))
        subtitle = (
            f"Sisa retake: {self._retakes_left}x"
            if real_photos
            else f"Mode Demo (Kamera belum terhubung)  •  Sisa retake: {self._retakes_left}x"
        )
        self._title_holder.addWidget(title_block("Ulangi Foto?", subtitle))

        # Fixed 3:4 portrait card dimensions prevent Qt from squeezing width while stretching height.
        card_w, card_h = (220, 290) if len(imgs) >= 4 else (270, 350)
        self._row.addStretch(1)
        for idx, im in enumerate(imgs):
            card = QWidget()
            card.setFixedWidth(card_w)
            col = QVBoxLayout(card)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(14)
            col.setAlignment(Qt.AlignHCenter)

            tile = PhotoTile(im, radius=24)
            tile.setCursor(Qt.ArrowCursor)
            tile.setFixedSize(card_w, card_h)
            col.addWidget(tile, alignment=Qt.AlignHCenter)

            btn = Button("Ulangi", "ghost", icon="refresh", height=54, font_size=18)
            btn.setFixedWidth(card_w)
            btn.setEnabled(self._retakes_left > 0)
            btn.clicked.connect(self.cb(self._on_retake, idx))
            col.addWidget(btn, alignment=Qt.AlignHCenter)

            self._row.addWidget(card, alignment=Qt.AlignVCenter)
        self._row.addStretch(1)

    def _on_retake(self, idx: int):
        if self._retakes_left <= 0:
            return
        self._retakes_left -= 1
        mw = self.main_window()
        if mw is not None:
            mw._retakes_used = int(getattr(mw, "_retakes_used", 0)) + 1
            mw._retake_index = idx
        self.logger.info("Retake photo %d (%d left)", idx + 1, self._retakes_left)
        if get_camera_manager().is_camera_connected():
            self.go("countdown")
        else:
            self.go("capture")

    def _on_next(self):
        self.go("photo_selection")
