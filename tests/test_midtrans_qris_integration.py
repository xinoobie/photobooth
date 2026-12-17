"""Tests for Midtrans Core API v2 Dynamic QRIS integration and auto-polling."""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QWidget
from starlette.testclient import TestClient

from api import payment as payment_api
from api.main import app
from customer_interface.screens.payment_screen import PaymentScreen
from payment_engine.providers import (
    MidtransAPIError,
    MidtransQrisProvider,
    list_providers,
)

SAMPLE_EMVCO_QR = (
    "00020101021226610014COM.GO-JEK.WWW01189360091430000000000210G0000000010303UMI"
    "5204581253033605405350005802ID5917XINOOBIE BOOTH6007JAKARTA6304ABCD"
)


def _fake_http_router(responses: dict[tuple[str, str], tuple[int, dict]]):
    calls: list[dict] = []

    def _client(method, url, headers, payload, timeout):
        body_obj = json.loads(payload.decode("utf-8")) if payload else None
        calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "body": body_obj,
                "timeout": timeout,
            }
        )
        for (m, suffix), (code, data) in responses.items():
            if method == m and url.endswith(suffix):
                return code, json.dumps(data).encode("utf-8")
        return 404, json.dumps({"status_code": "404", "status_message": "Not found"}).encode("utf-8")

    return _client, calls


class TestMidtransQrisProvider:
    def test_sandbox_vs_production_base_url_and_basic_auth(self, monkeypatch):
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-server-demo123")
        monkeypatch.setenv("MIDTRANS_IS_PRODUCTION", "false")
        monkeypatch.delenv("MIDTRANS_BASE_URL", raising=False)

        http_fn, calls = _fake_http_router(
            {
                ("POST", "/v2/charge"): (
                    201,
                    {
                        "status_code": "201",
                        "transaction_id": "tx-mid-001",
                        "order_id": "XN-S100-1",
                        "gross_amount": "35000.00",
                        "currency": "IDR",
                        "payment_type": "qris",
                        "transaction_status": "pending",
                        "qr_string": SAMPLE_EMVCO_QR,
                        "expiry_time": "2026-12-18 12:00:00",
                    },
                )
            }
        )
        provider = MidtransQrisProvider(http_client=http_fn)
        assert provider.is_configured is True
        assert provider.is_production is False
        assert provider.base_url == "https://api.sandbox.midtrans.com"
        assert any(isinstance(p, MidtransQrisProvider) for p in list_providers())

        order = provider.create_order("S100", 35000, "IDR", order_id="XN-S100-1")
        assert order.order_id == "XN-S100-1"
        assert order.qr_code == SAMPLE_EMVCO_QR
        assert order.amount == 35000.0
        assert order.status == "pending"
        assert order.reference == "tx-mid-001"

        assert len(calls) == 1
        req = calls[0]
        expected_auth = "Basic " + base64.b64encode(b"SB-Mid-server-demo123:").decode("ascii")
        assert req["headers"]["Authorization"] == expected_auth
        assert req["body"]["payment_type"] == "qris"
        assert req["body"]["transaction_details"] == {
            "order_id": "XN-S100-1",
            "gross_amount": 35000,
        }
        assert req["body"]["qris"] == {"acquirer": "gopay"}

        # Switch to production endpoint cleanly
        monkeypatch.setenv("MIDTRANS_IS_PRODUCTION", "true")
        assert provider.is_production is True
        assert provider.base_url == "https://api.midtrans.com"

    def test_status_polling_cancel_refund_and_error_handling(self, monkeypatch):
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-server-demo123")
        monkeypatch.setenv("MIDTRANS_IS_PRODUCTION", "false")

        http_fn, _calls = _fake_http_router(
            {
                ("GET", "/v2/ORD-PAID/status"): (
                    200,
                    {
                        "status_code": "200",
                        "order_id": "ORD-PAID",
                        "transaction_id": "tx-paid-1",
                        "transaction_status": "settlement",
                        "gross_amount": "45000.00",
                        "currency": "IDR",
                        "payment_type": "qris",
                    },
                ),
                ("GET", "/v2/ORD-EXP/status"): (
                    200,
                    {
                        "status_code": "200",
                        "order_id": "ORD-EXP",
                        "transaction_status": "expire",
                        "gross_amount": "45000.00",
                    },
                ),
                ("POST", "/v2/ORD-EXP/cancel"): (
                    200,
                    {"status_code": "200", "transaction_status": "cancel"},
                ),
                ("POST", "/v2/ORD-PAID/refund"): (
                    200,
                    {"status_code": "200", "transaction_status": "refund"},
                ),
                ("GET", "/v2/ORD-ERR/status"): (
                    401,
                    {"status_code": "401", "status_message": "Access denied"},
                ),
            }
        )
        provider = MidtransQrisProvider(http_client=http_fn)

        paid = provider.check_status("ORD-PAID")
        assert paid["status"] == "paid"
        assert paid["provider_status"] == "settlement"
        assert paid["amount"] == 45000.0

        expired = provider.check_status("ORD-EXP")
        assert expired["status"] == "expired"

        assert provider.cancel_order("ORD-EXP")["transaction_status"] == "cancel"
        assert provider.refund_order("ORD-PAID", amount=45000)["transaction_status"] == "refund"

        with pytest.raises(MidtransAPIError, match="Access denied"):
            provider.check_status("ORD-ERR")

    def test_midtrans_webhook_sha512_verification(self, monkeypatch):
        server_key = "Mid-server-live-secret-key"
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", server_key)
        provider = MidtransQrisProvider()

        sig = hashlib.sha512(f"XN-120025000.00{server_key}".encode("utf-8")).hexdigest()
        body = json.dumps(
            {
                "order_id": "XN-1",
                "status_code": "200",
                "gross_amount": "25000.00",
                "transaction_status": "settlement",
                "signature_key": sig,
            }
        ).encode("utf-8")
        ev = provider.parse_webhook(body, None)
        assert ev.order_ref == "XN-1"
        assert ev.event_type == "payment.success"

        with pytest.raises(ValueError, match="Invalid Midtrans webhook signature"):
            provider.parse_webhook(body, "forged-signature")


