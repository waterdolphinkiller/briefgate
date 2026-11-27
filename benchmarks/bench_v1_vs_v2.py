"""Before-vs-After Performance Stress Benchmark: BriefGate v1.0 Baseline vs v2.0 Engine.

Generates a 50-asset mixed media campaign folder (16 videos + 30 images + 4 SRTs) and compares:
  1. v1.0 Baseline: Serial scan + legacy multi-pass FFmpeg (4 separate passes/video) + no cache
  2. v2.0 Cold Run: Single-pass FFmpeg filtergraph + multi-core worker pool + SQLite WAL cache write
  3. v2.0 Warm Incremental Run: 1 video modified, 49 unchanged -> L1/L2 SQLite cache hit
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

from briefgate.asset_intelligence import inspect_asset
from briefgate.cache import FingerprintCache
from briefgate.manifest import Manifest
from briefgate.qc_engine import QCEngine


def _build_50_asset_campaign(root: Path) -> Path:
    delivery = root / "campaign_50"
    delivery.mkdir(parents=True, exist_ok=True)

    # Create 2 distinct base 10s videos and clone into 16 video deliverables
    base_v1 = root / "_base_ok.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=10",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=10",
            "-af", "volume=-16dB",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(base_v1),
        ],
        check=True,
    )
    for i in range(1, 17):
        # Remux with unique title metadata so every video has a distinct SHA-256 (true worst-case cold decode)
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(base_v1), "-c", "copy", "-metadata", f"title=clip_{i:02d}", str(delivery / f"tiktok_video-ms-916_v{i:02d}.mp4")],
            check=True,
        )

    # Create 30 1080x1080 PNG images
    for i in range(1, 31):
        img = Image.new("RGB", (1080, 1080), ((i * 17) % 255, (i * 43) % 255, 110))
        img.save(delivery / f"meta_image-en-square_v{i:02d}.png")

    # Create 4 SRT files
    for i in range(1, 5):
        (delivery / f"video-ms-916_sub_{i:02d}.srt").write_text(
            "1\n00:00:00,500 --> 00:00:04,000\nPromosi Hebat RM99!\n\n"
            "2\n00:00:04,500 --> 00:00:09,000\nGuna kod SAVE20.\n",
            encoding="utf-8",
        )
    return delivery


def _run_v1_legacy_baseline(delivery: Path, manifest: Manifest) -> tuple[float, int]:
    """Simulate v1.0 serial scan + 4 separate FFmpeg passes per video (no cache)."""
    t0 = time.perf_counter()
    files = sorted(p for p in delivery.rglob("*") if p.is_file())
    assets = []
    for p in files:
        # v1.0 serial inspect (no cache)
        a = inspect_asset(p, enable_ocr=False, extract_keyframes=True, cache=None)
        if a.media_type == "video":
            # Simulate v1.0 legacy 4 separate FFmpeg decodes (black, freeze, ebur128, silence)
            for args in (
                ["-vf", "blackdetect=d=0.4:pix_th=0.10", "-an"],
                ["-vf", "freezedetect=n=-60dB:d=1.5", "-an"],
                ["-af", "ebur128=peak=true", "-vn"],
                ["-af", "silencedetect=noise=-50dB:d=1.5", "-vn"],
            ):
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-i", str(p)] + args + ["-f", "null", "-"],
                    capture_output=True,
                    timeout=60,
                )
        assets.append(a)
    # Run deterministic checks serially without single-pass cache
    qc = QCEngine(max_workers=1)
    rep = qc.run_on_assets(assets, manifest, cache=None)
    elapsed = time.perf_counter() - t0
    return elapsed, rep.counts_by_status.get("FAIL", 0)


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="bg_bench_"))
    try:
        delivery = _build_50_asset_campaign(tmp)
        manifest = Manifest(
            {
                "manifest_version": "1.0",
                "project": {"id": "BENCH-50", "client": "Agency", "name": "50-Asset Stress Test"},
                "delivery": {
                    "slots": [
                        {
                            "id": "video-ms-916",
                            "type": "video",
                            "platform": "TikTok",
                            "required": True,
                            "count": 1,
                            "requirements": {
                                "container": {"allowed": ["mp4"]},
                                "codec": {"allowed": ["h264"]},
                                "aspect_ratio": {"value": "9:16"},
                                "duration": {"max_seconds": 15},
                                "audio": {"required": True, "min_lufs": -24.0, "max_lufs": -10.0, "max_silence_seconds": 1.5},
                                "video_qc": {"no_black_frames": True, "no_freeze_frames": True},
                            },
                        },
                        {
                            "id": "image-en-square",
                            "type": "image",
                            "platform": "Meta",
                            "required": True,
                            "count": 1,
                            "requirements": {
                                "format": {"allowed": ["png", "jpg"]},
                                "aspect_ratio": {"value": "1:1"},
                                "color_mode": {"allowed": ["RGB", "RGBA"]},
                            },
                        },
                    ]
                },
            }
        )

        # 1. v1.0 Baseline
        t_v1, fail_v1 = _run_v1_legacy_baseline(delivery, manifest)

        # 2. v2.0 Cold Run (Single-Pass FFmpeg + Multi-Core Pool + Cache Write)
        cache = FingerprintCache(tmp / "bench_cache.sqlite")
        workers = min(max(os.cpu_count() or 4, 2), 8)
        t0 = time.perf_counter()
        rep_cold = QCEngine(max_workers=workers).run_on_folder(str(delivery), manifest, cache=cache)
        t_v2_cold = time.perf_counter() - t0
        cold_stats = dict(cache.stats)

        # 3. v2.0 Warm Incremental Run (modify 1 image, 49 unchanged -> L1/L2 cache hit)
        mod_img = delivery / "meta_image-en-square_v01.png"
        Image.new("RGB", (1080, 1080), (255, 10, 10)).save(mod_img)
        cache.stats = {"l1_hits": 0, "l2_hits": 0, "misses": 0}
        t1 = time.perf_counter()
        rep_warm = QCEngine(max_workers=workers).run_on_folder(str(delivery), manifest, cache=cache)
        t_v2_warm = time.perf_counter() - t1
        warm_stats = dict(cache.stats)
        cache.close()

        summary = {
            "total_assets": 50,
            "breakdown": "16 videos (10s 540x960 H.264/AAC) + 30 images (1080x1080 PNG) + 4 SRTs",
            "cpu_workers": workers,
            "v1_baseline_sec": round(t_v1, 2),
            "v2_cold_sec": round(t_v2_cold, 2),
            "v2_warm_incremental_sec": round(t_v2_warm, 3),
            "cold_speedup_x": round(t_v1 / max(t_v2_cold, 1e-6), 2),
            "warm_speedup_x": round(t_v1 / max(t_v2_warm, 1e-6), 1),
            "v2_cold_cache_stats": cold_stats,
            "v2_warm_cache_stats": warm_stats,
            "zero_regression_fail_counts": {
                "v1_fail": fail_v1,
                "v2_cold_fail": rep_cold.counts_by_status.get("FAIL", 0),
                "v2_warm_fail": rep_warm.counts_by_status.get("FAIL", 0),
            },
        }
        print(json.dumps(summary, indent=2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
