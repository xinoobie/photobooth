"""Payment providers.

A *provider* is one acquirer integration. Pluggable so a real gateway (Midtrans /
Xendit sandbox or production) can be swapped in by config; when no credentials
are configured the engine falls back to a simulation provider so checkout still
works offline.

Security rules (§5):
- Never trust a customer's confirmation button — verification is always done on
  the server.
- Webhook signatures are verified with HMAC; an invalid signature is rejected.
- Duplicate webhooks are detected by idempotency key and never create a second
  session.
- Secrets stay in environment variables (`.env.example`).
"""

from __future__ import annotations

import base64
import hmac
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from app_core.logging_config import get_logger
from app_core.config import Config

logger = get_logger("xinoobie.payment_engine.providers")


# ── domain objects ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class QrisOrder:
    """A ready-to-scan QRIS order (display on the customer kiosk screen)."""

    order_id: str
    session_id: str
    amount: float
    currency: str = "IDR"
    qr_code: str = ""          # data-code URL to render as QR
    expires_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    reference: str = ""        # acquirer reference / invoice no.
    status: str = "pending"

    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) >= self.expires_at


@dataclass(frozen=True)
class PaymentEvent:
    order_ref: str
    event_type: str          # e.g. "capture.success", "charge.success"...
    payload: dict
    signature_valid: bool
    received_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )


class ProviderNotConfiguredError(Exception):
    """Raised when a live provider is not configured and cannot create orders."""


class SimulationNotAllowedError(Exception):
    """Raised when SimulationProvider is requested in customer mode."""


class PaymentProvider:
    """Abstract acquirer. Concrete providers implement only the payment-specific
    bits; the engine owns the QRIS display flow, polling and idempotency."""

    name: str = "provider"

    def supports_qris(self) -> bool:
        return True

    def supports_webhook(self) -> bool:
        return True

    def requires_signature(self) -> bool:
        return False

    @property
    def is_configured(self) -> bool:
        return True

    def create_order(self, session_id: str, amount: float,
                     currency: str = "IDR", **kwargs) -> QrisOrder:
        raise NotImplementedError

    def get_order(self, order_ref: str) -> Optional[QrisOrder]:
        raise NotImplementedError

    def parse_webhook(self, body: bytes, signature: Optional[str]) -> PaymentEvent:
        """Parse + validate a raw webhook; returns the *verified* event or raises."""
        raise NotImplementedError

    def icon(self) -> str:
        """Malformed text to show under QRIS on the kiosk screen."""
        return "QRIS"

    def label(self) -> str:
        return self.name


# ── simulation provider (offline / demo) ────────────────────────────────────

