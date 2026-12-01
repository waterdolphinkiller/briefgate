"""Module 03: Asset Intelligence (v2.0) — Single-Pass Inspection, Parallel Scanning & Two-Tier Cache."""

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import re
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PIL import ExifTags, Image

from .cache import FingerprintCache
from .color_qc import PQ, describe_color
from .media_probe import compute_dhash_fast, extract_keyframes_single_pass
from .models import AssetCategory, AssetMetadata, DeliverableSlot, SlotMatch

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tiff", ".tif", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".mpeg", ".mpg", ".mxf"}
AUDIO_EXTS = {".mp3", ".wav", ".aac", ".flac", ".ogg", ".m4a"}
SUBTITLE_EXTS = {".srt", ".vtt"}
DOC_EXTS = {".pdf", ".docx", ".xlsx", ".xlsm", ".csv", ".txt"}


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    return compute_dhash_fast(img, hash_size=hash_size)


def hamming_distance_hex(h1: str, h2: str) -> int:
    return bin(int(h1, 16) ^ int(h2, 16)).count("1")


def detect_mime(path: Path) -> str:
    try:
        import magic  # type: ignore

        return magic.from_file(str(path), mime=True) or "application/octet-stream"
    except Exception:
        pass
    head = path.read_bytes()[:16]
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"%PDF"):
        return "application/pdf"
    if head[4:8] == b"ftyp":
        return "video/mp4"
    if head.startswith(b"PK\x03\x04"):
        return "application/zip"
    guess, _ = mimetypes.guess_type(str(path))
    return guess or "application/octet-stream"


def simplify_aspect_ratio(width: int, height: int) -> str:
    if not width or not height:
        return "unknown"
    ratio = width / height
    known = [
        ("9:16", 9 / 16),
        ("16:9", 16 / 9),
        ("1:1", 1.0),
        ("4:5", 4 / 5),
        ("4:3", 4 / 3),
        ("2:3", 2 / 3),
        ("1.91:1", 1.91),
    ]
    for label, target in known:
        if abs(ratio - target) / target <= 0.03:
            return label
    g = math.gcd(width, height)
    return f"{width // g}:{height // g}"


def _parse_fraction(val: Optional[str]) -> Optional[float]:
    if not val or val in ("0/0", "N/A"):
        return None
    if "/" in val:
        num, den = val.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d != 0 else None
        except ValueError:
            return None
    try:
        return float(val)
    except ValueError:
        return None


def _run_ocr_image(img: Image.Image) -> str:
    try:
        import pytesseract  # type: ignore

        return pytesseract.image_to_string(img).strip()
    except Exception:
        return ""


