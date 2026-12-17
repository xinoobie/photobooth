"""Canonical non-destructive image processing pipeline with CPU fallback (Phase 8).

Guarantees:
1. Original capture files are strictly immutable (never overwritten in place).
2. Preview and final rendering execute the exact same ``apply_spec()`` pipeline.
3. Optional GPU acceleration is isolated behind ``ImageBackend`` and always
   falls back cleanly to ``CPUImageBackend``.
4. Intensity and overlay operations are non-destructive and reproducible.
"""

from __future__ import annotations

import io
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from PIL import Image

from app_core.logging_config import get_logger
from app_core.utils import atomic_save, ensure_dir
from .editor import PhotoEditor
from .overlays import apply_overlays

logger = get_logger("xinoobie.image_processing_engine.pipeline")


@dataclass(frozen=True)
class EditSpec:
    """Immutable, serializable description of non-destructive photo edits."""

    filter_name: str = "Normal"
    filter_intensity: Optional[float] = None
    brightness: float = 1.0
    contrast: float = 1.0
    saturation: float = 1.0
    color_temp: int = 0
    overlays: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    max_width: int = 1920


class ImageBackend(ABC):
    """Pluggable image-processing execution backend (CPU default, optional GPU)."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        pass

    @abstractmethod
    def apply_spec(self, image: Image.Image, spec: EditSpec) -> Image.Image:
        """Return a newly processed copy of ``image`` without mutating the input."""


class CPUImageBackend(ImageBackend):
    """Canonical deterministic CPU backend shared by preview and final export."""

    name = "cpu"

    def __init__(self) -> None:
        self._editor = PhotoEditor()

    def is_available(self) -> bool:
        return True

    def apply_spec(self, image: Image.Image, spec: EditSpec) -> Image.Image:
        # Always work on an isolated RGB copy so caller image is never mutated.
        img = image.convert("RGB").copy()
        if spec.max_width > 0 and img.width > spec.max_width:
            new_h = max(1, int(img.height * spec.max_width / img.width))
            img = img.resize((spec.max_width, new_h), Image.LANCZOS)
        img = self._editor.apply_filter(
            img, spec.filter_name, intensity=spec.filter_intensity
        )
        img = self._editor.apply_edits(
            img,
            brightness=spec.brightness,
            contrast=spec.contrast,
            saturation=spec.saturation,
            color_temp=spec.color_temp,
        )
        if spec.overlays:
            img = apply_overlays(img, list(spec.overlays))
        return img.convert("RGB")


class OptionalGPUBackend(ImageBackend):
    """Optional GPU backend placeholder that gracefully reports unavailable."""

    name = "gpu"

    def is_available(self) -> bool:
        try:
            import cv2

            cuda = getattr(cv2, "cuda", None)
            return bool(cuda is not None and cuda.getCudaEnabledDeviceCount() > 0)
        except Exception:
            return False

    def apply_spec(self, image: Image.Image, spec: EditSpec) -> Image.Image:
        # Delegate to canonical CPU path until GPU kernels have parity verification.
        return CPUImageBackend().apply_spec(image, spec)


class ImageProcessingPipeline:
    """Shared preview and final renderer with guaranteed CPU fallback."""

    def __init__(
        self,
        *,
        prefer_gpu: bool = False,
        gpu_backend: Optional[ImageBackend] = None,
        cpu_backend: Optional[ImageBackend] = None,
    ) -> None:
        self._cpu = cpu_backend or CPUImageBackend()
        self._gpu = gpu_backend or OptionalGPUBackend()
        if prefer_gpu and self._gpu.is_available():
            self._active: ImageBackend = self._gpu
        else:
            if prefer_gpu:
                logger.info("GPU backend unavailable; falling back to CPU backend")
            self._active = self._cpu

    @property
    def backend_name(self) -> str:
        return self._active.name

    def render_preview(self, image: Image.Image, spec: EditSpec) -> Image.Image:
        """Render a non-destructive preview using the canonical pipeline."""
        return self._active.apply_spec(image, spec)

    def render_before_after(
        self,
        image: Image.Image,
        spec: EditSpec,
        *,
        split: float = 0.5,
    ) -> Image.Image:
        """Return a side-by-side split image (left=original, right=edited) for before/after preview."""
        clamped = max(0.0, min(1.0, float(split)))
        after = self.render_preview(image, spec)
        before = image.convert("RGB").resize(after.size, Image.LANCZOS)
        w, h = after.size
        cut = int(round(w * clamped))
        combined = after.copy()
        if cut > 0:
            combined.paste(before.crop((0, 0, cut, h)), (0, 0))
        return combined

    def render_final(
        self,
        source_path: str | Path,
        output_path: str | Path,
        spec: EditSpec,
        *,
        quality: int = 95,
    ) -> Path:
        """Render ``source_path`` to a distinct ``output_path`` atomically.

        Refuses to overwrite ``source_path`` so original photos stay immutable.
        """
        src = Path(source_path).resolve()
        dst = Path(output_path).resolve()
        if src == dst:
            raise ValueError(
                "Output path must differ from original source_path (originals are immutable)"
            )
        if not src.exists():
            raise FileNotFoundError(f"Original photo not found: {src}")

        with Image.open(src) as opened:
            rendered = self._active.apply_spec(opened, spec)

        ensure_dir(dst.parent)
        buf = io.BytesIO()
        ext = dst.suffix.lower()
        fmt = "JPEG" if ext in (".jpg", ".jpeg") else "PNG"
        save_kwargs = {"quality": int(quality)} if fmt == "JPEG" else {}
        rendered.save(buf, format=fmt, **save_kwargs)
        return atomic_save(dst, buf.getvalue())


__all__ = [
    "CPUImageBackend",
    "EditSpec",
    "ImageBackend",
    "ImageProcessingPipeline",
    "OptionalGPUBackend",
]