class SimulationProvider(PaymentProvider):
    """Local sandbox. Produces a QRIS order and accepts arbitrary webhooks — it
    never hits a real acquirer, which is exactly what the kiosk needs to demo
    and test without credentials."""

    name = "Simulation (offline sandbox)"

    def create_order(self, session_id: str, amount: float,
                     currency: str = "IDR", **kwargs) -> QrisOrder:
        order_id = f"SIM-{int(time.time())}-{os.urandom(2).hex()}"
        qr = (f"https://pay.sandbox.midtrans.com/snap/v1/{order_id}?amount={int(amount * 100):013d}"
              f"&currency={currency}&bank=BNI")
        return QrisOrder(
            order_id=order_id,
            session_id=session_id,
            amount=amount,
            currency=currency,
            qr_code=qr,
            expires_at=datetime.now(timezone.utc).replace(
                year=datetime.now(timezone.utc).year + 1),
            reference=f"SIM-{order_id}",
        )

    def get_order(self, order_ref: str) -> Optional[QrisOrder]:
        return None  # simulated orders are single-shot

    def parse_webhook(self, body: bytes, signature: Optional[str]) -> PaymentEvent:
        # Simulation does not sign; treat everything as valid. A realistic
        # webhook is JSON with an event type and order reference.
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except Exception:
            data = {}
        order_ref = str(data.get("order_ref", ""))
        if not order_ref:
            order_ref = body.decode().split("event=", 1)[0].strip()
        event_type = str(data.get("event", "payment.success"))
        return PaymentEvent(
            order_ref=order_ref,
            event_type=event_type,
            payload=data,
            signature_valid=True,
        )

    def verify_signature(self, payload: bytes, signature: Optional[str]) -> bool:
        """Sandbox signature verification.

        Offline/sandbox mode treats a missing signature as a valid offline
        callback (no key material to check against). Any explicit signature is
        accepted only when it verifies against the order reference carried by
        the webhook payload -- a tampered signature (``"bad"``) therefore
        yields ``False`` and the caller rejects the event with 401.
        """
        if signature is None:
            return True
        try:
            data = json.loads(payload.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return False
        expected = str(data.get("order_ref", "") or "").strip()
        return hmac.compare_digest(expected, signature)


# ── real acquirer sandbox providers (credentials via environment) ───────────

class LiveProvider(PaymentProvider):
    """Base for real SDKs (Midtrans / Xendit). Credentials are loaded from
    environment variables dynamically — never from source or config files."""

    is_sandbox: bool = False

    def __init__(self, name: str, env_keys: Iterable[str]) -> None:
        self._name = name
        self._env_keys = list(env_keys)

    def _key(self, env_name: str) -> str:
        return (os.environ.get(env_name, "") or "").strip()

    @property
    def is_configured(self) -> bool:
        return all(bool(self._key(k)) for k in self._env_keys)

    def requires_signature(self) -> bool:
        return True

    def _require_ready(self) -> None:
        if not self.is_configured:
            raise ProviderNotConfiguredError(
                f"{self._name} provider is not configured"
            )
        if self.is_sandbox and not is_simulation_allowed():
            raise SimulationNotAllowedError(
                f"{self._name} sandbox provider requires explicit test mode"
            )

    def icon(self) -> str:
        return self._name

    def label(self) -> str:
        return self._name


_MIDTRANS_STATUS_TO_EVENT: dict[str, str] = {
    "settlement": "payment.success",
    "capture": "payment.success",
    "expire": "payment.expired",
    "cancel": "payment.cancelled",
    "deny": "payment.failed",
    "failure": "payment.failed",
    "pending": "payment.pending",
}

_XENDIT_STATUS_TO_EVENT: dict[str, str] = {
    "paid": "payment.success",
    "settled": "payment.success",
    "succeeded": "payment.success",
    "completed": "payment.success",
    "expired": "payment.expired",
    "cancelled": "payment.cancelled",
    "canceled": "payment.cancelled",
    "voided": "payment.cancelled",
    "failed": "payment.failed",
    "pending": "payment.pending",
}


class MidtransSandboxProvider(LiveProvider):
    """Midtrans Snap (on-site QRIS). Sandbox keys: MIDTRANS_SERVER_KEY,
    MIDTRANS_CLIENT_KEY. Operates only in explicit test mode."""

    name = "Midtrans (sandbox)"
    is_sandbox = True

    def __init__(self) -> None:
        super().__init__(self.name, ("MIDTRANS_SERVER_KEY", "MIDTRANS_CLIENT_KEY"))

    def create_order(self, session_id: str, amount: float, currency: str = "IDR",
                     **kwargs) -> QrisOrder:
        self._require_ready()
        order_id = f"mid-{session_id}-{int(time.time())}"
        order = QrisOrder(
            order_id=order_id, session_id=session_id, amount=amount,
            currency=currency,
            qr_code=(f"https://qrcode.example.com/m/{order_id}"),
            expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
            reference=order_id, status="pending",
        )
        logger.info("Midtrans sandbox order created: %s", order_id)
        return order

    def verify_signature(self, payload: bytes, signature: Optional[str]) -> bool:
        server_key = self._key("MIDTRANS_SERVER_KEY")
        if not server_key or not self.is_configured:
            return False

        # Parse JSON once if possible so we can check official Midtrans
        # SHA512(order_id + status_code + gross_amount + server_key).
        data: Optional[dict] = None
        try:
            parsed = json.loads(payload.decode("utf-8", "replace"))
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, TypeError):
            data = None

        provided = (signature or "").strip()
        if provided.upper().startswith("SHA512="):
            provided = provided.split("=", 1)[1].strip()
        if not provided and data is not None:
            provided = str(data.get("signature_key", "") or "").strip()
        if not provided:
            return False

        # 1. Official Midtrans notification digest
        if data is not None and all(
            k in data for k in ("order_id", "status_code", "gross_amount")
        ):
            raw_sig_input = (
                f"{data['order_id']}{data['status_code']}"
                f"{data['gross_amount']}{server_key}"
            ).encode("utf-8")
            expected_midtrans = hashlib.sha512(raw_sig_input).hexdigest()
            if hmac.compare_digest(expected_midtrans, provided.lower()):
                return True

        # 2. Keyed HMAC-SHA512 over raw payload bytes
        expected_hmac = hmac.new(
            server_key.encode("utf-8"), payload, hashlib.sha512
        ).hexdigest()
        return hmac.compare_digest(expected_hmac, provided.lower())

    def parse_webhook(self, body: bytes, signature: Optional[str]) -> PaymentEvent:
        self._require_ready()
        if not self.verify_signature(body, signature):
            raise ValueError("Invalid Midtrans webhook signature")
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid Midtrans webhook JSON payload") from exc
        if not isinstance(data, dict):
            raise ValueError("Invalid Midtrans webhook JSON object")
        order_ref = str(data.get("order_id") or data.get("order_ref") or "").strip()
        if not order_ref:
            raise ValueError("Missing order_id in Midtrans webhook")
        raw_status = str(data.get("transaction_status") or data.get("status") or "").strip().lower()
        event_type = _MIDTRANS_STATUS_TO_EVENT.get(raw_status, str(data.get("event") or "payment.pending"))
        return PaymentEvent(
            order_ref=order_ref,
            event_type=event_type,
            payload=data,
            signature_valid=True,
        )


