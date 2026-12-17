"""Phase 5 tests: Provider signature verification, sandbox test-mode gating, and decoupling."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import pytest

from api import payment_reconciliation as api_recon
from app_core.boundaries import TRACKED_LEGACY_EXCEPTIONS, check_boundaries
from payment_engine import reconciliation_audit as domain_recon
from payment_engine.providers import (
    MidtransSandboxProvider,
    ProviderNotConfiguredError,
    SimulationNotAllowedError,
    XenditSandboxProvider,
    list_providers,
)

SRC_ROOT = Path(__file__).resolve().parent.parent / "src"


class TestPaymentBoundaryClosure:
    def test_zero_tracked_legacy_boundary_exceptions_remain(self):
        assert TRACKED_LEGACY_EXCEPTIONS == frozenset()
        assert check_boundaries(SRC_ROOT) == []

    def test_api_reconciliation_facade_points_to_domain_authority(self):
        assert api_recon.append_reconciliation_audit is domain_recon.append_reconciliation_audit
        assert (
            api_recon.reset_reconciliation_audit_idempotency
            is domain_recon.reset_reconciliation_audit_idempotency
        )


class TestMidtransSandboxAdapter:
    def test_unconfigured_fails_closed(self, monkeypatch):
        monkeypatch.delenv("MIDTRANS_SERVER_KEY", raising=False)
        monkeypatch.delenv("MIDTRANS_CLIENT_KEY", raising=False)
        monkeypatch.setenv("PAYMENT_TEST_MODE", "1")
        provider = MidtransSandboxProvider()
        assert provider.is_configured is False
        assert provider.verify_signature(b"{}", "anything") is False
        with pytest.raises(ProviderNotConfiguredError):
            provider.create_order("S-1", 25000.0)

    def test_sandbox_blocked_outside_explicit_test_mode(self, monkeypatch):
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-server-test-key")
        monkeypatch.setenv("MIDTRANS_CLIENT_KEY", "SB-Mid-client-test-key")
        monkeypatch.delenv("PAYMENT_TEST_MODE", raising=False)

        provider = MidtransSandboxProvider()
        assert provider.is_configured is True
        assert all(not isinstance(p, MidtransSandboxProvider) for p in list_providers())
        with pytest.raises(SimulationNotAllowedError):
            provider.create_order("S-1", 25000.0)
        with pytest.raises(SimulationNotAllowedError):
            provider.parse_webhook(b"{}", "sig")

    def test_official_sha512_and_hmac_verification_and_status_mapping(self, monkeypatch):
        server_key = "SB-Mid-server-secret-999"
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", server_key)
        monkeypatch.setenv("MIDTRANS_CLIENT_KEY", "SB-Mid-client-999")
        monkeypatch.setenv("PAYMENT_TEST_MODE", "1")

        provider = MidtransSandboxProvider()
        assert any(isinstance(p, MidtransSandboxProvider) for p in list_providers())
        order = provider.create_order("S-MID-1", 35000.0, "IDR")
        assert order.order_id.startswith("mid-S-MID-1-")

        # Official Midtrans digest: SHA512(order_id + status_code + gross_amount + server_key)
        sig_key = hashlib.sha512(
            f"{order.order_id}20035000.00{server_key}".encode("utf-8")
        ).hexdigest()
        body = json.dumps(
            {
                "order_id": order.order_id,
                "status_code": "200",
                "gross_amount": "35000.00",
                "transaction_status": "settlement",
                "signature_key": sig_key,
            }
        ).encode("utf-8")
        event = provider.parse_webhook(body, None)
        assert event.order_ref == order.order_id
        assert event.event_type == "payment.success"
        assert event.signature_valid is True

        # Keyed HMAC-SHA512 header with SHA512= prefix
        expire_body = json.dumps(
            {"order_id": order.order_id, "transaction_status": "expire"}
        ).encode("utf-8")
        hmac_sig = "SHA512=" + hmac.new(
            server_key.encode("utf-8"), expire_body, hashlib.sha512
        ).hexdigest()
        exp_event = provider.parse_webhook(expire_body, hmac_sig)
        assert exp_event.event_type == "payment.expired"

        # Tampered signature rejected
        with pytest.raises(ValueError, match="Invalid Midtrans webhook signature"):
            provider.parse_webhook(expire_body, "SHA512=deadbeef")


class TestXenditSandboxAdapter:
    def test_unconfigured_and_customer_mode_fail_closed(self, monkeypatch):
        monkeypatch.delenv("XENDIT_API_KEY", raising=False)
        monkeypatch.delenv("XENDIT_WEBHOOK_TOKEN", raising=False)
        monkeypatch.setenv("PAYMENT_TEST_MODE", "1")
        provider = XenditSandboxProvider()
        assert provider.is_configured is False
        with pytest.raises(ProviderNotConfiguredError):
            provider.create_order("S-1", 25000.0)

        # Even when configured, customer mode (no PAYMENT_TEST_MODE) must block sandbox
        monkeypatch.setenv("XENDIT_API_KEY", "xnd_development_secret_123")
        monkeypatch.delenv("PAYMENT_TEST_MODE", raising=False)
        assert all(not isinstance(p, XenditSandboxProvider) for p in list_providers())
        with pytest.raises(SimulationNotAllowedError):
            provider.create_order("S-1", 25000.0)

    def test_rejects_unkeyed_sha256_and_verifies_hmac_and_callback_token(self, monkeypatch):
        api_key = "xnd_development_secret_123"
        cb_token = "xnd_callback_token_abc"
        monkeypatch.setenv("XENDIT_API_KEY", api_key)
        monkeypatch.setenv("XENDIT_WEBHOOK_TOKEN", cb_token)
        monkeypatch.setenv("PAYMENT_TEST_MODE", "1")

        provider = XenditSandboxProvider()
        body = json.dumps({"external_id": "xl-S1-999", "status": "PAID"}).encode("utf-8")

        # Legacy unkeyed SHA-256 MUST be rejected
        forged_unkeyed = hashlib.sha256(body).hexdigest()
        assert provider.verify_signature(body, forged_unkeyed) is False
        with pytest.raises(ValueError, match="Invalid Xendit webhook signature"):
            provider.parse_webhook(body, forged_unkeyed)

        # Official x-callback-token accepted
        ev1 = provider.parse_webhook(body, cb_token)
        assert ev1.order_ref == "xl-S1-999"
        assert ev1.event_type == "payment.success"
        assert ev1.signature_valid is True

        # Keyed HMAC-SHA256 accepted
        void_body = json.dumps({"external_id": "xl-S1-999", "status": "VOIDED"}).encode("utf-8")
        hmac_sig = hmac.new(api_key.encode("utf-8"), void_body, hashlib.sha256).hexdigest()
        ev2 = provider.parse_webhook(void_body, hmac_sig)
        assert ev2.event_type == "payment.cancelled"
