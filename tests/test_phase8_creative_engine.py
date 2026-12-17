"""Phase 8 tests: Original immutability, preview==output parity, CPU fallback, creative API."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import time
from pathlib import Path
from typing import AsyncIterator

import numpy as np
import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import TestClient

from api.audit import _session as audit_session
from api.auth import _session as auth_session, seed_auth
from api.creative import _session as creative_session
from api.main import _session as main_session, app
from app_core import security
from database.database import Database
from image_processing_engine import (
    EditSpec,
    ImageBackend,
    ImageProcessingPipeline,
    PhotoEditor,
)


def _sample_image(width: int = 240, height: int = 180) -> Image.Image:
    y, x = np.mgrid[0:height, 0:width]
    r = np.clip((x * 255) // max(1, width - 1), 0, 255).astype(np.uint8)
    g = np.clip((y * 255) // max(1, height - 1), 0, 255).astype(np.uint8)
    b = np.full((height, width), 135, dtype=np.uint8)
    return Image.fromarray(np.stack([r, g, b], axis=-1), mode="RGB")


class _UnavailableGPU(ImageBackend):
    name = "gpu"

    def is_available(self) -> bool:
        return False

    def apply_spec(self, image: Image.Image, spec: EditSpec) -> Image.Image:
        raise AssertionError("Unavailable GPU backend must never be invoked")


class TestImageProcessingPipeline:
    def test_originals_remain_byte_for_byte_unchanged_and_overwrite_rejected(
        self, tmp_path: Path
    ):
        orig_path = tmp_path / "original.png"
        img = _sample_image()
        img.save(orig_path, format="PNG")
        before_sha = hashlib.sha256(orig_path.read_bytes()).hexdigest()
        in_memory_before = img.tobytes()

        pipe = ImageProcessingPipeline(prefer_gpu=False)
        spec = EditSpec(
            filter_name="Soft Flash Beauty",
            filter_intensity=75.0,
            brightness=1.05,
            contrast=1.08,
            color_temp=15,
            overlays=({"type": "text", "text": "XINOOBIE", "x": 0.5, "y": 0.85},),
        )

        # In-place overwrite must be refused
        with pytest.raises(ValueError, match="immutable"):
            pipe.render_final(orig_path, orig_path, spec)

        out_path = tmp_path / "processed" / "final.png"
        saved = pipe.render_final(orig_path, out_path, spec)
        assert saved.exists()

        # Original file hash untouched
        assert hashlib.sha256(orig_path.read_bytes()).hexdigest() == before_sha

        # Preview does not mutate caller's PIL image
        preview = pipe.render_preview(img, spec)
        assert img.tobytes() == in_memory_before
        assert preview.size == img.size

    def test_preview_and_final_produce_identical_pixels(self, tmp_path: Path):
        orig_path = tmp_path / "src.png"
        img = _sample_image(200, 160)
        img.save(orig_path, format="PNG")

        pipe = ImageProcessingPipeline()
        spec = EditSpec(
            filter_name="Soft Flash Beauty",
            filter_intensity=60.0,
            brightness=1.03,
            contrast=1.05,
            saturation=1.04,
            color_temp=10,
            overlays=(
                {"type": "sticker", "name": "star", "x": 0.2, "y": 0.2, "scale": 0.15},
                {"type": "text", "text": "SEOUL", "x": 0.5, "y": 0.9},
            ),
        )
        preview = pipe.render_preview(img, spec)
        out_path = pipe.render_final(orig_path, tmp_path / "final.png", spec)
        with Image.open(out_path) as final_img:
            assert np.array_equal(np.asarray(preview), np.asarray(final_img.convert("RGB")))

    def test_cpu_fallback_when_gpu_unavailable(self):
        pipe = ImageProcessingPipeline(prefer_gpu=True, gpu_backend=_UnavailableGPU())
        assert pipe.backend_name == "cpu"
        img = _sample_image(120, 90)
        out = pipe.render_preview(img, EditSpec(filter_name="Warm", filter_intensity=0.5))
        assert out.size == (120, 90)

    def test_intensity_and_color_temp_are_non_destructive(self):
        editor = PhotoEditor()
        img = _sample_image(120, 90)
        orig_arr = np.asarray(img)

        # intensity=0 matches original pixels; intensity=0.5 is blended; intensity=1.0 is full
        zero = np.asarray(editor.apply_filter(img, "Warm", intensity=0.0))
        half = np.asarray(editor.apply_filter(img, "Warm", intensity=0.5))
        full = np.asarray(editor.apply_filter(img, "Warm", intensity=1.0))
        assert np.array_equal(zero, orig_arr)
        assert not np.array_equal(full, orig_arr)
        assert np.mean(np.abs(half.astype(float) - orig_arr.astype(float))) < np.mean(
            np.abs(full.astype(float) - orig_arr.astype(float))
        )

        # Verify fixed PhotoEditor.apply_edits with non-zero color_temp
        warmed = editor.apply_edits(img, color_temp=25)
        assert warmed.size == img.size
        assert np.array_equal(np.asarray(img), orig_arr)


@pytest.fixture()
def creative_client(tmp_path: Path):
    db_path = tmp_path / "phase8.db"
    db = Database(db_path)
    loop = asyncio.get_event_loop()
    loop.run_until_complete(db.init_db(create_tables=True))

    async def _seed():
        async with db.session_factory() as sess:
            await seed_auth(sess)

    loop.run_until_complete(_seed())
    security.clear_revoked_tokens()

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with db.session_factory() as sess:
            yield sess

    overrides = (main_session, auth_session, audit_session, creative_session)
    for dep in overrides:
        app.dependency_overrides[dep] = _override_session

    try:
        with TestClient(app) as client:
            yield client
    finally:
        for dep in overrides:
            app.dependency_overrides.pop(dep, None)
        security.clear_revoked_tokens()
        loop.run_until_complete(db.close())
        gc.collect()
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{db_path}{suffix}")
            for _ in range(10):
                try:
                    p.unlink(missing_ok=True)
                    break
                except PermissionError:
                    time.sleep(0.1)


class TestCreativeAssetsAPI:
    def test_creative_operator_rbac_validation_and_audit(self, creative_client):
        admin_tok = creative_client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin123"}
        ).json()["token"]
        admin_h = {"Authorization": f"Bearer {admin_tok}"}

        # Create creative_operator and staff accounts
        assert (
            creative_client.post(
                "/api/users",
                json={"username": "creator", "password": "pass1234", "role": "creative_operator"},
                headers=admin_h,
            ).status_code
            == 200
        )
        assert (
            creative_client.post(
                "/api/users",
                json={"username": "helper", "password": "pass1234", "role": "staff"},
                headers=admin_h,
            ).status_code
            == 200
        )

        cr_tok = creative_client.post(
            "/api/auth/login", json={"username": "creator", "password": "pass1234"}
        ).json()["token"]
        st_tok = creative_client.post(
            "/api/auth/login", json={"username": "helper", "password": "pass1234"}
        ).json()["token"]
        cr_h = {"Authorization": f"Bearer {cr_tok}"}
        st_h = {"Authorization": f"Bearer {st_tok}"}

        # Path traversal & bad extension rejected
        assert (
            creative_client.post(
                "/api/creative/frames",
                json={"name": "Bad", "image_path": "../secret.png"},
                headers=cr_h,
            ).status_code
            == 400
        )
        assert (
            creative_client.post(
                "/api/creative/frames",
                json={"name": "BadExt", "image_path": "frames/evil.exe"},
                headers=cr_h,
            ).status_code
            == 400
        )

        # Creative operator can create frame, filter, and layout
        fr = creative_client.post(
            "/api/creative/frames",
            json={"name": "Korean Pastel", "image_path": "frames/pastel.png"},
            headers=cr_h,
        )
        assert fr.status_code == 200, fr.text
        fid = fr.json()["id"]
        assert (
            creative_client.put(
                f"/api/creative/frames/{fid}",
                json={"name": "Korean Pastel v2"},
                headers=cr_h,
            ).status_code
            == 200
        )
        assert (
            creative_client.post(
                "/api/creative/filters",
                json={"name": "Soft Flash", "key": "soft_flash_beauty"},
                headers=cr_h,
            ).status_code
            == 200
        )
        assert (
            creative_client.post(
                "/api/creative/layouts",
                json={"name": "2x6 Strip", "type": "strip", "width": 600, "height": 1800, "photo_count": 4},
                headers=cr_h,
            ).status_code
            == 200
        )

        # Staff can read creative assets but cannot mutate them
        assert creative_client.get("/api/creative/frames", headers=st_h).status_code == 200
        assert (
            creative_client.post(
                "/api/creative/frames",
                json={"name": "Denied", "image_path": "frames/x.png"},
                headers=st_h,
            ).status_code
            == 403
        )

        # Audit logs captured creative mutations
        logs = creative_client.get("/api/audit-logs?limit=50", headers=admin_h).json()
        actions = {e["action"] for e in logs}
        assert {"creative.frame_created", "creative.frame_updated", "creative.filter_created", "creative.layout_created"}.issubset(actions)
