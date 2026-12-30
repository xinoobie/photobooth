"""QR Gallery screen: scan to download the photos.

Flow: payment -> printing -> qr_download -> thank_you

On show, the screen:
1. Persists the finished card to the storage engine.
2. Creates a digital gallery + QR code via the qr engine (real URL).
3. Lets the customer download the QR card or share the link.

Everything is driven from the domain engines (``storage_engine`` /
``qr_engine``), not from hard-coded file paths.
"""

from __future__ import annotations

import os
import tempfile

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout

from app_core.config import Config
from image_processing_engine import create_boomerang_gif

from .. import art
from qr_engine import QRManager
from storage_engine import StorageManager
from ..theme import ACCENT, INK, MUTED, heading, text_style
from ..widgets import Button, GlassCard, PixmapView, QRWidget
from .base_screen import BaseScreen

config = Config.instance()


class QRCodeDownloadScreen(BaseScreen):
    """QR code + download / share, next to the finished card."""

    EXPIRES_DAYS = 7

    def __init__(self, parent=None):
        super().__init__(parent)
        self._gallery_url = None
        self._qr_png_path = None

    def setup_ui(self):
        lay = self.build_page()
        body = QHBoxLayout()
        body.setSpacing(48)

        qr_card = GlassCard(radius=28, shadow=False)
        qv = QVBoxLayout(qr_card)
        qv.setContentsMargins(24, 24, 24, 24)
        self._qr = QRWidget("https://xinoobie.example/gallery", 380)
        qv.addWidget(self._qr)
        body.addWidget(qr_card, 0, Qt.AlignVCenter)

        mid = QVBoxLayout()
        mid.setSpacing(14)
        mid.addStretch(1)
        t = QLabel("Scan QR Code")
        t.setStyleSheet(heading(46, INK, 800))
        mid.addWidget(t)
        for text in ("untuk mengunduh foto", "atau klik tombol di bawah"):
            lbl = QLabel(text)
            lbl.setStyleSheet(text_style(24, MUTED))
            mid.addWidget(lbl)
        mid.addSpacing(10)
        dl = Button("Download Gallery", "primary", icon="download", min_width=420)
        dl.clicked.connect(self._on_download)
        sh = Button("Share Link", "ghost", icon="share", min_width=420)
        sh.clicked.connect(self._on_share)
        mid.addWidget(dl, alignment=Qt.AlignLeft)
        mid.addWidget(sh, alignment=Qt.AlignLeft)
        self._note = QLabel("Link berlaku selama 7 hari")
        self._note.setStyleSheet(text_style(20, MUTED))
        mid.addWidget(self._note)
        mid.addStretch(1)
        body.addLayout(mid, 1)

        self._strip = PixmapView()
        self._strip.setMinimumWidth(240)
        body.addWidget(self._strip, 1)
        lay.addLayout(body, 1)
        self.add_footer(lay, self.nav("thank_you"), "Selesai",
                        on_back=self._on_back, next_icon="check")

    def showEvent(self, event):
        super().showEvent(event)
        mw = self.main_window()
        session_id = getattr(mw, "session_id", None) or "S-UNKNOWN"

        try:
            # 1) Persist the finished card + animated Boomerang GIF + raw HD shots.
            photo_path = self._save_final_card(mw, session_id)
            raw_shots = [
                str(p)
                for p in (getattr(mw, "captured_photos", None) or [])
                if p and os.path.isfile(str(p))
            ]
            gif_path = self._build_boomerang_gif(session_id, raw_shots)

            gallery_paths: list[str] = [photo_path]
            if gif_path:
                gallery_paths.append(gif_path)
            for shot in raw_shots:
                if shot not in gallery_paths:
                    gallery_paths.append(shot)

            # 2) Digital gallery + QR code (real signed mobile web gallery URL).
            qr = QRManager()
            gallery = qr.create_gallery(
                session_id=session_id,
                creator_id="booth_operator",
                title=f"Session {session_id}",
                photo_paths=gallery_paths,
                days_to_expire=self.EXPIRES_DAYS,
                is_public=False,
            )
            from qr_engine import security as qr_security

            token = qr_security.issue_token(gallery.gallery_id)
            qr_base = config.qr_delivery_base_url
            gallery_url = f"{qr_base}/g/{gallery.gallery_id}?token={token}"

            # 3) Queue the finished card + GIF for cloud delivery (offline-safe).
            try:
                from storage_engine.upload_queue import UploadQueue

                queue = UploadQueue()
                queue.enqueue(session_id, gallery.gallery_id, photo_path)
                if gif_path:
                    queue.enqueue(session_id, gallery.gallery_id, gif_path)
                queue.process_pending()
            except Exception as exc:  # delivery must never break the session
                self.logger.warning("Cloud delivery enqueue failed: %s", exc)

            qrcode_path = os.path.join(config.data_dir, "qrcode", f"gallery_{session_id}.png")
            qr_path = qr.generate_qr_code(gallery_url, file_path=qrcode_path)

            self._gallery_url = gallery_url
            self._qr_png_path = qr_path
            self._qr.set_data(self._gallery_url)
            self._strip.set_pixmap(self.result_pixmap(420))
            code_part = f"Kode: {gallery.share_code}  ·  " if gallery.share_code else ""
            bonus_part = "Termasuk Photo Strip + Boomerang GIF + Foto HD\n" if gif_path else ""
            if qr_base.startswith("https://"):
                net_hint = "Bisa discan dari HP mana saja (4G/5G / Wi-Fi)"
            else:
                net_hint = f"Pastikan HP di Wi-Fi yang sama ({qr_base})"
            self._note.setText(
                f"{bonus_part}{code_part}Berlaku {self.EXPIRES_DAYS} hari\n{net_hint}"
            )
        except Exception as exc:
            # Never crash/exit the kiosk after printing finishes.
            self.logger.exception("QR gallery setup failed for session %s: %s", session_id, exc)
            fallback_url = f"{config.delivery_base_url}/api/gallery/session/{session_id}"
            self._gallery_url = fallback_url
            self._qr.set_data(fallback_url)
            try:
                self._strip.set_pixmap(self.result_pixmap(420))
            except Exception:
                pass
            self._note.setText(
                f"Foto sudah tersimpan lokal ({session_id}). Silakan hubungi operator jika QR gagal dimuat."
            )

    def _build_boomerang_gif(self, session_id: str, raw_shots: list[str]) -> str | None:
        """Create an animated Boomerang GIF from 2+ captured shots (never raises)."""
        if len(raw_shots) < 2:
            return None
        try:
            gif_dest = config.data_dir / "photos" / str(session_id) / f"boomerang_{session_id}.gif"
            out = create_boomerang_gif(raw_shots, gif_dest)
            return str(out)
        except Exception as exc:
            self.logger.warning("Boomerang GIF creation skipped for %s: %s", session_id, exc)
            return None

    def _save_final_card(self, mw, session_id: str) -> str:
        """Render the finished card and place it in storage, returning its path."""
        from PySide6.QtGui import QPixmap

        imgs = list(getattr(mw, "selected_photos", None) or self.photos(2)[:2])
        frame = (getattr(mw, "final_edits", None) or {}).get("frame") or getattr(
            mw, "selected_frame", None
        ) or art.FRAME_STYLES[0]["name"]
        flt = (getattr(mw, "final_edits", None) or {}).get(
            "filter"
        ) or getattr(mw, "selected_filter", None) or "Normal"
        edits = (getattr(mw, "final_edits", None) or {}).get("edits", {})
        overlays = (getattr(mw, "final_edits", None) or {}).get("overlays")
        intensity = getattr(mw, "filter_intensity", 1.0)

        card = art.render_result(imgs, frame, flt, edits, 560, overlays=overlays,
                                 intensity=intensity)

        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp.close()
        card.save(tmp.name, "PNG")

        layout = "2x6"
        layout_val = getattr(mw, "selected_layout", None)
        if isinstance(layout_val, dict):
            layout = layout_val.get("name", "2x6")
        storage = StorageManager()
        return storage.save_final_photo(tmp.name, session_id, "gallery", layout)

    def _on_back(self):
        """Go back to the printing screen."""
        self.go("printing")

    def _on_share(self):
        QApplication.clipboard().setText(self._gallery_url or "")
        self._note.setText("Link disalin ke clipboard")

    def _on_download(self):
        """Save the QR card to disk."""
        if not self._qr_png_path or not os.path.exists(self._qr_png_path):
            QMessageBox.warning(self, "Tidak ada", "QR card belum siap.")
            return
        from PySide6.QtWidgets import QFileDialog

        save_path, _ = QFileDialog.getSaveFileName(
            self, "Simpan QR Code", str(config.data_dir / "qrcode"), "PNG Files (*.png)"
        )
        if not save_path:
            return
        try:
            import shutil
            shutil.copy2(self._qr_png_path, save_path)
            self.logger.info("QR card saved to %s", save_path)
            QMessageBox.information(self, "Selesai", "QR code berhasil disimpan!")
        except Exception as exc:
            self.logger.error("Failed to save QR card: %s", exc)
            QMessageBox.critical(self, "Error", f"Gagal menyimpan QR code: {exc}")



