"""Synthetic Media Test Fixture Generator (Section 16.1 Test Library)."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Dict

from PIL import Image, ImageDraw


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(["ffmpeg", "-y", "-v", "error"] + args, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr}")


def generate_all_fixtures(root_dir: str | Path) -> Dict[str, Path]:
    """Generate a complete suite of synthetic media & brief fixtures for automated testing."""
    root = Path(root_dir)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    paths: Dict[str, Path] = {}

    # 1. Normal 9:16 MP4 (14s, H.264, AAC -16 LUFS tone)
    normal_mp4 = root / "tiktok_video-ms-916_v1.mp4"
    _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=14",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=14",
            "-af", "volume=-16dB",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(normal_mp4),
        ]
    )
    paths["normal_mp4"] = normal_mp4

    # 2. Black-frame MP4 (2s black + 2s pattern)
    black_mp4 = root / "black_frame_video.mp4"
    _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "color=c=black:s=540x960:r=30:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(black_mp4),
        ]
    )
    paths["black_mp4"] = black_mp4

    # 3. Silent video (no audio stream)
    no_audio_mp4 = root / "no_audio_video.mp4"
    _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=3",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(no_audio_mp4),
        ]
    )
    paths["no_audio_mp4"] = no_audio_mp4

    # 4. Low-loudness video (-38 dB)
    low_loud_mp4 = root / "low_loudness_video.mp4"
    _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
            "-af", "volume=-38dB",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(low_loud_mp4),
        ]
    )
    paths["low_loud_mp4"] = low_loud_mp4

    # 5. Rotated metadata MP4 (90 deg rotation display matrix via remux)
    rot_tmp = root / "_rot_src.mp4"
    rot_mp4 = root / "rotated_video.mp4"
    _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=30:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(rot_tmp),
        ]
    )
    # FFmpeg 6+ ignores the old `rotate` metadata tag and writes rotation as a display matrix
    # instead. 270 degrees counterclockwise is the classic phone-portrait "rotate=90" (clockwise).
    try:
        _run_ffmpeg(["-display_rotation:v:0", "270", "-i", str(rot_tmp), "-c", "copy", str(rot_mp4)])
    except RuntimeError:  # FFmpeg < 6 has no -display_rotation
        _run_ffmpeg(["-i", str(rot_tmp), "-c", "copy", "-metadata:s:v:0", "rotate=90", str(rot_mp4)])
    rot_tmp.unlink(missing_ok=True)
    paths["rot_mp4"] = rot_mp4

    # 6. Multi-audio track MP4
    multi_audio_mp4 = root / "multi_audio_video.mp4"
    _run_ffmpeg(
        [
            "-f", "lavfi", "-i", "testsrc2=size=540x960:rate=30:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=2",
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=msa",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            str(multi_audio_mp4),
        ]
    )
    paths["multi_audio_mp4"] = multi_audio_mp4

    # 7. Transparent PNG (1080x1080 RGBA)
    trans_png = root / "meta_image-en-square_v1.png"
    img_rgba = Image.new("RGBA", (1080, 1080), (24, 78, 59, 255))
    draw = ImageDraw.Draw(img_rgba)
    draw.rectangle([80, 80, 1000, 1000], fill=(255, 255, 255, 220))
    draw.text((160, 220), "SUMMER SALE RM99", fill=(10, 10, 10, 255))
    draw.text((160, 320), "CODE: SAVE20", fill=(10, 10, 10, 255))
    img_rgba.save(trans_png)
    paths["trans_png"] = trans_png

    # 8. CMYK JPG (for technical failure + auto-remediation test)
    cmyk_jpg = root / "cmyk_image-en-square.jpg"
    Image.new("CMYK", (600, 600), (0, 128, 255, 0)).save(cmyk_jpg, format="JPEG")
    paths["cmyk_jpg"] = cmyk_jpg

    # 9. Corrupted JPG
    corrupt_jpg = root / "corrupt_image.jpg"
    corrupt_jpg.write_bytes(b"\xff\xd8\xff\xe0CORRUPT_PAYLOAD_TRUNCATED")
    paths["corrupt_jpg"] = corrupt_jpg

    # 10. Missing extension image
    no_ext = root / "no_extension_image"
    Image.new("RGB", (500, 500), (120, 180, 220)).save(no_ext, format="PNG")
    paths["no_ext"] = no_ext

    # 11. Duplicate content with different name
    dup_png = root / "meta_image-en-square_copy.png"
    shutil.copy2(trans_png, dup_png)
    paths["dup_png"] = dup_png

    # 12. Valid SRT & Out-of-sync SRT
    valid_srt = root / "video-ms-916_ms.srt"
    valid_srt.write_text(
        "1\n00:00:00,500 --> 00:00:04,000\nPromosi Hebat RM99!\n\n"
        "2\n00:00:04,500 --> 00:00:10,000\nGuna kod SAVE20 sebelum 31 Dec.\n",
        encoding="utf-8",
    )
    paths["valid_srt"] = valid_srt

    bad_srt = root / "out_of_sync.srt"
    bad_srt.write_text(
        "1\n00:00:00,500 --> 00:00:05,000\nPromosi RM119!\n\n"
        "2\n00:00:04,000 --> 00:00:25,000\nThis line is intentionally way too long and overlaps and exceeds video duration!\n",
        encoding="utf-8",
    )
    paths["bad_srt"] = bad_srt

    # 13. HTML5 Ad Bundle ZIP
    html5_zip = root / "banner_300x250_html5.zip"
    with zipfile.ZipFile(html5_zip, "w") as zf:
        zf.writestr(
            "index.html",
            '<!doctype html><html><head><meta name="ad.size" content="width=300,height=250">'
            '<script>var clickTag = "https://example.com";</script></head><body>Ad</body></html>',
        )
    paths["html5_zip"] = html5_zip

    # 14. Multi-format Briefs (PDF, DOCX, XLSX, CSV, EML)
    brief_text = (
        "Campaign ID: SUMMER-2026-001\n"
        "Client: Demo Brand\n"
        "Campaign Name: Summer Campaign\n"
        "Deadline: 2026-12-31\n"
        "TikTok 9:16 video (MP4, 1080x1920) max 15 seconds with Malay subtitles.\n"
        "Meta 1:1 image max 5 MB. Price RM99 and promo code SAVE20.\n"
    )
    brief_txt = root / "brief.txt"
    brief_txt.write_text(brief_text, encoding="utf-8")
    paths["brief_txt"] = brief_txt

    # PDF brief via ReportLab
    from reportlab.pdfgen import canvas

    brief_pdf = root / "brief.pdf"
    c = canvas.Canvas(str(brief_pdf))
    y = 780
    for line in brief_text.splitlines():
        c.drawString(50, y, line)
        y -= 20
    c.save()
    paths["brief_pdf"] = brief_pdf

    # DOCX brief
    import docx

    brief_docx = root / "brief.docx"
    d = docx.Document()
    for line in brief_text.splitlines():
        d.add_paragraph(line)
    d.save(str(brief_docx))
    paths["brief_docx"] = brief_docx

    # XLSX brief
    import openpyxl

    brief_xlsx = root / "brief.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Requirements"
    for line in brief_text.splitlines():
        ws.append([line])
    wb.save(str(brief_xlsx))
    paths["brief_xlsx"] = brief_xlsx

    return paths
