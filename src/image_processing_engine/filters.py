"""Image filters for the photo engine (Master Prompt §6).

Every filter is a pure, non-destructive function: ``(PIL Image) -> (PIL Image)``
backed by real OpenCV/NumPy/Pillow image-processing algorithms (never label-only
stubs). Names are human-facing so the customer UI, Admin Filter Management, and
the engine always stay synchronized.
"""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

from .beauty import (
    _barrel_remap,
    _clahe_contrast,
    _radial_mask,
    _s_curve,
    _skin_mask,
    soft_flash_beauty,
)

__all__ = [
    "FILTER_REGISTRY",
    "REQUIRED_MASTER_FILTERS",
    "identity",
    "warm",
    "black_white",
    "film",
    "cool",
    "soft",
    "soft_flash_beauty",
    "natural_skin",
    "smooth_skin",
    "flawless_skin",
    "soft_glow",
    "bright_portrait",
    "high_contrast",
    "warm_tone",
    "cool_tone",
    "soft_shadow",
    "flash_effect",
    "makeup_enhancement",
    "wide_angle_effect",
]


def _to_rgb_np(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"), dtype=np.uint8)


def _from_rgb_np(arr: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGB")


def identity(img: Image.Image) -> Image.Image:
    """No filter - passthrough."""
    return img.copy()


def warm(img: Image.Image) -> Image.Image:
    """Warm tone: bump red, drop blue."""
    r, g, b = img.convert("RGB").split()
    r = r.point(lambda p: min(255, int(p * 1.10)))
    b = b.point(lambda p: max(0, int(p * 0.90)))
    return Image.merge("RGB", (r, g, b))


def black_white(img: Image.Image) -> Image.Image:
    return img.convert("L").convert("RGB")


def film(img: Image.Image) -> Image.Image:
    """Slight vignette: soft blur + gentle brightening."""
    return ImageEnhance.Brightness(
        img.convert("RGB").filter(ImageFilter.GaussianBlur(2))
    ).enhance(1.05)


def cool(img: Image.Image) -> Image.Image:
    """Cool tone: boost blue, drop red."""
    r, g, b = img.convert("RGB").split()
    r = r.point(lambda p: max(0, int(p * 0.90)))
    b = b.point(lambda p: min(255, int(p * 1.12)))
    return Image.merge("RGB", (r, g, b))


def soft(img: Image.Image) -> Image.Image:
    """Soft-focus: 12% blend with a light Gaussian blur."""
    rgb = img.convert("RGB")
    blurred = rgb.filter(ImageFilter.GaussianBlur(3))
    return Image.blend(rgb, blurred, 0.12)


# ── Master Prompt §6: 12 real algorithmic studio filters ───────────────────

def natural_skin(img: Image.Image) -> Image.Image:
    """Subtle edge-preserving bilateral skin smoothing with natural texture."""
    rgb = _to_rgb_np(img)
    mask = _skin_mask(rgb)
    smooth = cv2.bilateralFilter(rgb, d=5, sigmaColor=35, sigmaSpace=35)
    out = rgb.astype(np.float32) * (1.0 - mask * 0.45) + smooth.astype(np.float32) * (mask * 0.45)
    out = out * np.array([1.015, 1.005, 0.99], dtype=np.float32)
    return _from_rgb_np(out)


def smooth_skin(img: Image.Image) -> Image.Image:
    """Balanced bilateral smoothing focused on skin regions + gentle clarity."""
    rgb = _to_rgb_np(img)
    mask = _skin_mask(rgb)
    smooth = cv2.bilateralFilter(rgb, d=9, sigmaColor=55, sigmaSpace=55)
    out = rgb.astype(np.float32) * (1.0 - mask * 0.72) + smooth.astype(np.float32) * (mask * 0.72)
    out = out * 1.03 + 2.0
    return _from_rgb_np(out)


def flawless_skin(img: Image.Image) -> Image.Image:
    """Dual-pass studio skin retouching with edge preservation and soft bloom."""
    rgb = _to_rgb_np(img)
    mask = _skin_mask(rgb)
    pass1 = cv2.bilateralFilter(rgb, d=9, sigmaColor=65, sigmaSpace=65)
    pass2 = cv2.bilateralFilter(pass1, d=7, sigmaColor=45, sigmaSpace=45)
    blended = rgb.astype(np.float32) * (1.0 - mask * 0.85) + pass2.astype(np.float32) * (mask * 0.85)
    glow = cv2.GaussianBlur(blended, (0, 0), 4.0)
    out = blended * 0.88 + glow * 0.12 + 3.0
    return _from_rgb_np(out)


def soft_glow(img: Image.Image) -> Image.Image:
    """Dreamy highlight bloom using screen-blended blurred bright regions."""
    rgb = _to_rgb_np(img).astype(np.float32)
    highlights = np.clip((rgb - 150.0) / 105.0, 0.0, 1.0) * 255.0
    bloom = cv2.GaussianBlur(highlights, (0, 0), 9.0)
    # Screen blend of bloom onto base image
    out = 255.0 - (255.0 - rgb) * (255.0 - bloom * 0.48) / 255.0
    return _from_rgb_np(out)


def bright_portrait(img: Image.Image) -> Image.Image:
    """Studio key-light lift on subject with crisp tonal clarity."""
    rgb = _to_rgb_np(img).astype(np.float32)
    h, w = rgb.shape[:2]
    key_light = _radial_mask(h, w, cx=0.5, cy=0.45, radius=0.85)
    # Gamma lift + radial studio fill
    lifted = np.power(np.clip(rgb / 255.0, 0.0, 1.0), 0.86) * 255.0
    out = lifted + key_light * 14.0
    return _from_rgb_np(out)


def high_contrast(img: Image.Image) -> Image.Image:
    """Editorial high contrast combining CLAHE local contrast and S-curve."""
    rgb = _to_rgb_np(img)
    local = _clahe_contrast(rgb, clip=2.4).astype(np.float32)
    curved = _s_curve(local, amount=0.32)
    return _from_rgb_np(curved)


def warm_tone(img: Image.Image) -> Image.Image:
    """Golden studio warmth with balanced highlight roll-off."""
    rgb = _to_rgb_np(img).astype(np.float32)
    gain = np.array([1.09, 1.02, 0.88], dtype=np.float32)
    out = rgb * gain + np.array([4.0, 1.0, -3.0], dtype=np.float32)
    return _from_rgb_np(out)


def cool_tone(img: Image.Image) -> Image.Image:
    """Editorial cool tone with clean cyan-blue highlights."""
    rgb = _to_rgb_np(img).astype(np.float32)
    gain = np.array([0.89, 1.01, 1.11], dtype=np.float32)
    out = rgb * gain + np.array([-3.0, 1.0, 5.0], dtype=np.float32)
    return _from_rgb_np(out)


def soft_shadow(img: Image.Image) -> Image.Image:
    """Matte shadow lift with subtle studio edge vignette."""
    rgb = _to_rgb_np(img).astype(np.float32)
    h, w = rgb.shape[:2]
    # Lift deep shadows smoothly while keeping highlights anchored
    lifted = 14.0 + rgb * (241.0 / 255.0)
    vig = 0.88 + 0.12 * _radial_mask(h, w, cx=0.5, cy=0.5, radius=0.9)
    return _from_rgb_np(lifted * vig)


def flash_effect(img: Image.Image) -> Image.Image:
    """Direct on-camera studio flash falloff with bright center & moody edges."""
    rgb = _to_rgb_np(img).astype(np.float32)
    h, w = rgb.shape[:2]
    flash = _radial_mask(h, w, cx=0.5, cy=0.42, radius=0.72)
    out = rgb * (0.76 + 0.42 * flash) + flash * 16.0
    out = _s_curve(np.clip(out, 0, 255), amount=0.18)
    return _from_rgb_np(out)


def makeup_enhancement(img: Image.Image) -> Image.Image:
    """Subtle rosy blush warmth + eye/lip micro-contrast sharpening."""
    rgb = _to_rgb_np(img)
    mask = _skin_mask(rgb)
    # Soft unsharp mask for eye/lip definition
    blur = cv2.GaussianBlur(rgb, (0, 0), 1.6)
    sharp = cv2.addWeighted(rgb, 1.25, blur, -0.25, 0)
    # Subtle warm-rose tone on skin midtones + slight saturation boost
    hsv = cv2.cvtColor(sharp, cv2.COLOR_RGB2HSV).astype(np.float32)
    hsv[..., 1] = np.clip(hsv[..., 1] * 1.12, 0, 255)
    vivid = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB).astype(np.float32)
    rose = vivid * np.array([1.05, 0.99, 1.01], dtype=np.float32)
    out = vivid * (1.0 - mask * 0.55) + rose * (mask * 0.55)
    return _from_rgb_np(out)


def wide_angle_effect(img: Image.Image) -> Image.Image:
    """Wide-angle perspective barrel remap preserving center portrait proportions."""
    rgb = _to_rgb_np(img)
    warped = _barrel_remap(rgb, strength=0.09)
    return _from_rgb_np(warped)


REQUIRED_MASTER_FILTERS: tuple[str, ...] = (
    "Natural Skin",
    "Smooth Skin",
    "Flawless Skin",
    "Soft Glow",
    "Bright Portrait",
    "High Contrast",
    "Warm Tone",
    "Cool Tone",
    "Soft Shadow",
    "Flash Effect",
    "Makeup Enhancement",
    "Wide Angle Effect",
)

# Human-facing filter name -> implementation. The UI (FilterScreen) and Admin
# Filter Management drive directly off this registry so engine & UI stay in sync.
FILTER_REGISTRY = {
    "Normal": identity,
    "Soft Flash Beauty": soft_flash_beauty,
    # 12 mandatory Master Prompt §6 filters
    "Natural Skin": natural_skin,
    "Smooth Skin": smooth_skin,
    "Flawless Skin": flawless_skin,
    "Soft Glow": soft_glow,
    "Bright Portrait": bright_portrait,
    "High Contrast": high_contrast,
    "Warm Tone": warm_tone,
    "Cool Tone": cool_tone,
    "Soft Shadow": soft_shadow,
    "Flash Effect": flash_effect,
    "Makeup Enhancement": makeup_enhancement,
    "Wide Angle Effect": wide_angle_effect,
    # Legacy aliases preserved for backward compatibility
    "Warm": warm,
    "B&W": black_white,
    "Film": film,
    "Cool": cool,
    "Soft": soft,
}
