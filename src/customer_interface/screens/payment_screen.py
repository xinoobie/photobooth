"""Payment screen: choose a method, scan / pay (with Midtrans Dynamic QRIS auto-polling)."""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QVBoxLayout

from app_core.config import Config
from app_core.security import verify_operator_pin
from payment_engine import (
    MidtransAPIError,
    MidtransQrisProvider,
    PaymentManager,
    QrisOrder,
    VoucherManager,
)

from ..theme import ACCENT, INK, MUTED, heading, text_style
from ..widgets import Button, GlassCard, OptionCard, OptionGroup, QRWidget, icon_pixmap
from .base_screen import BaseScreen
from .package_screen import rupiah

config = Config.instance()

METHODS = [("cash", "Cash (Tunai)"), ("qr", "QRIS"), ("wallet", "E-Wallet"), ("card", "Payment Gateway")]


class PaymentScreen(BaseScreen):
    """Payment method list on the left, QR / instructions on the right.

    When ``MIDTRANS_SERVER_KEY`` is configured, selecting QRIS automatically
    charges a dynamic Midtrans QRIS order (scannable by DANA, GoPay, OVO,
    ShopeePay, and M-Banking), displays the EMVCo QR code, and polls Midtrans
    every 3 seconds in a background thread so the session advances automatically
    without freezing the Qt UI or requiring a public webhook server.
    """

    _qr_order_ready = Signal(object)
    _qr_order_error = Signal(str)
    _poll_result_ready = Signal(dict)

    def __init__(
        self,
        parent=None,
        *,
        midtrans_provider: Optional[MidtransQrisProvider] = None,
        voucher_manager: Optional[VoucherManager] = None,
        poll_interval_ms: int = 3000,
    ):
        super().__init__(parent)
        self._selected_method = None
        self._package = None
        self._amount = 0.0
        self._midtrans_provider = midtrans_provider
        self._vouchers = voucher_manager or VoucherManager()
        self._applied_voucher_code: Optional[str] = None
        self._discount_amount: float = 0.0
        self._poll_interval_ms = max(100, int(poll_interval_ms))
        self._active_order: Optional[QrisOrder] = None
        self._charge_in_flight = False
        self._poll_in_flight = False
        self._settled = False

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self._poll_interval_ms)
        self._poll_timer.timeout.connect(self._poll_qris_status)

        self._qr_order_ready.connect(self._on_qris_order_ready)
        self._qr_order_error.connect(self._on_qris_order_error)
        self._poll_result_ready.connect(self._on_qris_poll_result)

    def _get_midtrans(self) -> MidtransQrisProvider:
        return self._midtrans_provider or MidtransQrisProvider()

    def setup_ui(self):
        lay = self.build_page("Pilih Metode Pembayaran")
        body = QHBoxLayout()
        body.setSpacing(40)

        left = QVBoxLayout()
        left.setSpacing(16)
        left.addStretch(1)
        cards = []
        for icon_name, label in METHODS:
            c = OptionCard(radius=22)
            c.setMinimumHeight(96)
            r = QHBoxLayout(c)
            r.setContentsMargins(28, 0, 28, 0)
            r.setSpacing(20)
            ic = QLabel()
            ic.setPixmap(icon_pixmap(icon_name, ACCENT, 38, 2))
            t = QLabel(label)
            t.setStyleSheet(heading(28, INK, 700))
            r.addWidget(ic)
            r.addWidget(t, 1)
            left.addWidget(c)
            cards.append(c)
        left.addStretch(1)
        self._operator_btn = Button(
            "Mode Operator (PIN)", "ghost", height=50, font_size=16, min_width=240
        )
        self._operator_btn.clicked.connect(self._on_operator_unlock_click)
        left.addWidget(self._operator_btn, alignment=Qt.AlignLeft)
        body.addLayout(left, 5)

        self._panel = GlassCard(radius=28, shadow=False)
        pv = QVBoxLayout(self._panel)
        pv.setContentsMargins(32, 24, 32, 24)
        pv.setSpacing(10)
        self._qr = QRWidget("xinoobie://pay", 280)
        pv.addWidget(self._qr, 1, Qt.AlignHCenter)
        self._panel_title = QLabel()
        self._panel_title.setAlignment(Qt.AlignCenter)
        self._panel_title.setWordWrap(True)
        self._panel_title.setStyleSheet(text_style(20, MUTED, 600))
        pv.addWidget(self._panel_title)
        self._total = QLabel()
        self._total.setAlignment(Qt.AlignCenter)
        self._total.setStyleSheet(heading(40, ACCENT, 800))
        pv.addWidget(self._total)
        self._amount_input = QLineEdit()
        self._amount_input.setAlignment(Qt.AlignCenter)
        self._amount_input.setPlaceholderText("Jumlah tunai")
        self._amount_input.setMaximumWidth(360)
        pv.addWidget(self._amount_input, alignment=Qt.AlignCenter)

        # Voucher / Promo code input
        vrow = QHBoxLayout()
        vrow.setSpacing(8)
        self._voucher_input = QLineEdit()
        self._voucher_input.setPlaceholderText("Kode Voucher / Promo")
        self._voucher_input.setStyleSheet("font-size:16px;padding:8px 12px;")
        self._voucher_input.returnPressed.connect(self._on_apply_voucher)
        self._voucher_btn = Button("Pakai", "ghost", height=42, font_size=15, min_width=100)
        self._voucher_btn.clicked.connect(self._on_apply_voucher)
        vrow.addWidget(self._voucher_input, 1)
        vrow.addWidget(self._voucher_btn)
        pv.addLayout(vrow)

        self._voucher_status = QLabel("")
        self._voucher_status.setAlignment(Qt.AlignCenter)
        self._voucher_status.setWordWrap(True)
        self._voucher_status.setStyleSheet(text_style(15, MUTED, 600))
        pv.addWidget(self._voucher_status)

        body.addWidget(self._panel, 4)
        lay.addLayout(body, 1)

        self._group = OptionGroup(cards, self._on_method_changed)
        self.add_footer(lay, self._on_pay, "Bayar & Lanjut", on_back=self.nav("layout"))
        self._group.select(1)

    def showEvent(self, event):
        super().showEvent(event)
        self._settled = False
        self._active_order = None
        self._applied_voucher_code = None
        self._discount_amount = 0.0
        if hasattr(self, "_voucher_input"):
            self._voucher_input.clear()
        if hasattr(self, "_voucher_status"):
            self._voucher_status.setText("")
        self._package = self._get_selected_package()
        self._on_method_changed(max(self._group.index, 0))

    def _effective_price(self) -> float:
        base_price = float((self._package or {}).get("price", 0))
        return max(0.0, round(base_price - self._discount_amount, 2))

    def apply_voucher_code(self, code: str) -> bool:
        """Validate and apply a promo/voucher code to the current package price."""
        normalized = (code or "").strip().upper()
        if not normalized:
            self._voucher_status.setText("Masukkan kode voucher terlebih dahulu.")
            return False
        voucher = self._vouchers.resolve_voucher(normalized)
        if voucher is None:
            self._voucher_status.setStyleSheet(text_style(15, "#DC2626", 600))
            self._voucher_status.setText(f"Voucher '{normalized}' tidak valid atau sudah habis.")
            return False
        base_price = float((self._package or {}).get("price", 0))
        discount = self._vouchers.apply_voucher(voucher, base_price)
        self._applied_voucher_code = voucher.code
        self._discount_amount = min(base_price, float(discount))
        net = self._effective_price()
        self._voucher_status.setStyleSheet(text_style(15, "#16A34A", 700))
        self._voucher_status.setText(
            f"Voucher {voucher.code} aktif! Hemat {rupiah(self._discount_amount)}"
        )
        # Invalidate any previously created QRIS order because the amount changed.
        self._active_order = None
        if net <= 0.0:
            self._settled = True
            self._stop_polling()
            self._total.setText("GRATIS (Rp 0)")
            self._finalize_local_payment(0.0, method_id="voucher")
            return True
        self._on_method_changed(max(self._group.index, 0))
        return True

    def _on_apply_voucher(self):
        self.apply_voucher_code(self._voucher_input.text())

    def unlock_by_operator(self, pin: str, *, reason: str = "operator_override") -> bool:
        """PIN-verified staff unlock for VIP, Free Event, or manual Cash/Static-QRIS."""
        if not verify_operator_pin(pin):
            self.logger.warning("Operator unlock rejected: invalid PIN")
            return False
        self._settled = True
        self._stop_polling()
        net = self._effective_price()
        self.logger.info("Operator PIN verified — unlocking session (%s)", reason)
        self._finalize_local_payment(net, method_id=reason)
        return True

    def _on_operator_unlock_click(self):
        pin, ok = QInputDialog.getText(
            self,
            "Mode Operator (VIP / Free Event / Tunai)",
            "Masukkan PIN Operator untuk membuka sesi tanpa menunggu QRIS:",
            QLineEdit.Password,
        )
        if not ok:
            return
        if not self.unlock_by_operator(pin):
            QMessageBox.warning(self, "PIN Salah", "PIN Operator tidak sesuai.")

    def hideEvent(self, event):
        self._stop_polling()
        super().hideEvent(event)

    def _stop_polling(self):
        if self._poll_timer.isActive():
            self._poll_timer.stop()
        self._poll_in_flight = False

    def _get_selected_package(self):
        """Get the currently selected package from main window."""
        return getattr(self.main_window(), "package", None)

    def _on_method_changed(self, index: int = -1):
        """Update the right panel for the chosen method."""
        index = self._group.index if index < 0 else index
        key, label = METHODS[index]
        self._selected_method = label
        price = self._effective_price()
        self._total.setText(rupiah(price))
        is_cash, is_qris = key == "cash", key == "qr"
        self._qr.setVisible(is_qris)
        self._amount_input.setVisible(is_cash)
        if not is_qris:
            self._stop_polling()
        if is_cash:
            self._amount_input.setText(str(int(price)) if price else "")
            self._panel_title.setText("Serahkan uang tunai kepada operator,\nlalu tekan Continue")
        elif is_qris:
            sid = getattr(self.main_window(), "session_id", "S-UNKNOWN")
            midtrans = self._get_midtrans()
            if midtrans.is_configured and price > 0:
                if self._active_order is not None and self._active_order.session_id == sid:
                    self._qr.set_data(self._active_order.qr_code)
                    self._panel_title.setText(
                        "Scan QRIS dengan DANA, GoPay, OVO, ShopeePay, atau M-Banking\n"
                        "Menunggu pembayaran otomatis..."
                    )
                    if not self._poll_timer.isActive():
                        self._poll_timer.start()
                else:
                    self._start_midtrans_qris(sid, price)
            else:
                self._qr.set_data(f"xinoobie://pay/{sid}/{int(price)}")
                self._panel_title.setText("Scan untuk melakukan pembayaran")
        else:
            self._panel_title.setText(f"Pembayaran via {label}\nakan diproses setelah Continue")
        self.logger.info("Payment method selected: %s", label)

    def _start_midtrans_qris(self, session_id: str, amount: float):
        """Charge a Midtrans dynamic QRIS order in a background thread."""
        if self._charge_in_flight:
            return
        self._stop_polling()
        self._active_order = None
        self._charge_in_flight = True
        self._panel_title.setText("Membuat kode QRIS Midtrans...")

        midtrans = self._get_midtrans()

        def _worker():
            try:
                order = midtrans.create_order(session_id, amount, "IDR")
                self._qr_order_ready.emit(order)
            except (MidtransAPIError, Exception) as exc:
                self._qr_order_error.emit(str(exc))

        threading.Thread(target=_worker, name="midtrans-qris-charge", daemon=True).start()

    def _on_qris_order_ready(self, order: QrisOrder):
        self._charge_in_flight = False
        self._active_order = order
        self._qr.set_data(order.qr_code)
        self._panel_title.setText(
            "Scan QRIS dengan DANA, GoPay, OVO, ShopeePay, atau M-Banking\n"
            "Menunggu pembayaran otomatis..."
        )
        self.logger.info("Dynamic Midtrans QRIS displayed: order_id=%s", order.order_id)
        if not self._settled:
            self._poll_timer.start()

    def _on_qris_order_error(self, message: str):
        self._charge_in_flight = False
        self._active_order = None
        self.logger.error("Failed to create Midtrans QRIS order: %s", message)
        self._panel_title.setText(
            f"Gagal membuat QRIS Midtrans:\n{message}\nTekan Continue untuk coba lagi"
        )

    def _poll_qris_status(self):
        """Poll Midtrans transaction status in a background thread (non-blocking)."""
        if self._settled or self._poll_in_flight or self._active_order is None:
            return
        self._poll_in_flight = True
        order_id = self._active_order.order_id
        midtrans = self._get_midtrans()

        def _worker():
            try:
                result = midtrans.check_status(order_id)
                self._poll_result_ready.emit(result)
            except Exception as exc:
                self.logger.warning("Midtrans status poll error for %s: %s", order_id, exc)
                self._poll_result_ready.emit({"order_id": order_id, "status": "poll_error"})

        threading.Thread(target=_worker, name="midtrans-qris-poll", daemon=True).start()

    def _on_qris_poll_result(self, result: dict):
        self._poll_in_flight = False
        if self._settled or self._active_order is None:
            return
        if result.get("order_id") != self._active_order.order_id:
            return

        status = str(result.get("status") or "pending").lower()
        if status == "paid":
            expected = float(self._active_order.amount)
            paid_amt = float(result.get("amount") or expected)
            if abs(paid_amt - expected) > 0.01:
                self.logger.error(
                    "Midtrans amount mismatch on poll: expected=%s got=%s", expected, paid_amt
                )
                return
            self._settled = True
            self._stop_polling()
            self._panel_title.setText("Pembayaran QRIS diterima! Memproses sesi...")
            self._finalize_local_payment(paid_amt, method_id="qris")
        elif status in ("expired", "cancelled", "failed"):
            self._stop_polling()
            self._active_order = None
            self._panel_title.setText(
                f"QRIS {status}. Tekan Continue untuk membuat QRIS baru."
            )

    def _finalize_local_payment(self, amount: float, *, method_id: str):
        self._amount = amount
        pm = PaymentManager()
        mw = self.main_window()
        session_id = getattr(mw, "session_id", "S-UNKNOWN")
        txn = pm.create_transaction(
            session_id=session_id,
            package_name=(self._package or {}).get("name", "Default"),
            amount=self._amount,
            payment_method=method_id,
            voucher_code=self._applied_voucher_code,
            discount_amount=self._discount_amount,
        )
        pm.verify_payment(txn.id, self._amount)
        if mw is not None:
            mw.payment_verified = True
            mw.payment_transaction_id = txn.id
        self.logger.info("Payment recorded: %s (status=%s)", txn.id, txn.status)
        # Paid session proceeds to frame/filter & camera capture.
        self.go("frame")

    def _on_pay(self):
        """Handle payment confirmation / manual retry for live QRIS."""
        price = self._effective_price()
        key, _label = METHODS[max(self._group.index, 0)]

        # When live Midtrans QRIS is active, do NOT bypass payment verification
        # with the Continue button — either regenerate an expired QRIS or trigger
        # an immediate status check.
        if key == "qr" and self._get_midtrans().is_configured and price > 0:
            sid = getattr(self.main_window(), "session_id", "S-UNKNOWN")
            if self._active_order is None:
                self._start_midtrans_qris(sid, price)
            else:
                self._poll_qris_status()
            return

        text = self._amount_input.text().replace(",", "").replace(".", "").strip()
        amount = float(text) if (self._amount_input.isVisible() and text.isdigit()) else price
        self.logger.info("Payment confirmed: %s %s", self._selected_method, amount)
        method_id = (self._selected_method or "qris").lower().replace(" ", "_")
        self._finalize_local_payment(amount, method_id=method_id)
