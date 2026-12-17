"""Master Project Prompt compliance tests (§6, §8, §9, §10, §18)."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from starlette.testclient import TestClient

from api import delivery as delivery_api
from api import payment as payment_api
from api.main import app
from app_core.boundaries import TRACKED_LEGACY_EXCEPTIONS, check_boundaries
from image_processing_engine import EditSpec, ImageProcessingPipeline
from image_processing_engine.filters import FILTER_REGISTRY, REQUIRED_MASTER_FILTERS
from payment_engine.providers import (
    MidtransQrisProvider,
    ProviderNotConfiguredError,
    SimulationNotAllowedError,
    resolve_active_provider,
)
from qr_engine import QRManager
from qr_engine.store import DeliveryStore

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = PROJECT_ROOT / "src"
DOCS_ROOT = PROJECT_ROOT / "docs"


def _portrait_like_image(width: int = 160, height: int = 160) -> Image.Image:
    """Synthetic portrait-like RGB image containing skin tones, highlights, and edges."""
    y, x = np.mgrid[0:height, 0:width]
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    # Background gradient
    arr[..., 0] = np.clip((x * 180) // width + 30, 0, 255)
    arr[..., 1] = np.clip((y * 160) // height + 20, 0, 255)
    arr[..., 2] = 110
    # Warm skin-tone center region (matches YCrCb skin mask)
    cy, cx = height // 2, width // 2
    dist2 = (x - cx) ** 2 + (y - cy) ** 2
    face = dist2 < (min(width, height) // 3) ** 2
    arr[face, 0] = 215
    arr[face, 1] = 168
    arr[face, 2] = 142
    # Add fine texture/noise inside skin so bilateral smoothing changes pixels measurably
    rng = np.random.default_rng(42)
    noise = rng.integers(-18, 19, size=(height, width, 3))
    arr = np.clip(arr.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _login_admin(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


class TestSection6TwelveAlgorithmicFilters:
    def test_all_twelve_required_filters_exist_transform_pixels_and_preserve_original(self):
        assert len(REQUIRED_MASTER_FILTERS) == 12
        src = _portrait_like_image()
        src_bytes = src.tobytes()
        src_arr = np.asarray(src, dtype=np.int16)

        pipe = ImageProcessingPipeline(prefer_gpu=False)
        outputs: dict[str, bytes] = {}

        for name in REQUIRED_MASTER_FILTERS:
            assert name in FILTER_REGISTRY, f"Missing required filter: {name}"
            spec = EditSpec(filter_name=name, filter_intensity=1.0)
            rendered = pipe.render_preview(src, spec)
            assert rendered.size == src.size
            assert src.tobytes() == src_bytes, "Original image was mutated!"

            diff = np.abs(np.asarray(rendered, dtype=np.int16) - src_arr).mean()
            assert diff > 0.5, f"Filter '{name}' appears to be a no-op (mean diff={diff:.3f})"
            outputs[name] = rendered.tobytes()

        # All 12 filters must produce distinct visual transformations (no duplicate aliases)
        assert len(set(outputs.values())) == 12

    def test_before_after_split_preview_combines_original_left_and_edited_right(self):
        src = _portrait_like_image()
        pipe = ImageProcessingPipeline(prefer_gpu=False)
        spec = EditSpec(filter_name="Cool Tone", filter_intensity=1.0)
        edited = pipe.render_preview(src, spec)
        split = pipe.render_before_after(src, spec, split=0.5)

        src_np = np.asarray(src)
        edit_np = np.asarray(edited)
        split_np = np.asarray(split)
        mid = src.width // 2

        assert np.array_equal(split_np[:, :mid], src_np[:, :mid])
        assert np.array_equal(split_np[:, mid:], edit_np[:, mid:])


class TestSection8Pid2SingleActiveProvider:
    def test_single_provider_enforced_with_no_silent_fallback(self, monkeypatch):
        monkeypatch.delenv("MIDTRANS_SERVER_KEY", raising=False)
        monkeypatch.delenv("XENDIT_API_KEY", raising=False)
        monkeypatch.setenv("PAYMENT_TEST_MODE", "1")
        monkeypatch.setenv("APP_ENV", "development")

        # Asking for midtrans when unconfigured MUST fail closed, never fall back to simulation
        with pytest.raises(ProviderNotConfiguredError):
            resolve_active_provider("midtrans")

        # Production strictly blocks simulation even if PAYMENT_TEST_MODE=1
        monkeypatch.setenv("APP_ENV", "production")
        with pytest.raises(SimulationNotAllowedError):
            resolve_active_provider("simulation")

        # Configured midtrans works cleanly in production
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "Mid-server-prod-key")
        provider = resolve_active_provider("midtrans")
        assert isinstance(provider, MidtransQrisProvider)

    def test_admin_payment_config_api_enforces_pid2_and_hides_secrets(
        self, test_db: Path, monkeypatch
    ):
        monkeypatch.setenv("MIDTRANS_SERVER_KEY", "SB-Mid-server-super-secret-xyz")
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.setattr(
            payment_api, "_get_midtrans_provider", lambda: MidtransQrisProvider()
        )

        with TestClient(app) as client:
            headers = _login_admin(client)

            # GET never exposes raw server key
            r_get = client.get("/api/payment/config", headers=headers)
            assert r_get.status_code == 200, r_get.text
            assert "SB-Mid-server-super-secret-xyz" not in r_get.text
            assert r_get.json()["production_mode"] is True

            # Production rejects enabling simulation
            r_sim = client.put(
                "/api/payment/config",
                headers=headers,
                json={"active_provider": "simulation"},
            )
            assert r_sim.status_code == 400

            # Activating configured Midtrans succeeds and persists
            r_mid = client.put(
                "/api/payment/config",
                headers=headers,
                json={"active_provider": "midtrans"},
            )
            assert r_mid.status_code == 200, r_mid.text
            assert r_mid.json()["active_provider"] == "midtrans"


class TestSection9CustomerGalleryEnhancements:
    def test_share_code_download_all_zip_mobile_html_and_rate_limit(
        self, tmp_path: Path, monkeypatch
    ):
        store = DeliveryStore(db_path=str(tmp_path / "delivery_s9.db"))
        qr = QRManager(store=store)
        monkeypatch.setattr(delivery_api, "_store", store)
        monkeypatch.setattr(delivery_api, "_qr", qr)
        delivery_api.reset_rate_limiter()
        monkeypatch.setenv("GALLERY_RATE_LIMIT_MAX", "50")

        p1 = tmp_path / "shot1.png"
        p2 = tmp_path / "shot2.png"
        _portrait_like_image(80, 80).save(p1, format="PNG")
        _portrait_like_image(80, 80).save(p2, format="PNG")

        gal = qr.create_gallery(
            session_id="S-S9-1",
            creator_id="1",
            title="Wedding <Script> Booth",
            photo_paths=[str(p1), str(p2)],
            days_to_expire=7,
            password="pin-999",
        )
        assert len(gal.share_code) == 6
        assert gal.share_code.isalnum()

        with TestClient(app) as client:
            # Share code lookup works
            by_code = client.get(f"/api/gallery/code/{gal.share_code}")
            assert by_code.status_code == 200, by_code.text
            assert by_code.json()["gallery_id"] == gal.gallery_id
            assert by_code.json()["share_code"] == gal.share_code

            # Unauthorized download-all denied
            assert client.get(f"/api/gallery/{gal.gallery_id}/download-all").status_code == 401

            # Unlock -> download-all ZIP returns both photos cleanly
            token = client.post(
                f"/api/gallery/{gal.gallery_id}/unlock",
                json={"password": "pin-999"},
            ).json()["token"]
            dl_zip = client.get(
                f"/api/gallery/{gal.gallery_id}/download-all?token={token}"
            )
            assert dl_zip.status_code == 200
            assert dl_zip.headers["content-type"] == "application/zip"
            with zipfile.ZipFile(io.BytesIO(dl_zip.content)) as zf:
                assert sorted(zf.namelist()) == ["photo_01.png", "photo_02.png"]

            # Mobile HTML gallery renders cleanly with XSS escaping & download-all button
            page = client.get(f"/g/code/{gal.share_code}?token={token}")
            assert page.status_code == 200
            assert "text/html" in page.headers["content-type"]
            assert "<Script>" not in page.text
            assert "&lt;Script&gt;" in page.text
            assert f"/api/gallery/{gal.gallery_id}/download-all" in page.text

            # Rate limiting triggers 429 when burst exceeds configured limit
            delivery_api.reset_rate_limiter()
            monkeypatch.setenv("GALLERY_RATE_LIMIT_MAX", "3")
            for _ in range(3):
                assert client.get(f"/api/gallery/{gal.gallery_id}").status_code == 200
            assert client.get(f"/api/gallery/{gal.gallery_id}").status_code == 429
            delivery_api.reset_rate_limiter()


class TestSection10And18AdminCatalogAndMandatoryDocs:
    def test_creative_filter_catalog_endpoint_and_mandatory_docs_exist(self, test_db: Path):
        with TestClient(app) as client:
            headers = _login_admin(client)
            r = client.get("/api/creative/filters/catalog", headers=headers)
            assert r.status_code == 200, r.text
            names = {item["name"] for item in r.json()}
            for required in REQUIRED_MASTER_FILTERS:
                assert required in names

        # All 5 mandatory §18 documents exist and are populated
        for doc_name in (
            "PROJECT_STATUS.md",
            "ARCHITECTURE.md",
            "SECURITY.md",
            "TEST_REPORT.md",
            "DECISIONS.md",
        ):
            doc_path = DOCS_ROOT / doc_name
            assert doc_path.exists(), f"Missing mandatory document: {doc_name}"
            assert len(doc_path.read_text(encoding="utf-8").strip()) > 200

        # Zero boundary violations maintained
        assert TRACKED_LEGACY_EXCEPTIONS == frozenset()
        assert check_boundaries(SRC_ROOT) == []
