"""Tests for v1.1 Commercial Polish Sprint (Areas 1-5):

1. UI/UX Kiosk: scrollable filter grid, Before/After toggle, PIN operator menu
2. Camera & Capture: studio flash overlay, live mirror toggle, Boomerang GIF
3. Payment & Operator: voucher discount + 100% free voucher + PIN operator unlock
4. Mobile Gallery: animated GIF preserved in preview/download + strip+GIF+HD HTML
5. Admin & Booth Sync: direct PNG frame upload API + public packages catalog + AST boundaries
"""

from __future__ import annotations

import base64
import io
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.testclient import TestClient

from api import delivery as delivery_api
from api.main import app
from app_core.boundaries import check_boundaries
from app_core.security import hash_pin, verify_operator_pin
from image_processing_engine import create_boomerang_gif
from qr_engine import QRManager
from qr_engine.store import DeliveryStore


def _ensure_qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _login_admin(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _make_sample_png(path: Path, color: tuple[int, int, int], size=(320, 420)) -> Path:
    img = Image.new("RGB", size, color)
    img.save(path, format="PNG")
    return path


def _png_b64(color=(120, 80, 220), size=(64, 96)) -> str:
    buf = io.BytesIO()
    Image.new("RGBA", size, (*color, 255)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_boomerang_gif_generation(tmp_path):
    p1 = _make_sample_png(tmp_path / "shot_1.png", (255, 80, 80))
    p2 = _make_sample_png(tmp_path / "shot_2.png", (80, 255, 80))
    p3 = _make_sample_png(tmp_path / "shot_3.png", (80, 80, 255))
    out = tmp_path / "boomerang.gif"

    result = create_boomerang_gif([p1, p2, p3], out, max_size=(360, 480), duration_ms=250)
    assert result == out
    assert out.is_file() and out.stat().st_size > 0

    with Image.open(out) as gif:
        assert gif.format == "GIF"
        assert getattr(gif, "is_animated", False) is True
        # 3 photos with boomerang=True => [0, 1, 2, 1] = 4 frames
        assert getattr(gif, "n_frames", 1) == 4


def test_operator_pin_verification(monkeypatch):
    monkeypatch.setenv("OPERATOR_UNLOCK_PIN", "987654")
    assert verify_operator_pin("987654") is True
    assert verify_operator_pin("000000") is False

    hashed = hash_pin("246810", iterations=10_000)
    monkeypatch.setenv("OPERATOR_UNLOCK_PIN", hashed)
    assert verify_operator_pin("246810") is True
    assert verify_operator_pin("987654") is False


def test_v11_kiosk_widgets_and_payment_controls(monkeypatch):
    _ensure_qapp()
    from customer_interface.screens.countdown_screen import CountdownScreen
    from customer_interface.screens.filter_screen import FilterScreen
    from customer_interface.screens.live_preview_screen import LivePreviewScreen
    from customer_interface.screens.payment_screen import PaymentScreen
    from customer_interface.screens.photo_editor_screen import PhotoEditorScreen
    from payment_engine import VoucherManager

    # 1) FilterScreen uses a QScrollArea and shows all 19+ filters
    fs = FilterScreen()
    fs.setup_ui()
    assert hasattr(fs, "_scroll")
    assert len(fs._filters) >= 12

    # 2) LivePreviewScreen mirror toggle flips preview mirroring live
    lp = LivePreviewScreen()
    lp.setup_ui()
    before_mirror = lp._mirror
    lp._toggle_mirror()
    assert lp._mirror is (not before_mirror)
    assert ("OFF" if not lp._mirror else "ON") in lp._mirror_btn.text()

    # 3) CountdownScreen triggers full-screen studio flash overlay cleanly
    cs = CountdownScreen()
    cs.setup_ui()
    cs._trigger_flash()
    assert cs._flash_overlay is not None
    assert cs._flash_alpha > 0.5
    cs._flash_timer.stop()

    # 4) PhotoEditorScreen Before/After toggle switches state cleanly
    pe = PhotoEditorScreen()
    pe.setup_ui()
    assert pe._showing_original is False
    pe._toggle_compare_original()
    assert pe._showing_original is True
    assert "Asli" in pe._compare_btn.text()

    # 5) PaymentScreen: voucher partial discount + 100% free voucher + PIN operator unlock
    vm = VoucherManager()
    vm.create_voucher("VIPFREE", "percent", 100.0, "Free event VIP")

    nav_targets: list[str] = []
    fake_mw = SimpleNamespace(
        session_id="S-V11-TEST",
        package={"name": "Standard", "price": 40000, "photo_count": 2},
        payment_verified=False,
        payment_transaction_id=None,
    )

    ps = PaymentScreen(voucher_manager=vm)
    ps.setup_ui()
    ps._package = fake_mw.package
    ps.main_window = lambda: fake_mw
    ps.go = lambda target: nav_targets.append(target)

    # 25% discount (HALO25) -> 30,000 IDR
    assert ps.apply_voucher_code("halo25") is True
    assert ps._effective_price() == 30000.0
    assert fake_mw.payment_verified is False

    # Invalid voucher rejected
    assert ps.apply_voucher_code("NOTREAL") is False

    # 100% voucher auto-unlocks session to "frame"
    assert ps.apply_voucher_code("VIPFREE") is True
    assert fake_mw.payment_verified is True
    assert nav_targets[-1] == "frame"

    # PIN-verified Operator Unlock
    monkeypatch.setenv("OPERATOR_UNLOCK_PIN", "654321")
    fake_mw.payment_verified = False
    nav_targets.clear()
    ps._settled = False
    assert ps.unlock_by_operator("111111") is False
    assert fake_mw.payment_verified is False
    assert ps.unlock_by_operator("654321") is True
    assert fake_mw.payment_verified is True
    assert nav_targets[-1] == "frame"


def test_mobile_gallery_serves_animated_gif_and_html(test_db, tmp_path, monkeypatch):
    from qr_engine import security as qr_security

    store = DeliveryStore(db_path=tmp_path / "delivery.db")
    qr = QRManager(store=store)
    monkeypatch.setattr(delivery_api, "_store", store)
    monkeypatch.setattr(delivery_api, "_qr", qr)
    delivery_api.reset_rate_limiter()

    strip_path = _make_sample_png(tmp_path / "strip.png", (240, 220, 255))
    shot_path = _make_sample_png(tmp_path / "shot_1.png", (180, 220, 250))
    gif_path = create_boomerang_gif([strip_path, shot_path], tmp_path / "boomerang.gif")

    g = qr.create_gallery(
        session_id="S-GIF-TEST",
        creator_id="tester",
        title="Studio Session",
        photo_paths=[str(strip_path), str(gif_path), str(shot_path)],
        days_to_expire=7,
        is_public=False,
    )
    token = qr_security.issue_token(g.gallery_id)

    with TestClient(app) as client:
        # Preview of GIF stays animated image/gif (never flattened to JPEG)
        r_gif = client.get(f"/api/gallery/{g.gallery_id}/download/1?variant=preview&token={token}")
        assert r_gif.status_code == 200
        assert r_gif.headers["content-type"].startswith("image/gif")
        assert r_gif.content[:6] in (b"GIF87a", b"GIF89a")

        # Mobile HTML includes Photo Strip hero, Boomerang GIF card, HD photo & ZIP download
        r_html = client.get(f"/g/{g.gallery_id}?token={token}")
        assert r_html.status_code == 200
        assert "BOOMERANG GIF" in r_html.text
        assert "PHOTO STRIP HD" in r_html.text
        assert "Simpan Boomerang GIF" in r_html.text
        assert "download-all" in r_html.text


def test_creative_frame_upload_and_public_packages(test_db, tmp_path, monkeypatch):
    from app_core.config import Config

    monkeypatch.setattr(Config, "data_dir", property(lambda _self: tmp_path))

    with TestClient(app) as client:
        admin_headers = _login_admin(client)

        # Valid PNG upload succeeds and writes file under data_dir/assets/frames/
        res = client.post(
            "/api/creative/frames/upload",
            headers=admin_headers,
            json={
                "name": "Wedding Gold Frame",
                "filename": "wedding_gold.png",
                "content_base64": f"data:image/png;base64,{_png_b64()}",
                "category": "wedding",
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["image_path"].startswith("frames/")
        saved_file = (tmp_path / "assets" / body["image_path"])
        assert saved_file.is_file()

        # Reject disallowed extension (.svg / .exe)
        bad_ext = client.post(
            "/api/creative/frames/upload",
            headers=admin_headers,
            json={
                "name": "Bad Ext",
                "filename": "evil.svg",
                "content_base64": base64.b64encode(b"<svg/>").decode("ascii"),
            },
        )
        assert bad_ext.status_code == 400

        # Reject corrupt non-image bytes with .png extension
        corrupt = client.post(
            "/api/creative/frames/upload",
            headers=admin_headers,
            json={
                "name": "Corrupt",
                "filename": "fake.png",
                "content_base64": base64.b64encode(b"not-a-real-png-file").decode("ascii"),
            },
        )
        assert corrupt.status_code == 400

        # Public packages endpoint returns enabled packages without requiring admin auth
        created_pkg = client.post(
            "/api/packages",
            headers=admin_headers,
            json={
                "name": "Wedding Special",
                "description": "4 Pose + Boomerang GIF",
                "photo_count": 4,
                "price": 45000,
                "retake_limit": 3,
                "is_enabled": True,
            },
        )
        assert created_pkg.status_code == 200, created_pkg.text

        pub = client.get("/api/public/packages")
        assert pub.status_code == 200
        names = [p["name"] for p in pub.json()]
        assert "Wedding Special" in names


def test_architecture_boundaries_remain_zero():
    src_root = Path(__file__).resolve().parents[1] / "src"
    assert check_boundaries(src_root) == []