class XenditSandboxProvider(LiveProvider):
    """Xendit sandbox adapter. Keys: XENDIT_API_KEY (and optional
    XENDIT_WEBHOOK_TOKEN for x-callback-token verification). Operates only in
    explicit test mode."""

    name = "Xendit (sandbox)"
    is_sandbox = True

    def __init__(self) -> None:
        super().__init__(self.name, ("XENDIT_API_KEY",))

    def create_order(self, session_id: str, amount: float, currency: str = "IDR",
                     **kwargs) -> QrisOrder:
        self._require_ready()
        order_id = f"xl-{session_id}-{int(time.time())}"
        order = QrisOrder(
            order_id=order_id, session_id=session_id, amount=amount,
            currency=currency,
            qr_code=(f"https://qrcode.example.com/x/{order_id}"),
            expires_at=datetime.now(timezone.utc).replace(year=datetime.now(timezone.utc).year + 1),
            reference=order_id, status="pending",
        )
        logger.info("Xendit sandbox order created: %s", order_id)
        return order

    def verify_signature(self, payload: bytes, signature: Optional[str]) -> bool:
        api_key = self._key("XENDIT_API_KEY")
        if not signature or not api_key or not self.is_configured:
            return False
        provided = signature.strip()
        if not provided:
            return False

        # 1. Official Xendit x-callback-token verification when configured
        callback_token = self._key("XENDIT_WEBHOOK_TOKEN")
        if callback_token and hmac.compare_digest(callback_token, provided):
            return True

        # 2. Keyed HMAC-SHA256 using XENDIT_API_KEY (never unkeyed SHA-256)
        expected_hmac = hmac.new(
            api_key.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected_hmac, provided.lower())

    def parse_webhook(self, body: bytes, signature: Optional[str]) -> PaymentEvent:
        self._require_ready()
        if not self.verify_signature(body, signature):
            raise ValueError("Invalid Xendit webhook signature")
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid Xendit webhook JSON payload") from exc
        if not isinstance(data, dict):
            raise ValueError("Invalid Xendit webhook JSON object")
        order_ref = str(
            data.get("external_id") or data.get("reference_id") or data.get("order_ref") or ""
        ).strip()
        if not order_ref:
            raise ValueError("Missing external_id in Xendit webhook")
        raw_status = str(data.get("status") or "").strip().lower()
        event_type = _XENDIT_STATUS_TO_EVENT.get(raw_status, str(data.get("event") or "payment.pending"))
        return PaymentEvent(
            order_ref=order_ref,
            event_type=event_type,
            payload=data,
            signature_valid=True,
        )


