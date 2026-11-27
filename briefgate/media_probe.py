"""Single-Pass FFmpeg Media Analyzer (v2.0 Engine).

Replaces 4-5 separate full-video FFmpeg decodes (blackdetect, freezedetect,
ebur128, silencedetect, keyframe sampling) with ONE combined filtergraph decode pass.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image


def compute_dhash_fast(img: Image.Image, hash_size: int = 8) -> str:
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.BILINEAR)
    pixels = list(gray.getdata())
    bits = []
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            bits.append("1" if pixels[row_start + col] > pixels[row_start + col + 1] else "0")
    return f"{int(''.join(bits), 2):016x}"


import os


def compute_ffmpeg_timeout(duration_seconds: Optional[float] = None) -> int:
    env_override = os.environ.get("BRIEFGATE_FFMPEG_TIMEOUT")
    if env_override:
        try:
            return max(15, int(env_override))
        except ValueError:
            pass
    if duration_seconds and duration_seconds > 0:
        return min(3600, max(60, int(duration_seconds * 4) + 30))
    return 120


def run_single_pass_video_analysis(
    file_path: str,
    has_audio: bool = True,
    need_black: bool = True,
    need_freeze: bool = True,
    need_ebur128: bool = True,
    need_silence: bool = True,
    silence_min_dur: float = 1.5,
    duration_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Run blackdetect, freezedetect, ebur128, and silencedetect in a SINGLE FFmpeg decode pass."""
    vf_filters: List[str] = []
    if need_black:
        vf_filters.append("blackdetect=d=0.4:pix_th=0.10")
    if need_freeze:
        vf_filters.append("freezedetect=n=-60dB:d=1.5")

    af_filters: List[str] = []
    if has_audio:
        if need_ebur128:
            af_filters.append("ebur128=peak=true")
        if need_silence:
            af_filters.append(f"silencedetect=noise=-50dB:d={silence_min_dur}")

    if not vf_filters and not af_filters:
        return {
            "black_segments": [],
            "freeze_segments": [],
            "integrated_lufs": None,
            "true_peak_db": None,
            "silence_segments": [],
            "ffmpeg_passes": 0,
        }

    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-i", file_path]
    if vf_filters:
        cmd.extend(["-vf", ",".join(vf_filters)])
    else:
        cmd.append("-vn")

    if af_filters:
        cmd.extend(["-af", ",".join(af_filters)])
    else:
        cmd.append("-an")

    cmd.extend(["-f", "null", "-"])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=compute_ffmpeg_timeout(duration_seconds))
    stderr = proc.stderr

    # Parse blackdetect
    black_segments: List[Dict[str, float]] = []
    for m in re.finditer(
        r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)",
        stderr,
    ):
        black_segments.append(
            {
                "start": float(m.group(1)),
                "end": float(m.group(2)),
                "duration": float(m.group(3)),
            }
        )

    # Parse freezedetect
    freeze_segments: List[Dict[str, float]] = []
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", stderr)]
    durs = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", stderr)]
    for idx, st in enumerate(starts):
        freeze_segments.append({"start": st, "duration": durs[idx] if idx < len(durs) else 0.0})

    # Parse ebur128
    lufs: Optional[float] = None
    true_peak: Optional[float] = None
    m_i = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", stderr)
    if m_i:
        lufs = float(m_i[-1])
    m_p = re.findall(r"Peak:\s*(-?[\d.]+)\s*dBFS", stderr)
    if m_p:
        true_peak = float(m_p[-1])

    # Parse silencedetect
    silence_segments: List[Dict[str, float]] = []
    for m in re.finditer(r"silence_end:\s*([\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)", stderr):
        end = float(m.group(1))
        dur = float(m.group(2))
        silence_segments.append({"start": round(end - dur, 2), "end": end, "duration": dur})

    return {
        "black_segments": black_segments,
        "freeze_segments": freeze_segments,
        "integrated_lufs": lufs,
        "true_peak_db": true_peak,
        "silence_segments": silence_segments,
        "ffmpeg_passes": 1,
    }


def extract_keyframes_single_pass(
    file_path: str,
    duration_seconds: float,
    count: int = 3,
    enable_ocr: bool = False,
) -> Dict[str, Any]:
    """Extract up to `count` representative keyframes in ONE ffmpeg invocation."""
    if not duration_seconds or duration_seconds <= 0:
        return {"keyframe_hashes": [], "ocr_text": ""}

    fps_rate = max(0.05, count / max(duration_seconds, 0.5))
    hashes: List[str] = []
    ocr_parts: List[str] = []

    with tempfile.TemporaryDirectory(prefix="bg_kf1_") as tmpdir:
        out_pat = str(Path(tmpdir) / "kf_%02d.jpg")
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            file_path,
            "-vf",
            f"fps={fps_rate:.4f},scale='min(480,iw)':-2",
            "-frames:v",
            str(count),
            "-q:v",
            "4",
            out_pat,
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=20)
        if proc.returncode == 0:
            for img_path in sorted(Path(tmpdir).glob("kf_*.jpg")):
                try:
                    with Image.open(img_path) as kf_img:
                        hashes.append(compute_dhash_fast(kf_img))
                        if enable_ocr:
                            try:
                                import pytesseract  # type: ignore

                                txt = pytesseract.image_to_string(kf_img).strip()
                                if txt:
                                    ocr_parts.append(txt)
                            except Exception:
                                pass
                except Exception:
                    pass

    return {"keyframe_hashes": hashes, "ocr_text": "\n".join(ocr_parts)}