class TestMidtransPollingApi:
    def test_api_start_and_poll_settles_and_grants_entitlement(
        self, test_db: Path, monkeypatch
    ):
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-server-api-test")
        monkeypatch.setenv("MIDTRANS_IS_PRODUCTION", "false")

        state = {"status": "pending", "gross_amount": "25000.00"}

        def _http(method, url, headers, payload, timeout):
            if method == "POST" and url.endswith("/v2/charge"):
                req = json.loads(payload.decode("utf-8"))
                oid = req["transaction_details"]["order_id"]
                return 201, json.dumps(
                    {
                        "status_code": "201",
                        "order_id": oid,
                        "transaction_id": f"tx-{oid}",
                        "transaction_status": "pending",
                        "gross_amount": f"{req['transaction_details']['gross_amount']}.00",
                        "currency": "IDR",
                        "qr_string": SAMPLE_EMVCO_QR,
                        "expiry_time": "2026-12-18 12:00:00",
                    }
                ).encode("utf-8")
            if method == "GET" and url.endswith("/status"):
                oid = url.split("/v2/")[1].split("/status")[0]
                return 200, json.dumps(
                    {
                        "status_code": "200",
                        "order_id": oid,
                        "transaction_id": f"tx-{oid}",
                        "transaction_status": state["status"],
                        "gross_amount": state["gross_amount"],
                        "currency": "IDR",
                        "payment_type": "qris",
                    }
                ).encode("utf-8")
            return 404, b"{}"

        fake_provider = MidtransQrisProvider(http_client=_http)
        monkeypatch.setattr(payment_api, "_get_midtrans_provider", lambda: fake_provider)

        with TestClient(app) as client:
            tok = client.post(
                "/api/auth/login", json={"username": "admin", "password": "admin123"}
            ).json()["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # 1. Start dynamic Midtrans QRIS for seeded session 900 (Rp 25.000)
            start = client.post(
                "/api/payment/900/start",
                headers=headers,
                json={"method": "qris", "currency": "IDR", "provider": "midtrans"},
            )
            assert start.status_code == 200, start.text
            body = start.json()
            assert body["provider"] == "midtrans"
            assert body["qr_code"] == SAMPLE_EMVCO_QR
            assert body["order_id"].startswith("XN-SEED-900-")

            # 2. Poll while customer hasn't paid yet -> pending, not entitled
            p1 = client.post("/api/payment/900/poll", headers=headers)
            assert p1.status_code == 200, p1.text
            assert p1.json()["paid"] is False
            assert p1.json()["status"] == "pending"

            # 3. Amount mismatch from provider must be rejected (422)
            state["status"] = "settlement"
            state["gross_amount"] = "1000.00"
            p_bad = client.post("/api/payment/900/poll", headers=headers)
            assert p_bad.status_code == 422

            # 4. Customer pays exact amount (e.g. via DANA/GoPay QRIS) -> settled & entitled!
            state["gross_amount"] = "25000.00"
            p2 = client.post("/api/payment/900/poll", headers=headers)
            assert p2.status_code == 200, p2.text
            assert p2.json()["paid"] is True
            assert p2.json()["entitled"] is True
            ent_id = p2.json()["entitlement_id"]
            assert ent_id

            # 5. Re-polling is strictly idempotent (same single entitlement)
            p3 = client.post("/api/payment/900/poll", headers=headers)
            assert p3.status_code == 200
            assert p3.json()["entitlement_id"] == ent_id

            con = sqlite3.connect(str(test_db))
            count = con.execute(
                "SELECT COUNT(*) FROM entitlements WHERE session_id = 'SEED-900'"
            ).fetchone()[0]
            con.close()
            assert count == 1


class TestPaymentScreenMidtransAutoPolling:
    def test_payment_screen_displays_emvco_qr_blocks_bypass_and_auto_advances(
        self, monkeypatch
    ):
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-server-ui-test")
        app_qt = QApplication.instance() or QApplication([])

        poll_state = {"status": "pending"}

        def _http(method, url, headers, payload, timeout):
            if method == "POST" and url.endswith("/v2/charge"):
                return 201, json.dumps(
                    {
                        "status_code": "201",
                        "order_id": "XN-UI-1",
                        "transaction_id": "tx-ui-1",
                        "transaction_status": "pending",
                        "gross_amount": "35000.00",
                        "currency": "IDR",
                        "qr_string": SAMPLE_EMVCO_QR,
                        "expiry_time": "2026-12-18 12:00:00",
                    }
                ).encode("utf-8")
            if method == "GET" and url.endswith("/v2/XN-UI-1/status"):
                return 200, json.dumps(
                    {
                        "status_code": "200",
                        "order_id": "XN-UI-1",
                        "transaction_id": "tx-ui-1",
                        "transaction_status": poll_state["status"],
                        "gross_amount": "35000.00",
                        "currency": "IDR",
                    }
                ).encode("utf-8")
            return 404, b"{}"

        navigated: list[str] = []

        class _FakeMain(QWidget):
            session_id = "S-UI-MID"
            package = {"name": "Standard", "price": 35000}

            def show_screen(self, name: str):
                navigated.append(name)

        host = _FakeMain()
        provider = MidtransQrisProvider(http_client=_http)
        screen = PaymentScreen(host, midtrans_provider=provider, poll_interval_ms=100)
        monkeypatch.setattr(screen, "main_window", lambda: host)
        screen.setup_ui()
        host.show()
        screen.show()

        # Wait for async charge worker to render real EMVCo QR
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and screen._active_order is None:
            app_qt.processEvents()
            time.sleep(0.02)

        assert screen._active_order is not None
        assert screen._active_order.qr_code == SAMPLE_EMVCO_QR

        # Clicking Continue while unpaid must NOT bypass Midtrans verification
        screen._on_pay()
        app_qt.processEvents()
        assert navigated == []

        # Customer completes QRIS payment in DANA/GoPay -> auto-polling unlocks frame/capture!
        poll_state["status"] = "settlement"
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and "frame" not in navigated:
            app_qt.processEvents()
            time.sleep(0.03)

        assert "frame" in navigated
        assert host.payment_verified is True
        assert screen._settled is True
        assert not screen._poll_timer.isActive()
        screen.close()
        host.close()
