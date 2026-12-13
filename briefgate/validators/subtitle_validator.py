"""Layer 2/3/4 Validator: SRT & VTT Subtitle QA (Syntax, Timing, Overlaps, Line Length, Reading Speed, Video Sync).

Defaults follow common streaming caption style guides: at most 2 lines, 42 characters per line,
20 characters per second, and each cue on screen for 5/6 s to 7 s. Every limit can be changed in the
slot's `subtitles:` requirement block (max_lines, max_line_chars, max_cps, min_duration_seconds,
max_duration_seconds, min_gap_seconds).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator

TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]*\}")


def visible_text(line: str) -> str:
    """Caption text as the viewer sees it (no <i>/<c.x> tags or {\\an8} overrides)."""
    return TAG_RE.sub("", line).strip()


# Nine hour digits keep millisecond resolution when converted to float seconds.
TIMESTAMP = r"(?:([0-9]{2,9}):)?([0-5][0-9]):([0-5][0-9])[,.]([0-9]{3})"
TIME_RE = re.compile(
    rf"{TIMESTAMP}\s*-->\s*{TIMESTAMP}"
    r"(?:[ \t]+(?:vertical|line|position|size|align|region):\S+)*"
)


def _to_seconds(h: Optional[str], m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_subtitle_cues(text: str) -> List[Dict]:
    cues: List[Dict] = []
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    for idx, block in enumerate(blocks, start=1):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0].upper().startswith("WEBVTT") or lines[0].upper().startswith("NOTE"):
            continue
        time_line_idx = None
        for i, ln in enumerate(lines):
            if "-->" in ln:
                time_line_idx = i
                break
        if time_line_idx is None:
            continue
        m = TIME_RE.fullmatch(lines[time_line_idx])
        if not m:
            cues.append({"index": idx, "invalid_timestamp": lines[time_line_idx], "text": ""})
            continue
        start = _to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))
        body_lines = lines[time_line_idx + 1 :]
        cues.append(
            {
                "index": idx,
                "id": lines[time_line_idx - 1] if time_line_idx > 0 else None,
                "timing_line": lines[time_line_idx],
                "start": start,
                "end": end,
                "lines": body_lines,
                "text": " ".join(body_lines),
            }
        )
    return cues


class SubtitleValidator(BaseValidator):
    name = "subtitle-validator"
    supported_types = ["subtitle"]

    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        if asset.decode_error:
            return []

        results: List[ValidationResult] = []
        slot_id = slot.id if slot else None
        sub_req = (slot.requirements.get("subtitles") or {}) if slot else {}
        src = slot.requirement_sources[0] if (slot and slot.requirement_sources) else None

        raw = Path(asset.file_path).read_text(encoding="utf-8-sig", errors="replace")
        cues = parse_subtitle_cues(raw)

        # 1. Valid cues exist & no malformed timestamps
        malformed = [c for c in cues if "invalid_timestamp" in c]
        inverted = [c for c in cues if "start" in c and c["end"] <= c["start"]]
        overlaps: List[Tuple[int, int]] = []
        valid_cues = [c for c in cues if "start" in c]
        for i in range(len(valid_cues) - 1):
            if valid_cues[i + 1]["start"] < valid_cues[i]["end"] - 0.01:
                overlaps.append((valid_cues[i]["index"], valid_cues[i + 1]["index"]))

        timing_ok = len(valid_cues) > 0 and not malformed and not inverted and not overlaps
        results.append(
            ValidationResult(
                rule_id="L2.subtitle.timeline_integrity",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if timing_ok else ValidationStatus.FAIL,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected="valid non-overlapping ascending timestamps",
                actual={
                    "cue_count": len(valid_cues),
                    "malformed": len(malformed),
                    "inverted": len(inverted),
                    "overlaps": overlaps,
                },
                message="Subtitle timeline is valid." if timing_ok else f"Subtitle timeline errors: malformed={len(malformed)}, inverted={len(inverted)}, overlaps={len(overlaps)}.",
                requirement_source=src,
            )
        )

        # 2. Max line length check
        max_chars = int(sub_req.get("max_line_chars", 42))
        long_lines = [
            {"cue": c["index"], "len": len(ln), "line": ln}
            for c in valid_cues
            for ln in c["lines"]
            if len(visible_text(ln)) > max_chars
        ]
        results.append(
            ValidationResult(
                rule_id="L2.subtitle.line_length",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if not long_lines else ValidationStatus.WARNING,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected=f"<= {max_chars} chars/line",
                actual=f"{len(long_lines)} oversized line(s)",
                message="All subtitle lines within character limit." if not long_lines else f"{len(long_lines)} subtitle line(s) exceed {max_chars} characters.",
                evidence={"long_lines": long_lines[:10]},
                requirement_source=src,
            )
        )

        # 3. Duplicate consecutive subtitles
        dupes = []
        for i in range(len(valid_cues) - 1):
            if valid_cues[i]["text"].strip().lower() == valid_cues[i + 1]["text"].strip().lower() and valid_cues[i]["text"].strip():
                dupes.append(valid_cues[i + 1]["index"])
        if dupes:
            results.append(
                ValidationResult(
                    rule_id="L3.subtitle.no_duplicates",
                    layer=3,
                    layer_name="Content Compliance",
                    status=ValidationStatus.WARNING,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="no duplicate consecutive cues",
                    actual=dupes,
                    message=f"Duplicate consecutive subtitle cues detected at indices {dupes}.",
                    requirement_source=src,
                )
            )

        # 5. Format: WebVTT header, SRT counters and comma decimal separators
        ext = Path(asset.file_path).suffix.lower()
        fmt_problems: List[str] = []
        fmt_fail = False
        if ext == ".vtt" and not raw.lstrip("\ufeff").startswith("WEBVTT"):
            fmt_problems.append("missing the WEBVTT header on the first line (browsers will not load the file)")
            fmt_fail = True
        if ext == ".srt":
            ids = [c.get("id") or "" for c in cues]
            if not all(i.isdigit() for i in ids) or [int(i) for i in ids] != list(range(1, len(ids) + 1)):
                fmt_problems.append("cue counters are missing or not numbered 1, 2, 3, ...")
            dotted = [c["index"] for c in cues if re.search(r"\d{2}\.\d{3}\s*-->", c.get("timing_line", ""))]
            if dotted:
                fmt_problems.append(f"{len(dotted)} timestamp(s) use '.' instead of ',' before the milliseconds")
        results.append(
            ValidationResult(
                rule_id="L2.subtitle.format",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if not fmt_problems else (ValidationStatus.FAIL if fmt_fail else ValidationStatus.WARNING),
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected="well-formed WebVTT" if ext == ".vtt" else "well-formed SubRip",
                actual=fmt_problems or "ok",
                message="Subtitle file format is well formed." if not fmt_problems else "Subtitle format: " + "; ".join(fmt_problems) + ".",
                requirement_source=src,
            )
        )

        # 6. Lines per cue
        max_lines = int(sub_req.get("max_lines", 2))
        tall = [{"cue": c["index"], "lines": len(c["lines"])} for c in valid_cues if len(c["lines"]) > max_lines]
        results.append(
            ValidationResult(
                rule_id="L2.subtitle.max_lines",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if not tall else ValidationStatus.WARNING,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected=f"<= {max_lines} lines per cue",
                actual=f"{len(tall)} cue(s) over the limit",
                message="All cues fit the line limit." if not tall else f"{len(tall)} cue(s) have more than {max_lines} lines.",
                evidence={"cues": tall[:10]},
                requirement_source=src,
            )
        )

        # 7. Reading speed (characters per second; spaces and punctuation count, line breaks do not)
        max_cps = float(sub_req.get("max_cps", 20))
        fast = []
        for c in valid_cues:
            dur = c["end"] - c["start"]
            chars = sum(len(visible_text(ln)) for ln in c["lines"])
            if dur > 0 and chars and chars / dur > max_cps + 1e-9:
                fast.append({"cue": c["index"], "cps": round(chars / dur, 1), "chars": chars, "seconds": round(dur, 3)})
        results.append(
            ValidationResult(
                rule_id="L2.subtitle.reading_speed",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if not fast else ValidationStatus.WARNING,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected=f"<= {max_cps:g} characters/second",
                actual=f"{len(fast)} cue(s) too fast" + (f", fastest {max(f['cps'] for f in fast)} cps" if fast else ""),
                message="Reading speed within limit." if not fast else f"{len(fast)} cue(s) are faster than {max_cps:g} characters per second; viewers cannot finish reading them.",
                evidence={"fast_cues": sorted(fast, key=lambda f: -f["cps"])[:10]},
                requirement_source=src,
                remediation_hint=None if not fast else "Shorten the text or extend the cue into the gap before the next one.",
            )
        )

        # 8. Cue duration
        min_dur = float(sub_req.get("min_duration_seconds", 5 / 6))
        max_dur = float(sub_req.get("max_duration_seconds", 7.0))
        short = [{"cue": c["index"], "seconds": round(c["end"] - c["start"], 3)} for c in valid_cues if 0 < c["end"] - c["start"] < min_dur - 1e-6]
        long_ = [{"cue": c["index"], "seconds": round(c["end"] - c["start"], 3)} for c in valid_cues if c["end"] - c["start"] > max_dur + 1e-6]
        results.append(
            ValidationResult(
                rule_id="L2.subtitle.cue_duration",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if not (short or long_) else ValidationStatus.WARNING,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected=f"{min_dur:.3g}s to {max_dur:g}s on screen",
                actual={"too_short": len(short), "too_long": len(long_)},
                message="All cue durations within limits." if not (short or long_) else f"{len(short)} cue(s) shorter than {min_dur:.3g}s, {len(long_)} longer than {max_dur:g}s.",
                evidence={"too_short": short[:10], "too_long": long_[:10]},
                requirement_source=src,
            )
        )

        # 9. Minimum gap between cues (opt-in, e.g. 2 frames = 0.083 s at 24 fps)
        if sub_req.get("min_gap_seconds") is not None:
            min_gap = float(sub_req["min_gap_seconds"])
            tight = []
            for a, b in zip(valid_cues, valid_cues[1:]):
                gap = b["start"] - a["end"]
                if -0.01 <= gap < min_gap - 1e-6:
                    tight.append({"after_cue": a["index"], "gap_seconds": round(max(gap, 0.0), 3)})
            results.append(
                ValidationResult(
                    rule_id="L2.subtitle.min_gap",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if not tight else ValidationStatus.WARNING,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected=f">= {min_gap:g}s between cues",
                    actual=f"{len(tight)} gap(s) too short",
                    message="Gaps between cues are long enough." if not tight else f"{len(tight)} gap(s) between cues are shorter than {min_gap:g}s; the change is hard to notice.",
                    evidence={"gaps": tight[:10]},
                    requirement_source=src,
                )
            )

        # 4. Subtitle duration vs companion video duration sync
        video_by_stem: Dict[str, float] = (context or {}).get("video_durations_by_stem", {})
        video_durations: List[float] = (context or {}).get("video_durations", [])
        if valid_cues and (video_by_stem or video_durations):
            max_cue_end = max(c["end"] for c in valid_cues)
            stem_low = Path(asset.file_path).stem.lower()
            matched_dur = next((d for vs, d in video_by_stem.items() if vs in stem_low or stem_low in vs), None)
            max_vid_dur = matched_dur if matched_dur is not None else min(video_durations)
            tol = float(sub_req.get("sync_tolerance_seconds", 0.5))
            ok = max_cue_end <= max_vid_dur + tol
            results.append(
                ValidationResult(
                    rule_id="L4.subtitle.video_duration_sync",
                    layer=4,
                    layer_name="Cross-Asset Consistency",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected=f"last cue end <= {max_vid_dur:.2f}s (+{tol}s)",
                    actual=f"{max_cue_end:.2f}s",
                    message=(
                        f"Subtitle end ({max_cue_end:.2f}s) aligns with video duration ({max_vid_dur:.2f}s)."
                        if ok
                        else f"Subtitle extends beyond video duration ({max_cue_end:.2f}s > {max_vid_dur:.2f}s)."
                    ),
                    requirement_source=src,
                )
            )

        return results
