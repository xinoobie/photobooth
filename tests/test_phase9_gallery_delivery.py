"""Phase 9 tests: Opaque signed URLs, expiry/authz, original vs preview delivery, cycle closure."""

from __future__ import annotations

import hashlib
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image
from starlette.testclient import TestClient

from api import delivery as delivery_api
from api.main import app
from app_core.boundaries import FORBIDDEN_PACKAGE_EDGES, check_boundaries
from qr_engine import QRManager, security as qr_security
from qr_engine.store import DeliveryStore

SRC_ROOT = Path(__file__).resolve().parent.parent / "src"


class TestDomainCycleClosure:
    def test_qr_engine_to_storage_engine_edge_forbidden_and_clean(self):
        assert ("qr_engine", "storage_engine") in FORBIDDEN_PACKAGE_EDGES
        assert check_boundaries(SRC_ROOT) == []


class TestOpaqueSignedGalleryAndVariants:
    def test_signed_links_opaque_and_original_vs_preview_differentiated(
        self, tmp_path: Path, monkeypatch
    ):
        store = DeliveryStore(db_path=str(tmp_path / "delivery_p9.db"))
        qr = QRManager(store=store)
        monkeypatch.setattr(delivery_api, "_store", store)
        monkeypatch.setattr(delivery_api, "_qr", qr)

        # Store high-res photo under a non-ASCII path to verify Windows Unicode safety.
        non_ascii_dir = tmp_path / "foto_pelanggan_日本語_é"
        non_ascii_dir.mkdir(parents=True, exist_ok=True)
        photo_path = non_ascii_dir / "studio_shot.png"
        Image.new("RGB", (1600, 1200), (80, 140, 210)).save(photo_path, format="PNG")
        orig_sha = hashlib.sha256(photo_path.read_bytes()).hexdigest()

        gal = qr.create_gallery(
            session_id="S-P9-1",
            creator_id="1",
            title="Phase 9 Gallery",
            photo_paths=[str(photo_path)],
            days_to_expire=7,
            password="booth-secret-pin",
        )

        # Opaque URL checks: zero filesystem paths or drive letters
        base_link = qr.generate_gallery_url("S-P9-1")
        signed_link = qr.generate_signed_gallery_url(gal.gallery_id)
        for url in (base_link, signed_link):
            assert str(tmp_path) not in url
            assert "foto_pelanggan" not in url
            assert ":\\" not in url
        assert f"/api/gallery/{gal.gallery_id}/photos?token=" in signed_link

        with TestClient(app) as client:
            # Unauthorized access without token denied
            assert client.get(f"/api/gallery/{gal.gallery_id}/photos").status_code == 401
            assert client.get(f"/api/gallery/{gal.gallery_id}/download/0").status_code == 401

            # Forged token and cross-gallery token denied
            other_token = qr_security.issue_token("GAL-OTHER")
            assert (
                client.get(
                    f"/api/gallery/{gal.gallery_id}/photos?token={other_token}"
                ).status_code
                == 401
            )

            # Wrong password denied; valid password issues signed token
            assert (
                client.post(
                    f"/api/gallery/{gal.gallery_id}/unlock", json={"password": "wrong"}
                ).status_code
                == 401
            )
            unlock = client.post(
                f"/api/gallery/{gal.gallery_id}/unlock",
                json={"password": "booth-secret-pin"},
            )
            assert unlock.status_code == 200
            token = unlock.json()["token"]

            # Photo listing exposes opaque original_url and preview_url (no fs paths)
            listing = client.get(
                f"/api/gallery/{gal.gallery_id}/photos?token={token}"
            )
            assert listing.status_code == 200
            photo_item = listing.json()["photos"][0]
            assert "variant=original" in photo_item["original_url"]
            assert "variant=preview" in photo_item["preview_url"]
            assert str(tmp_path) not in photo_item["original_url"]
            assert str(tmp_path) not in photo_item["preview_url"]

            # Original download: full 1600x1200 + X-Delivery-Variant: original
            orig_resp = client.get(
                f"/api/gallery/{gal.gallery_id}/download/0?variant=original&token={token}"
            )
            assert orig_resp.status_code == 200
            assert orig_resp.headers.get("X-Delivery-Variant") == "original"
            with Image.open(io.BytesIO(orig_resp.content)) as orig_img:
                assert orig_img.size == (1600, 1200)

            # Preview download: downscaled <=640 + X-Delivery-Variant: preview
            prev_resp = client.get(
                f"/api/gallery/{gal.gallery_id}/download/0?variant=preview&token={token}"
            )
            assert prev_resp.status_code == 200
            assert prev_resp.headers.get("X-Delivery-Variant") == "preview"
            with Image.open(io.BytesIO(prev_resp.content)) as prev_img:
                assert max(prev_img.size) <= 640
                assert prev_img.size[0] < 1600

            # Invalid variant rejected
            assert (
                client.get(
                    f"/api/gallery/{gal.gallery_id}/download/0?variant=raw&token={token}"
                ).status_code
                == 422
            )

            # Original file on disk remained byte-for-byte untouched
            assert hashlib.sha256(photo_path.read_bytes()).hexdigest() == orig_sha

            # Expired gallery denied with 410
            gal.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            qr._persist(gal)
            assert (
                client.get(
                    f"/api/gallery/{gal.gallery_id}/download/0?token={token}"
                ).status_code
                == 410
            )
            assert (
                client.post(
                    f"/api/gallery/{gal.gallery_id}/unlock",
                    json={"password": "booth-secret-pin"},
                ).status_code
                == 410
            )