# ── registry ────────────────────────────────────────────────────────────────

_PROVIDERS: dict[str, PaymentProvider] = {}


def register_provider(provider: PaymentProvider) -> PaymentProvider:
    _PROVIDERS[provider.name.split(" (")[0]] = provider
    return provider


def list_providers() -> list[PaymentProvider]:
    """Return configured providers, gating simulation and sandbox providers
    behind explicit test mode (fail-closed default)."""
    providers = []
    for p in _PROVIDERS.values():
        if isinstance(p, SimulationProvider):
            if is_simulation_allowed():
                providers.append(p)
        elif getattr(p, "is_sandbox", False):
            if is_simulation_allowed() and p.is_configured:
                providers.append(p)
        elif p.is_configured:
            providers.append(p)
    return providers


def get_provider(name: str) -> Optional[PaymentProvider]:
    return _PROVIDERS.get(name)


def available_providers() -> list[PaymentProvider]:
    return list_providers()


def is_simulation_allowed() -> bool:
    """Return True only when explicit test mode is active.

    Test mode can be enabled in two ways:
      * environment variable  PAYMENT_TEST_MODE=1
      * config payment.mode == "test"
    The default configuration (payment.mode == "customer") is fail-closed.
    """
    cfg = Config.instance()
    payment_cfg = cfg.payment_settings or {}
    config_mode = str(payment_cfg.get("mode", "customer")).lower()
    env_mode = os.environ.get("PAYMENT_TEST_MODE", "")
    return env_mode == "1" or config_mode == "test"


_MIDTRANS_STATUS_TO_NORMALIZED: dict[str, str] = {
    "settlement": "paid",
    "capture": "paid",
    "pending": "pending",
    "expire": "expired",
    "cancel": "cancelled",
    "deny": "failed",
    "failure": "failed",
    "refund": "refunded",
    "partial_refund": "partially_refunded",
}


class MidtransAPIError(RuntimeError):
    """Raised when Midtrans Core API returns a non-success response or transport error."""

    def __init__(self, message: str, status_code: Optional[int] = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def _parse_midtrans_expiry(raw: Optional[str], fallback_minutes: int = 15) -> datetime:
    """Parse Midtrans ``expiry_time`` (``YYYY-MM-DD HH:MM:SS`` WIB or ISO-8601) into UTC."""
    if raw:
        text = str(raw).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(text, fmt)
                if dt.tzinfo is None:
                    # Midtrans Core API returns expiry_time in Asia/Jakarta (UTC+7).
                    wib = timezone(timedelta(hours=7))
                    dt = dt.replace(tzinfo=wib)
                return dt.astimezone(timezone.utc)
            except ValueError:
                continue
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc) + timedelta(minutes=max(1, int(fallback_minutes)))


