"""Animated Boomerang / Slideshow GIF generator for customer digital delivery.

Turns a session's captured poses into a crisp, lightweight animated GIF
(forward + reverse bounce when ``boomerang=True``) suitable for Instagram
Stories, WhatsApp Status, and TikTok sharing.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageOps

from app_core.logging_config import get_logger

logger = get_logger("xinoobie.image_processing_engine.gif_maker")


def _load_normalized_frame(path: Path, target_size: tuple[int, int]) -> Image.Image:
    """Open an image, apply EXIF orientation, center-crop/fit to *target_size*, RGB."""
    with Image.open(path) as raw:
        oriented = ImageOps.exif_transpose(raw)
        rgb = oriented.convert("RGB")
        return ImageOps.fit(rgb, target_size, method=Image.LANCZOS)


def create_boomerang_gif(
    photo_paths: Sequence[str | Path],
    output_path: str | Path,
    *,
    max_size: tuple[int, int] = (720, 960),
    duration_ms: int = 360,
    boomerang: bool = True,
) -> Path:
    """Create a looping animated GIF from *photo_paths* and save atomically.

    Args:
        photo_paths: Ordered list of image file paths (at least 1 existing image).
        output_path: Destination ``.gif`` path.
        max_size: Maximum ``(width, height)`` canvas; all frames are fitted uniformly.
        duration_ms: Delay per frame in milliseconds.
        boomerang: When ``True`` and 3+ frames exist, appends reversed interior
            frames (``[0, 1, 2, 3, 2, 1]``) for a seamless bounce loop.

    Returns:
        Resolved destination :class:`Path`.
    """
    valid_paths = [Path(p) for p in photo_paths if p and Path(p).is_file()]
    if not valid_paths:
        raise ValueError("create_boomerang_gif requires at least one existing image file")

    # Derive a consistent target size preserving the first photo's orientation
    # while staying within max_size.
    with Image.open(valid_paths[0]) as first_raw:
        first_oriented = ImageOps.exif_transpose(first_raw)
        fw, fh = first_oriented.size
    max_w, max_h = max(64, int(max_size[0])), max(64, int(max_size[1]))
    scale = min(max_w / max(1, fw), max_h / max(1, fh), 1.0)
    target_w = max(64, int(round(fw * scale)))
    target_h = max(64, int(round(fh * scale)))
    target_size = (target_w, target_h)

    frames = [_load_normalized_frame(p, target_size) for p in valid_paths]

    if boomerang and len(frames) >= 3:
        sequence: list[Image.Image] = list(frames) + list(reversed(frames[1:-1]))
    else:
        sequence = list(frames)

    # Quantize frames with adaptive palette for clean skin tones & small file size.
    paletted = [
        frame.convert("P", palette=Image.ADAPTIVE, colors=256)
        for frame in sequence
    ]

    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")

    frame_delay = max(60, int(duration_ms))
    try:
        paletted[0].save(
            tmp,
            format="GIF",
            save_all=True,
            append_images=paletted[1:],
            duration=frame_delay,
            loop=0,
            optimize=True,
            disposal=2,
        )
        os.replace(tmp, dest)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise

    logger.info(
        "Generated boomerang GIF (%d frames, %dx%d) at %s",
        len(paletted),
        target_w,
        target_h,
        dest,
    )
    return dest