def _rotation_from_stream(v_stream: Dict[str, Any]) -> int:
    """Clockwise display rotation in degrees (0, 90, 180 or 270) of an ffprobe video stream.

    The legacy `rotate` tag is clockwise. The display-matrix side data, which modern
    encoders and FFmpeg write instead, is reported counterclockwise, so it is negated.
    """
    rot = 0
    tags = v_stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rot = int(round(float(tags["rotate"]))) % 360
        except (TypeError, ValueError):
            rot = 0
    for sd in v_stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(round(-float(sd["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    return rot


def _first_frame_side_data(path: Path) -> List[Dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1",
             "-show_frames", "-show_entries", "frame=side_data_list", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=15,
        )
        frames = json.loads(proc.stdout or "{}").get("frames") or []
    except (subprocess.SubprocessError, OSError, ValueError):
        return []
    return list((frames[0] if frames else {}).get("side_data_list") or [])


def _inspect_video_ffprobe(path: Path, extract_keyframes: bool = True, enable_ocr: bool = False) -> Dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        return {"decode_error": proc.stderr.strip() or "ffprobe failed"}

    info = json.loads(proc.stdout)
    fmt = info.get("format", {})
    streams = info.get("streams", [])

    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    s_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    result: Dict[str, Any] = {
        "container": (fmt.get("format_name") or "").split(",")[0],
        "duration_seconds": float(fmt["duration"]) if fmt.get("duration") else None,
        "bitrate_kbps": round(float(fmt["bit_rate"]) / 1000.0, 1) if fmt.get("bit_rate") else None,
        "audio_streams": [
            {
                "index": s.get("index"),
                "codec": s.get("codec_name"),
                "sample_rate": int(s["sample_rate"]) if s.get("sample_rate") else None,
                "channels": s.get("channels"),
                "language": (s.get("tags") or {}).get("language", "und"),
            }
            for s in a_streams
        ],
        "subtitle_streams": [
            {
                "index": s.get("index"),
                "codec": s.get("codec_name"),
                "language": (s.get("tags") or {}).get("language", "und"),
            }
            for s in s_streams
        ],
        "keyframe_hashes": [],
        "ocr_text": "",
    }

    if v_stream:
        w = int(v_stream.get("width") or 0)
        h = int(v_stream.get("height") or 0)
        rot = _rotation_from_stream(v_stream)
        result["width"] = w
        result["height"] = h
        result["rotation"] = rot
        result["aspect_ratio"] = simplify_aspect_ratio(w, h)
        result["codec"] = v_stream.get("codec_name")
        frame_side = None
        side_types = [str(e.get("side_data_type") or "").lower() for e in v_stream.get("side_data_list") or [] if isinstance(e, dict)]
        if v_stream.get("color_transfer") == PQ and not any("mastering display" in t for t in side_types):
            # HEVC carries HDR10 static metadata in SEI, which ffprobe only shows on frames.
            frame_side = _first_frame_side_data(path)
        result["color"] = describe_color(v_stream, frame_side)

        avg_fps = _parse_fraction(v_stream.get("avg_frame_rate"))
        r_fps = _parse_fraction(v_stream.get("r_frame_rate"))
        result["fps"] = round(avg_fps or r_fps or 0.0, 3) or None

        # Fast VFR detection: header ratio first; only probe packets when ambiguous
        is_vfr = False
        if avg_fps and r_fps and r_fps > 0 and abs(avg_fps - r_fps) / r_fps > 0.03:
            is_vfr = True
        elif not avg_fps or not r_fps:
            pkt_proc = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "packet=pts_time",
                    "-read_intervals",
                    "%+#30",
                    "-of",
                    "csv=p=0",
                    str(path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if pkt_proc.returncode == 0:
                pts = []
                for line in pkt_proc.stdout.splitlines():
                    line = line.strip().rstrip(",")
                    if line:
                        try:
                            pts.append(float(line))
                        except ValueError:
                            pass
                pts.sort()
                if len(pts) >= 5:
                    deltas = [round(pts[i + 1] - pts[i], 4) for i in range(len(pts) - 1) if pts[i + 1] > pts[i]]
                    if deltas:
                        mn, mx = min(deltas), max(deltas)
                        if mn > 0 and (mx - mn) / mn > 0.25:
                            is_vfr = True
        result["is_vfr"] = is_vfr

        if extract_keyframes and result.get("duration_seconds"):
            kf = extract_keyframes_single_pass(
                str(path),
                duration_seconds=result["duration_seconds"],
                count=3,
                enable_ocr=enable_ocr,
            )
            result["keyframe_hashes"] = kf["keyframe_hashes"]
            if kf["ocr_text"]:
                result["ocr_text"] = kf["ocr_text"]

    return result


def classify_asset(meta: AssetMetadata) -> AssetCategory:
    name_low = meta.file_name.lower()
    if meta.media_type == "subtitle":
        return AssetCategory.SUBTITLE_FILE
    if meta.media_type == "audio":
        return AssetCategory.AUDIO_TRACK
    if meta.media_type == "document":
        return AssetCategory.DOCUMENT
    if meta.media_type == "html5":
        return AssetCategory.HTML5_AD
    if meta.media_type == "image":
        if any(k in name_low for k in ("thumb", "cover", "poster")):
            return AssetCategory.THUMBNAIL
        if any(k in name_low for k in ("product", "sku", "packshot")):
            return AssetCategory.PRODUCT_IMAGE
        if re.search(r"(?:^|[_-])(?:alt|var|b)(?:[_.-]|$)", name_low):
            return AssetCategory.ALTERNATIVE_CREATIVE
        return AssetCategory.MAIN_CREATIVE
    if meta.media_type == "video":
        if any(k in name_low for k in ("clean", "nocap", "textless")):
            return AssetCategory.CLEAN_VIDEO
        if any(k in name_low for k in ("cap", "sub", "burned")) or meta.subtitle_streams:
            return AssetCategory.CAPTIONED_VIDEO
        if any(k in name_low for k in ("cut", "6s", "10s", "12s", "short")):
            return AssetCategory.VIDEO_CUTDOWN
        return AssetCategory.MAIN_CREATIVE
    return AssetCategory.UNKNOWN


def _is_html5_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = [n.lower() for n in zf.namelist()]
            return any(n.endswith("index.html") or n.endswith(".html") for n in names)
    except Exception:
        return False


def inspect_asset(
    file_path: str | Path,
    enable_ocr: bool = False,
    extract_keyframes: bool = True,
    cache: Optional[FingerprintCache] = None,
) -> AssetMetadata:
    """Inspect any creative asset locally with optional L1/L2 SQLite incremental cache."""
    p = Path(file_path)
    flags_key = f"ocr={int(enable_ocr)}:kf={int(extract_keyframes)}"

    if cache is not None:
        l1 = cache.get_l1(p, flags_key)
        if l1 is not None:
            return l1

    sha256 = compute_sha256(p)
    if cache is not None:
        l2 = cache.get_l2(sha256, p, flags_key)
        if l2 is not None:
            cache.put_asset(p, l2, flags_key)
            return l2

    st = p.stat()
    ext = p.suffix.lower()
    mime = detect_mime(p)
    created_at = datetime.fromtimestamp(st.st_ctime, tz=timezone.utc).isoformat()
    modified_at = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()

    media_type = "unknown"
    if mime.startswith("image/") or ext in IMAGE_EXTS:
        media_type = "image"
    elif mime.startswith("video/") or ext in VIDEO_EXTS:
        media_type = "video"
    elif mime.startswith("audio/") or ext in AUDIO_EXTS:
        media_type = "audio"
    elif ext in SUBTITLE_EXTS:
        media_type = "subtitle"
    elif ext == ".html" or ext == ".htm" or (ext == ".zip" and _is_html5_zip(p)):
        media_type = "html5"
    elif ext in DOC_EXTS or mime == "application/pdf":
        media_type = "document"

    meta = AssetMetadata(
        file_path=str(p),
        file_name=p.name,
        extension=ext.lstrip("."),
        detected_mime=mime,
        media_type=media_type,
        file_size_bytes=st.st_size,
        sha256=sha256,
        created_at=created_at,
        modified_at=modified_at,
    )

    if media_type == "image":
        try:
            with Image.open(p) as img:
                img.load()
                meta.width, meta.height = img.size
                meta.aspect_ratio = simplify_aspect_ratio(img.size[0], img.size[1])
                meta.color_mode = img.mode
                meta.has_alpha = img.mode in ("RGBA", "LA") or ("transparency" in img.info)
                meta.container = (img.format or ext.lstrip(".")).lower()
                dpi = img.info.get("dpi")
                if dpi:
                    meta.dpi = [float(dpi[0]), float(dpi[1])]
                exif_raw = img.getexif()
                if exif_raw:
                    meta.exif = {
                        str(ExifTags.TAGS.get(k, k)): str(v)[:120]
                        for k, v in exif_raw.items()
                    }
                meta.perceptual_hash = compute_dhash(img)
                if enable_ocr:
                    meta.ocr_text = _run_ocr_image(img)
        except Exception as exc:
            meta.decode_error = str(exc)

    elif media_type in ("video", "audio"):
        info = _inspect_video_ffprobe(
            p,
            extract_keyframes=(extract_keyframes and media_type == "video"),
            enable_ocr=enable_ocr,
        )
        if "decode_error" in info:
            meta.decode_error = info["decode_error"]
        else:
            meta.container = info.get("container")
            meta.duration_seconds = info.get("duration_seconds")
            meta.bitrate_kbps = info.get("bitrate_kbps")
            meta.width = info.get("width")
            meta.height = info.get("height")
            meta.aspect_ratio = info.get("aspect_ratio")
            meta.fps = info.get("fps")
            meta.is_vfr = info.get("is_vfr")
            meta.codec = info.get("codec")
            meta.rotation = int(info.get("rotation") or 0)
            for key, value in (info.get("color") or {}).items():
                setattr(meta, key, value)
            meta.audio_streams = info.get("audio_streams", [])
            meta.subtitle_streams = info.get("subtitle_streams", [])
            meta.keyframe_hashes = info.get("keyframe_hashes", [])
            if info.get("ocr_text"):
                meta.ocr_text = info["ocr_text"]

    elif media_type == "html5":
        try:
            html_str = ""
            if p.suffix.lower() == ".zip":
                with zipfile.ZipFile(p, "r") as zf:
                    idx_f = next((n for n in zf.namelist() if n.lower().endswith("index.html")), None)
                    if idx_f:
                        html_str = zf.read(idx_f).decode("utf-8", errors="replace")
            else:
                html_str = p.read_text(encoding="utf-8", errors="replace")
            if html_str:
                m_sz = re.search(r'name=["\']ad\.size["\'][^>]*content=["\']width=(\d+),\s*height=(\d+)["\']', html_str, re.I)
                if m_sz:
                    meta.width, meta.height = int(m_sz.group(1)), int(m_sz.group(2))
                    meta.aspect_ratio = simplify_aspect_ratio(meta.width, meta.height)
                no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_str, flags=re.S | re.I)
                meta.ocr_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", no_script)).strip()
        except Exception as exc:
            meta.decode_error = str(exc)

    elif media_type == "subtitle":
        try:
            meta.ocr_text = p.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            meta.decode_error = str(exc)

    meta.category = classify_asset(meta)
    if cache is not None:
        cache.put_asset(p, meta, flags_key)
    return meta


def scan_delivery_folder(
    folder: str | Path,
    enable_ocr: bool = False,
    extract_keyframes: bool = True,
    max_workers: Optional[int] = None,
    cache: Optional[FingerprintCache] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> List[AssetMetadata]:
    """Recursively scan a delivery directory using a bounded multi-core worker pool + incremental cache."""
    root = Path(folder)
    files = [
        p
        for p in sorted(root.rglob("*"))
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
    ]
    total = len(files)
    if total == 0:
        return []

    workers = max_workers or min(max(os.cpu_count() or 4, 2), 8)
    if workers <= 1 or total == 1:
        assets: List[AssetMetadata] = []
        for idx, p in enumerate(files, start=1):
            assets.append(inspect_asset(p, enable_ocr=enable_ocr, extract_keyframes=extract_keyframes, cache=cache))
            if progress_cb:
                progress_cb(idx, total, p.name)
        return assets

    results_by_path: Dict[str, AssetMetadata] = {}
    completed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fut_map = {
            pool.submit(inspect_asset, p, enable_ocr, extract_keyframes, cache): p
            for p in files
        }
        for fut in as_completed(fut_map):
            p = fut_map[fut]
            results_by_path[str(p)] = fut.result()
            completed += 1
            if progress_cb:
                progress_cb(completed, total, p.name)

    return [results_by_path[str(p)] for p in files]


class AssetMatcher:
    """Multi-signal Asset-to-Slot matcher with explainable confidence & human confirmation gating."""

    def __init__(self, auto_confirm_threshold: float = 0.65) -> None:
        self.auto_confirm_threshold = auto_confirm_threshold

    def match_assets(
        self,
        assets: List[AssetMetadata],
        slots: List[DeliverableSlot],
    ) -> List[SlotMatch]:
        matches: List[SlotMatch] = []
        for asset in assets:
            best_slot: Optional[DeliverableSlot] = None
            best_score = 0.0
            best_reasons: List[str] = []

            path_tokens = re.findall(r"[a-z0-9]+", asset.file_path.lower())
            name_low = asset.file_name.lower()

            for slot in slots:
                score = 0.0
                reasons: List[str] = []

                if asset.media_type != slot.type:
                    continue
                score += 0.30
                reasons.append(f"media_type=={slot.type}")

                slot_tokens = [t for t in re.split(r"[^a-z0-9]+", slot.id.lower()) if len(t) >= 2]
                hits = [t for t in slot_tokens if t in path_tokens or t in name_low]
                if slot_tokens and hits:
                    tok_ratio = len(hits) / len(slot_tokens)
                    score += 0.30 * tok_ratio
                    reasons.append(f"filename_tokens={hits}")

                req_ar = (slot.requirements.get("aspect_ratio") or {}).get("value")
                if req_ar and asset.aspect_ratio == req_ar:
                    score += 0.15
                    reasons.append(f"aspect_ratio=={req_ar}")
                elif req_ar and req_ar.replace(":", "") in name_low:
                    score += 0.08
                    reasons.append(f"aspect_ratio_hint=={req_ar}")

                for dim_name, dim_val in [
                    ("platform", slot.platform),
                    ("market", slot.market),
                    ("language", slot.language),
                    ("concept", slot.concept),
                    ("placement", slot.placement),
                ]:
                    if not dim_val:
                        continue
                    norm = dim_val.lower()
                    short_lang = norm.split("-")[0]
                    if norm in name_low or short_lang in path_tokens:
                        score += 0.10
                        reasons.append(f"{dim_name}_signal={dim_val}")

                if asset.ocr_text and slot.language:
                    if slot.language.startswith("ms") and any(w in asset.ocr_text.lower() for w in ("promosi", "diskaun", "beli")):
                        score += 0.08
                        reasons.append("ocr_language_hint=ms-MY")

                score = min(1.0, round(score, 3))
                if score > best_score:
                    best_score = score
                    best_slot = slot
                    best_reasons = reasons

            if best_slot and best_score >= 0.30:
                matches.append(
                    SlotMatch(
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=best_slot.id,
                        confidence=best_score,
                        reasons=best_reasons,
                        needs_human_confirmation=best_score < self.auto_confirm_threshold,
                    )
                )
            else:
                matches.append(
                    SlotMatch(
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        confidence=0.0,
                        reasons=["no_compatible_slot"],
                        needs_human_confirmation=True,
                    )
                )
        return matches