def _default_midtrans_http(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: Optional[bytes],
    timeout: float,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        return int(exc.code), body
    except urllib.error.URLError as exc:
        raise MidtransAPIError(f"Midtrans network error: {exc.reason}") from exc


class MidtransQrisProvider(LiveProvider):
    """Real Midtrans Core API v2 Dynamic QRIS provider (Sandbox & Production).

    Generates EMVCo QRIS strings scannable by DANA, GoPay, OVO, ShopeePay,
    LinkAja, and all Indonesian M-Banking apps, and supports server-side
    status polling (``GET /v2/{order_id}/status``) so local kiosk PCs do not
    require a public webhook URL.

    Environment variables:
      * ``MIDTRANS_SERVER_KEY`` (required) — SB-Mid-server-... or Mid-server-...
      * ``MIDTRANS_IS_PRODUCTION`` (optional, default ``false``) — ``true`` for live
      * ``MIDTRANS_QRIS_ACQUIRER`` (optional, default ``gopay``) — ``gopay`` | ``airpay shopee``
      * ``MIDTRANS_EXPIRY_MINUTES`` (optional, default ``15``)
    """

    name = "MidtransQRIS"
    is_sandbox = False

    def __init__(
        self,
        *,
        http_client: Optional[
            Callable[[str, str, dict[str, str], Optional[bytes], float], tuple[int, bytes]]
        ] = None,
        timeout: float = 15.0,
    ) -> None:
        super().__init__(self.name, ("MIDTRANS_SERVER_KEY",))
        self._http = http_client or _default_midtrans_http
        self._timeout = float(timeout)

    @property
    def is_production(self) -> bool:
        raw = (os.environ.get("MIDTRANS_IS_PRODUCTION") or "").strip().lower()
        return raw in ("1", "true", "yes", "on")

    @property
    def base_url(self) -> str:
        override = (os.environ.get("MIDTRANS_BASE_URL") or "").strip().rstrip("/")
        if override:
            return override
        return (
            "https://api.midtrans.com"
            if self.is_production
            else "https://api.sandbox.midtrans.com"
        )

    @property
    def acquirer(self) -> str:
        val = (os.environ.get("MIDTRANS_QRIS_ACQUIRER") or "gopay").strip().lower()
        return val if val in ("gopay", "airpay shopee") else "gopay"

    @property
    def expiry_minutes(self) -> int:
        raw = (os.environ.get("MIDTRANS_EXPIRY_MINUTES") or "15").strip()
        try:
            return max(1, min(1440, int(raw)))
        except ValueError:
            return 15

    def _auth_headers(self) -> dict[str, str]:
        server_key = self._key("MIDTRANS_SERVER_KEY")
        token = base64.b64encode(f"{server_key}:".encode("utf-8")).decode("ascii")
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Basic {token}",
        }

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        self._require_ready()
        url = f"{self.base_url}{path}"
        raw_payload = json.dumps(body).encode("utf-8") if body is not None else None
        status_code, resp_bytes = self._http(
            method, url, self._auth_headers(), raw_payload, self._timeout
        )
        try:
            data = json.loads(resp_bytes.decode("utf-8", "replace")) if resp_bytes else {}
        except ValueError as exc:
            raise MidtransAPIError(
                f"Midtrans returned non-JSON response (HTTP {status_code})",
                status_code=status_code,
                body=resp_bytes.decode("utf-8", "replace"),
            ) from exc

        api_code = str(data.get("status_code") or status_code)
        if status_code >= 400 or (api_code.isdigit() and int(api_code) >= 400):
            msg = str(data.get("status_message") or f"Midtrans HTTP {status_code}")
            raise MidtransAPIError(msg, status_code=status_code, body=data)
        return data

    def create_order(
        self,
        session_id: str,
        amount: float,
        currency: str = "IDR",
        **kwargs,
    ) -> QrisOrder:
        """Charge a dynamic Midtrans QRIS order via ``POST /v2/charge``."""
        self._require_ready()
        gross_amount = int(round(float(amount)))
        if gross_amount <= 0:
            raise ValueError("QRIS charge amount must be > 0")

        order_id = str(
            kwargs.get("order_id") or f"XN-{session_id}-{int(time.time())}"
        ).strip()
        exp_min = int(kwargs.get("expiry_minutes") or self.expiry_minutes)
        acq = str(kwargs.get("acquirer") or self.acquirer)

        payload: dict[str, Any] = {
            "payment_type": "qris",
            "transaction_details": {
                "order_id": order_id,
                "gross_amount": gross_amount,
            },
            "qris": {"acquirer": acq},
            "custom_expiry": {
                "expiry_duration": exp_min,
                "unit": "minute",
            },
        }
        data = self._request("POST", "/v2/charge", payload)

        # Prefer raw EMVCo qr_string (renders directly into QRWidget offline-safe);
        # fall back to Midtrans generate-qr-code action URL if qr_string absent.
        qr_value = str(data.get("qr_string") or "").strip()
        if not qr_value:
            for action in data.get("actions") or []:
                if isinstance(action, dict) and action.get("name") == "generate-qr-code":
                    qr_value = str(action.get("url") or "").strip()
                    break
        if not qr_value:
            raise MidtransAPIError(
                "Midtrans charge response did not include qr_string or QR URL",
                body=data,
            )

        expires_at = _parse_midtrans_expiry(data.get("expiry_time"), fallback_minutes=exp_min)
        raw_status = str(data.get("transaction_status") or "pending").lower()
        normalized = _MIDTRANS_STATUS_TO_NORMALIZED.get(raw_status, "pending")
        reference = str(data.get("transaction_id") or order_id)

        order = QrisOrder(
            order_id=str(data.get("order_id") or order_id),
            session_id=session_id,
            amount=float(gross_amount),
            currency=str(data.get("currency") or currency or "IDR"),
            qr_code=qr_value,
            expires_at=expires_at,
            reference=reference,
            status=normalized,
        )
        logger.info(
            "Midtrans QRIS order created: order_id=%s amount=%d mode=%s",
            order.order_id,
            gross_amount,
            "production" if self.is_production else "sandbox",
        )
        return order

    def check_status(self, order_id: str) -> dict[str, Any]:
        """Poll ``GET /v2/{order_id}/status`` and normalize transaction state."""
        data = self._request("GET", f"/v2/{order_id}/status")
        raw_status = str(data.get("transaction_status") or "pending").strip().lower()
        normalized = _MIDTRANS_STATUS_TO_NORMALIZED.get(raw_status, "pending")
        try:
            gross = float(data.get("gross_amount") or 0.0)
        except (TypeError, ValueError):
            gross = 0.0
        return {
            "order_id": str(data.get("order_id") or order_id),
            "status": normalized,
            "provider_status": raw_status,
            "amount": gross,
            "currency": str(data.get("currency") or "IDR"),
            "transaction_id": str(data.get("transaction_id") or ""),
            "payment_type": str(data.get("payment_type") or "qris"),
            "raw": data,
        }

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        """Cancel an unpaid QRIS order via ``POST /v2/{order_id}/cancel``."""
        return self._request("POST", f"/v2/{order_id}/cancel", {})

    def refund_order(
        self,
        order_id: str,
        *,
        amount: Optional[float] = None,
        reason: str = "operator_refund",
    ) -> dict[str, Any]:
        """Issue a full or partial refund via ``POST /v2/{order_id}/refund``."""
        body: dict[str, Any] = {"reason": reason}
        if amount is not None:
            body["amount"] = int(round(float(amount)))
        return self._request("POST", f"/v2/{order_id}/refund", body)

    def verify_signature(self, payload: bytes, signature: Optional[str]) -> bool:
        server_key = self._key("MIDTRANS_SERVER_KEY")
        if not server_key or not self.is_configured:
            return False

        data: Optional[dict] = None
        try:
            parsed = json.loads(payload.decode("utf-8", "replace"))
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, TypeError):
            data = None

        provided = (signature or "").strip()
        if provided.upper().startswith("SHA512="):
            provided = provided.split("=", 1)[1].strip()
        if not provided and data is not None:
            provided = str(data.get("signature_key", "") or "").strip()
        if not provided:
            return False

        if data is not None and all(
            k in data for k in ("order_id", "status_code", "gross_amount")
        ):
            raw_sig_input = (
                f"{data['order_id']}{data['status_code']}"
                f"{data['gross_amount']}{server_key}"
            ).encode("utf-8")
            expected_midtrans = hashlib.sha512(raw_sig_input).hexdigest()
            if hmac.compare_digest(expected_midtrans, provided.lower()):
                return True

        expected_hmac = hmac.new(
            server_key.encode("utf-8"), payload, hashlib.sha512
        ).hexdigest()
        return hmac.compare_digest(expected_hmac, provided.lower())

    def parse_webhook(self, body: bytes, signature: Optional[str]) -> PaymentEvent:
        self._require_ready()
        if not self.verify_signature(body, signature):
            raise ValueError("Invalid Midtrans webhook signature")
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid Midtrans webhook JSON payload") from exc
        if not isinstance(data, dict):
            raise ValueError("Invalid Midtrans webhook JSON object")
        order_ref = str(data.get("order_id") or data.get("order_ref") or "").strip()
        if not order_ref:
            raise ValueError("Missing order_id in Midtrans webhook")
        raw_status = str(data.get("transaction_status") or data.get("status") or "").strip().lower()
        event_type = _MIDTRANS_STATUS_TO_EVENT.get(
            raw_status, str(data.get("event") or "payment.pending")
        )
        return PaymentEvent(
            order_ref=order_ref,
            event_type=event_type,
            payload=data,
            signature_valid=True,
        )


