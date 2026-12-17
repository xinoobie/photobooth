"""Pydantic request/response schemas for the Xinoobie Photobooth API.

These models are used by the FastAPI backend for the admin dashboard.
All datetime fields are serialized as ISO-8601 strings by FastAPI + OpenAPI.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


# ── shared ──────────────────────────────────────────────────────────────────

class Timestamped(BaseModel):
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ErrorDetail(BaseModel):
    code: str
    message: str
    status: int
    correlation_id: str
    timestamp: str


class ErrorEnvelope(BaseModel):
    detail: object
    error: ErrorDetail


class HealthResponse(BaseModel):
    status: str
    database: str
    timestamp: str


# ── sessions ────────────────────────────────────────────────────────────────

class SessionCreate(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64)
    user_id: int = Field(..., ge=1)
    package_id: Optional[int] = Field(None, ge=1)
    language: str = Field(default="id", min_length=2, max_length=8)


class SessionList(BaseModel):
    id: int
    session_id: str
    package_id: Optional[int] = None
    user_id: int
    language: str = "id"
    booth_id: Optional[str] = None
    branch_id: Optional[str] = None
    status: str
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    capture_quota: int = 0
    retake_quota: int = 0
    print_quota: int = 0
    total_photos: int = 0
    total_prints: int = 0
    total_revenue: float = 0.0
    gallery: Optional[dict] = None


class SessionDetail(SessionList):
    booth_id: Optional[str] = None
    notes: Optional[str] = None
    language: str = "id"


# ── packages ────────────────────────────────────────────────────────────────

class PackageBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: Optional[str] = None
    photo_count: int = Field(..., ge=1)
    price: float = Field(..., ge=0)
    retake_limit: int = Field(default=3, ge=0)
    is_enabled: bool = True
    category: Optional[str] = None


class PackageCreate(PackageBase):
    pass


class PackageUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    description: Optional[str] = None
    photo_count: Optional[int] = Field(None, ge=1)
    price: Optional[float] = Field(None, ge=0)
    retake_limit: Optional[int] = Field(None, ge=0)
    is_enabled: Optional[bool] = None
    category: Optional[str] = None


class PackageResponse(PackageBase, Timestamped):
    id: int
    sessions_count: int = 0

    model_config = ConfigDict(from_attributes=True)


# ── transactions ─────────────────────────────────────────────────────────────

class TransactionList(BaseModel):
    id: int
    session_id: int
    package_name: str
    amount: float
    currency: str = "IDR"
    payment_method: str
    method_reference: Optional[str] = None
    provider_id: Optional[str] = None
    status: str
    voucher_code: Optional[str] = None
    discount_amount: float = 0.0
    refunded_amount: float = 0.0
    created_at: Optional[datetime] = None


class TransactionResponse(TransactionList):
    notes: Optional[str] = None
    updated_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class TransactionFilter(BaseModel):
    session_id: Optional[str] = None
    payment_method: Optional[str] = None
    status: Optional[str] = None


# ── vouchers ────────────────────────────────────────────────────────────────

class VoucherBase(BaseModel):
    code: str = Field(..., min_length=2, max_length=64)
    discount_type: str = Field(default="percent", pattern="^(percent|fixed)$")
    value: float = Field(default=0.0, ge=0)
    description: Optional[str] = None
    is_active: bool = True
    max_uses: int = 0


class VoucherCreate(VoucherBase):
    pass


class VoucherUpdate(BaseModel):
    code: Optional[str] = Field(None, min_length=2, max_length=64)
    discount_type: Optional[str] = Field(None, pattern="^(percent|fixed)$")
    value: Optional[float] = Field(None, ge=0)
    description: Optional[str] = None
    is_active: Optional[bool] = None
    max_uses: Optional[int] = None


class VoucherResponse(VoucherBase, Timestamped):
    id: int

    model_config = ConfigDict(from_attributes=True)


# ── hardware ────────────────────────────────────────────────────────────────

class CameraSettings(BaseModel):
    device_name: str = "IP Webcam (mock)"
    connection_type: str = "network"
    is_enabled: bool = True
    resolution: str = "1920x1080"
    fps: int = 30
    auto_focus: bool = True
    manual_focus: bool = False
    iso: Optional[int] = None
    shutter_speed: Optional[float] = None
    aperture: Optional[float] = None
    white_balance: Optional[str] = None
    exposure_compensation: Optional[float] = None

    model_config = ConfigDict(from_attributes=True)


class PrinterSettings(BaseModel):
    name: str = "Default Printer"
    device_name: str = "POS-580 (mock)"
    connection_type: str = "usb"
    is_enabled: bool = True
    paper_size: str = "4x6"
    resolution_dpi: int = 600
    is_dye_sublimation: bool = False

    model_config = ConfigDict(from_attributes=True)


class HardwareState(BaseModel):
    cameras: list[CameraSettings] = []
    printers: list[PrinterSettings] = []


# ── storage ────────────────────────────────────────────────────────────────

class StorageUsage(BaseModel):
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    used_percent: float = 0.0
    session_count: int = 0
    print_job_count: int = 0
    gallery_count: int = 0

    model_config = ConfigDict(from_attributes=True)


# ── analytics ───────────────────────────────────────────────────────────────

class RevenuePoint(BaseModel):
    date: str
    sessions: int = 0
    revenue: float = 0.0
    prints: int = 0


class AnalyticsReport(BaseModel):
    daily: list[RevenuePoint] = []
    monthly: list[RevenuePoint] = []
    popular: list[dict] = []
    total_sessions: int = 0
    total_revenue: float = 0.0
    total_prints: int = 0
    active_booths: int = 0
    device_status: dict = {}


# ── login / access control ───────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str
    pin: str = ""


class LoginResponse(BaseModel):
    ok: bool
    token: Optional[str] = None
    user_id: Optional[int] = None
    role: Optional[str] = None
    detail: Optional[str] = None


# ── entitlements & payment events ───────────────────────────────────────────

class EntitlementResponse(BaseModel):
    entitlement_id: str
    session_id: str
    transaction_id: Optional[int] = None
    package_id: Optional[int] = None
    package_snapshot: dict
    capture_quota: int = 0
    retake_quota: int = 0
    duration_seconds: int = 0
    print_quota: int = 0
    filters: list = []
    frames: dict = {}
    effects: dict = {}
    gallery_entitled: bool = False
    gallery_expires_at: Optional[str] = None
    revoked: bool = False
    created_at: str


class PaymentEventResponse(BaseModel):
    id: int
    order_ref: str
    event_type: str
    signature_valid: bool
    provider_id: Optional[str] = None
    provider_transaction_id: Optional[str] = None
    provider_amount: Optional[float] = None
    provider_currency: Optional[str] = None
    provider_status: Optional[str] = None
    payment_status: Optional[str] = None
    validation_status: Optional[str] = None
    validation_notes: Optional[str] = None
    received_at: str

    model_config = ConfigDict(from_attributes=True)
