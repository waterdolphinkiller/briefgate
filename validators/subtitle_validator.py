"""Layer 2/3/4 Validator: SRT & VTT Subtitle QA (Syntax, Timing, Overlaps, Line Length, Video Sync)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator

TIME_RE = re.compile(
    r"(?:(\d{2}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{2}):)?(\d{2}):(\d{2})[,.](\d{3})"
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
        m = TIME_RE.search(lines[time_line_idx])
        if not m:
            cues.append({"index": idx, "invalid_timestamp": lines[time_line_idx], "text": ""})
            continue
        start = _to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))
        body_lines = lines[time_line_idx + 1 :]
        cues.append(
            {
                "index": idx,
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
            if len(re.sub(r"<[^>]+>", "", ln)) > max_chars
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