VALID_ACTIVE_PROVIDERS: tuple[str, ...] = ("midtrans", "xendit", "simulation", "none")


def is_production_payment_mode() -> bool:
    """Return True when APP_ENV / XINOOBIE_ENV is production."""
    env = (os.environ.get("APP_ENV") or os.environ.get("XINOOBIE_ENV") or "").strip().lower()
    return env in ("production", "prod")


def get_active_provider_name(override: Optional[str] = None) -> str:
    """Resolve the single configured active provider name (PID-2 Option A)."""
    raw = override
    if raw is None:
        raw = os.environ.get("ACTIVE_PAYMENT_PROVIDER")
    if not raw:
        cfg = Config.instance().payment_settings or {}
        raw = cfg.get("active_provider")
    name = str(raw or "").strip().lower()
    if name in VALID_ACTIVE_PROVIDERS:
        return name
    # Explicit default: simulation only when test mode is enabled and not in production
    if not is_production_payment_mode() and is_simulation_allowed():
        return "simulation"
    if MidtransQrisProvider().is_configured:
        return "midtrans"
    return "none"


def resolve_active_provider(configured_name: Optional[str] = None) -> PaymentProvider:
    """Enforce PID-2 Option A: return the SINGLE active provider with ZERO silent fallback.

    * Production mode strictly rejects ``simulation``.
    * Missing credentials fail closed with ``ProviderNotConfiguredError``.
    * Never falls back to another acquirer or simulation.
    """
    name = get_active_provider_name(configured_name)
    if name == "none":
        raise ProviderNotConfiguredError("No active payment provider is configured")
    if name == "simulation":
        if is_production_payment_mode():
            raise SimulationNotAllowedError(
                "Simulation payment provider is strictly forbidden in production mode"
            )
        if not is_simulation_allowed():
            raise SimulationNotAllowedError(
                "Simulation payment provider requires explicit test mode (PAYMENT_TEST_MODE=1)"
            )
        return _PROVIDERS["Simulation"]
    if name == "midtrans":
        provider = _PROVIDERS["MidtransQRIS"]
        if not provider.is_configured:
            raise ProviderNotConfiguredError(
                "Active provider 'midtrans' is not configured (set MIDTRANS_SERVER_KEY)"
            )
        return provider
    if name == "xendit":
        provider = _PROVIDERS["Xendit"]
        if not provider.is_configured:
            raise ProviderNotConfiguredError(
                "Active provider 'xendit' is not configured (set XENDIT_API_KEY)"
            )
        if getattr(provider, "is_sandbox", False) and not is_simulation_allowed():
            raise SimulationNotAllowedError(
                "Xendit sandbox provider requires explicit test mode"
            )
        return provider
    raise ProviderNotConfiguredError(f"Unknown payment provider: {name}")


# seed providers (order matters: simulation first as fallback)
register_provider(SimulationProvider())
register_provider(MidtransSandboxProvider())
register_provider(MidtransQrisProvider())
register_provider(XenditSandboxProvider())

__all__ = [
    "PaymentProvider", "QrisOrder", "PaymentEvent",
    "SimulationProvider", "LiveProvider",
    "MidtransAPIError", "MidtransQrisProvider",
    "MidtransSandboxProvider", "XenditSandboxProvider",
    "VALID_ACTIVE_PROVIDERS", "is_production_payment_mode",
    "get_active_provider_name", "resolve_active_provider",
    "list_providers", "get_provider", "available_providers",
]
