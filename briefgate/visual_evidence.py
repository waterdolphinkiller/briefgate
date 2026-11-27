"""Visual Safe-Zone Overlay & Thumbnail Evidence Generator (TikTok, Instagram Reels, YouTube Shorts, Custom)."""

from __future__ import annotations

import base64
import io
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from PIL import Image, ImageDraw

from .models import AssetMetadata, DeliverableSlot

PLATFORM_DEFAULT_SAFE_ZONES: Dict[str, Dict[str, float]] = {
    "tiktok": {"top_pct": 12.0, "bottom_pct": 25.0, "left_pct": 5.0, "right_pct": 15.0},
    "instagram": {"top_pct": 14.0, "bottom_pct": 35.0, "left_pct": 6.0, "right_pct": 6.0},
    "meta": {"top_pct": 14.0, "bottom_pct": 35.0, "left_pct": 6.0, "right_pct": 6.0},
    "youtube": {"top_pct": 10.0, "bottom_pct": 15.0, "left_pct": 5.0, "right_pct": 8.0},
    "ctv": {"top_pct": 5.0, "bottom_pct": 5.0, "left_pct": 5.0, "right_pct": 5.0},
    "broadcast": {"top_pct": 5.0, "bottom_pct": 5.0, "left_pct": 5.0, "right_pct": 5.0},
}


def resolve_safe_zone(slot: Optional[DeliverableSlot]) -> Optional[Dict[str, float]]:
    if not slot:
        return None
    sz = (slot.requirements.get("content") or {}).get("safe_zone")
    if sz:
        return {
            "top_pct": float(sz.get("top_pct", 0)),
            "bottom_pct": float(sz.get("bottom_pct", 0)),
            "left_pct": float(sz.get("left_pct", 0)),
            "right_pct": float(sz.get("right_pct", 0)),
        }
    plat = (slot.platform or "").lower()
    for key, val in PLATFORM_DEFAULT_SAFE_ZONES.items():
        if key in plat:
            return val
    return None


def _extract_preview_image(asset: AssetMetadata, max_dim: int = 420) -> Optional[Image.Image]:
    p = Path(asset.file_path)
    if not p.exists() or asset.decode_error:
        return None

    if asset.media_type == "image":
        try:
            with Image.open(p) as im:
                img = im.convert("RGBA")
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                return img
        except Exception:
            return None

    if asset.media_type == "video":
        seek_t = max(0.0, (asset.duration_seconds or 1.0) * 0.25)
        with tempfile.TemporaryDirectory(prefix="bg_prev_") as td:
            out_png = Path(td) / "frame.png"
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{seek_t:.2f}",
                    "-i",
                    str(p),
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale='min({max_dim},iw)':-2",
                    str(out_png),
                ],
                capture_output=True,
                timeout=20,
            )
            if proc.returncode == 0 and out_png.exists():
                with Image.open(out_png) as im:
                    return im.convert("RGBA")
    return None


def render_safe_zone_overlay(
    img: Image.Image,
    safe_zone: Optional[Dict[str, float]],
    label: str = "",
) -> Image.Image:
    """Draw translucent red UI-obstruction masks + emerald safe-area boundary onto preview image."""
    base = img.convert("RGBA")
    if not safe_zone:
        return base

    w, h = base.size
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    top_px = int(h * (safe_zone.get("top_pct", 0) / 100.0))
    bot_px = int(h * (safe_zone.get("bottom_pct", 0) / 100.0))
    left_px = int(w * (safe_zone.get("left_pct", 0) / 100.0))
    right_px = int(w * (safe_zone.get("right_pct", 0) / 100.0))

    danger_fill = (220, 38, 38, 92)
    # Top UI mask
    if top_px > 0:
        draw.rectangle([0, 0, w, top_px], fill=danger_fill)
    # Bottom caption/CTA mask
    if bot_px > 0:
        draw.rectangle([0, h - bot_px, w, h], fill=danger_fill)
    # Left mask (between top and bottom)
    if left_px > 0:
        draw.rectangle([0, top_px, left_px, h - bot_px], fill=danger_fill)
    # Right action-rail mask (like/comment/share buttons)
    if right_px > 0:
        draw.rectangle([w - right_px, top_px, w, h - bot_px], fill=danger_fill)

    # Safe area emerald bounding box
    sx0, sy0, sx1, sy1 = left_px, top_px, max(left_px + 2, w - right_px), max(top_px + 2, h - bot_px)
    draw.rectangle([sx0, sy0, sx1, sy1], outline=(16, 185, 129, 235), width=2)

    if label:
        draw.rectangle([sx0 + 4, sy0 + 4, min(sx1 - 4, sx0 + 180), sy0 + 22], fill=(15, 23, 42, 185))
        draw.text((sx0 + 8, sy0 + 7), f"SAFE ZONE ({label})", fill=(255, 255, 255, 255))

    return Image.alpha_composite(base, overlay)


def build_asset_preview_data_uri(
    asset: AssetMetadata,
    slot: Optional[DeliverableSlot] = None,
    max_dim: int = 380,
) -> Optional[str]:
    """Generate a compressed base64 JPEG data URI with Safe-Zone Overlay for offline HTML reports."""
    img = _extract_preview_image(asset, max_dim=max_dim)
    if img is None:
        return None
    sz = resolve_safe_zone(slot)
    label = (slot.platform or "Custom") if slot else ""
    composited = render_safe_zone_overlay(img, sz, label=label).convert("RGB")
    buf = io.BytesIO()
    composited.save(buf, format="JPEG", quality=80, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def save_safe_zone_preview_png(
    asset: AssetMetadata,
    output_path: str | Path,
    slot: Optional[DeliverableSlot] = None,
    max_dim: int = 540,
) -> Optional[Path]:
    img = _extract_preview_image(asset, max_dim=max_dim)
    if img is None:
        return None
    sz = resolve_safe_zone(slot)
    label = (slot.platform or "Custom") if slot else ""
    composited = render_safe_zone_overlay(img, sz, label=label).convert("RGB")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    composited.save(out, format="PNG")
    return out
