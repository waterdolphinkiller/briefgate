"""Layer 2 & 3 Validator: Video Technical & Visual QC (v2.0 Single-Pass FFmpeg Filtergraph + Cache)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..color_qc import check_color
from ..media_probe import run_single_pass_video_analysis
from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator
from ..rule_evaluator import evaluate_rule


def _get_or_run_single_pass(
    asset: AssetMetadata,
    slot: DeliverableSlot,
    context: Optional[Dict] = None,
) -> Dict[str, Any]:
    """Compute black/freeze/ebur128/silence ONCE per video and share across Video + Audio validators."""
    if "single_pass_qc" in asset.extra:
        return asset.extra["single_pass_qc"]

    cache = (context or {}).get("cache")
    if cache is not None:
        cached = cache.get_single_pass_qc(asset.sha256)
        if cached is not None:
            asset.extra["single_pass_qc"] = cached
            return cached

    vqc = slot.requirements.get("video_qc") or {}
    aud = slot.requirements.get("audio") or {}
    analysis = run_single_pass_video_analysis(
        asset.file_path,
        has_audio=len(asset.audio_streams) > 0,
        need_black=bool(vqc.get("no_black_frames")),
        need_freeze=bool(vqc.get("no_freeze_frames")),
        need_ebur128=any(k in aud for k in ("min_lufs", "max_lufs", "max_true_peak_db")),
        need_silence=("max_silence_seconds" in aud),
        silence_min_dur=float(aud.get("max_silence_seconds", 1.5)),
        duration_seconds=asset.duration_seconds,
    )
    asset.extra["single_pass_qc"] = analysis
    if cache is not None:
        cache.put_single_pass_qc(asset.sha256, analysis)
    return analysis


class VideoValidator(BaseValidator):
    name = "video-validator"
    supported_types = ["video"]

    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        if asset.decode_error or not slot:
            return []

        results: List[ValidationResult] = []
        reqs = slot.requirements
        src = slot.requirement_sources[0] if slot.requirement_sources else None

        # Declarative metadata checks powered by shared rule_evaluator
        if (reqs.get("container") or {}).get("allowed"):
            ev = evaluate_rule(asset, "container.allowed", reqs["container"]["allowed"])
            results.append(
                ValidationResult(
                    rule_id="L2.video.container",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ev.passed else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=ev.expected,
                    actual=ev.actual,
                    message=ev.message,
                    requirement_source=src,
                    remediation_hint=None if ev.passed else f"Remux or transcode to {reqs['container']['allowed'][0]}.",
                )
            )

        if (reqs.get("codec") or {}).get("allowed") and asset.codec:
            ev = evaluate_rule(asset, "codec.allowed", reqs["codec"]["allowed"])
            results.append(
                ValidationResult(
                    rule_id="L2.video.codec",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ev.passed else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=ev.expected,
                    actual=ev.actual,
                    message=ev.message,
                    requirement_source=src,
                    remediation_hint=None if ev.passed else "Re-encode video using libx264 (H.264).",
                )
            )

        if (reqs.get("aspect_ratio") or {}).get("value") and asset.width and asset.height:
            ev = evaluate_rule(asset, "aspect_ratio.value", reqs["aspect_ratio"]["value"])
            results.append(
                ValidationResult(
                    rule_id="L2.video.aspect_ratio",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ev.passed else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=ev.expected,
                    actual=ev.actual,
                    message=ev.message,
                    requirement_source=src,
                )
            )

        res_req = reqs.get("resolution") or {}
        if res_req and asset.width and asset.height:
            ok = all(
                evaluate_rule(asset, f"resolution.{k}", v).passed is not False
                for k, v in res_req.items()
                if k in ("width", "height", "min_width", "min_height")
            )
            results.append(
                ValidationResult(
                    rule_id="L2.video.resolution",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=res_req,
                    actual={"width": asset.width, "height": asset.height},
                    message=f"Video resolution {asset.width}x{asset.height} vs {res_req}.",
                    requirement_source=src,
                )
            )

        dur_req = reqs.get("duration") or {}
        if dur_req and asset.duration_seconds is not None:
            ok = all(
                evaluate_rule(asset, f"duration.{k}", v).passed is not False
                for k, v in dur_req.items()
                if k in ("min_seconds", "max_seconds")
            )
            results.append(
                ValidationResult(
                    rule_id="L2.video.duration",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=dur_req,
                    actual=round(asset.duration_seconds, 2),
                    message=f"Video duration {asset.duration_seconds:.2f}s vs requirement {dur_req}.",
                    requirement_source=src,
                    remediation_hint=None if ok else "Trim or re-export cutdown within required duration.",
                )
            )

        fps_req = reqs.get("fps") or {}
        if fps_req and asset.fps is not None:
            ok = all(
                evaluate_rule(asset, f"fps.{k}", v).passed is not False
                for k, v in fps_req.items()
                if k in ("min", "max")
            )
            results.append(
                ValidationResult(
                    rule_id="L2.video.fps",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=fps_req,
                    actual=asset.fps,
                    message=f"Video frame rate {asset.fps} fps vs {fps_req}.",
                    requirement_source=src,
                )
            )
            if fps_req.get("cfr_required"):
                ev_cfr = evaluate_rule(asset, "fps.cfr_required", True)
                results.append(
                    ValidationResult(
                        rule_id="L2.video.cfr",
                        layer=2,
                        layer_name="Technical Compliance",
                        status=ValidationStatus.PASS if ev_cfr.passed else ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot.id,
                        expected="CFR (Constant Frame Rate)",
                        actual=ev_cfr.actual,
                        message="Constant frame rate verified." if ev_cfr.passed else "Variable Frame Rate (VFR) detected.",
                        requirement_source=src,
                        remediation_hint=None if ev_cfr.passed else "Transcode with -vsync cfr.",
                    )
                )

        # Rotation tag check
        vqc_req = reqs.get("video_qc") or {}
        if vqc_req.get("no_rotation_tag") or asset.rotation != 0:
            rot_ok = asset.rotation == 0
            results.append(
                ValidationResult(
                    rule_id="L2.video.rotation_tag",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if rot_ok else (
                        ValidationStatus.FAIL if vqc_req.get("no_rotation_tag") else ValidationStatus.WARNING
                    ),
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected="0 deg rotation metadata",
                    actual=f"{asset.rotation} deg",
                    message="No rotation metadata flag." if rot_ok else f"Non-zero rotation tag ({asset.rotation}°) may cause display mismatch.",
                    requirement_source=src,
                )
            )

        # Colour space / HDR (requirement block `color:` plus always-on sanity checks)
        try:
            color_findings = check_color(asset, reqs.get("color"))
        except ValueError as exc:
            color_findings = [{"rule_id": "L2.video.color.config", "status": "BLOCKED_UNKNOWN", "expected": reqs.get("color"),
                               "actual": None, "message": f"Invalid color requirement: {exc}", "hint": None}]
        for f in color_findings:
            results.append(
                ValidationResult(
                    rule_id=f["rule_id"],
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus(f["status"]),
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f["expected"],
                    actual=f["actual"],
                    message=f["message"],
                    requirement_source=src,
                    remediation_hint=f["hint"],
                    requires_human_confirmation=f["status"] == "REVIEW_REQUIRED",
                )
            )

        # Single-Pass FFmpeg Combined Analysis (shared with AudioValidator!)
        aud_req = reqs.get("audio") or {}
        needs_decode = (
            bool(vqc_req.get("no_black_frames"))
            or bool(vqc_req.get("no_freeze_frames"))
            or (
                len(asset.audio_streams) > 0
                and any(k in aud_req for k in ("min_lufs", "max_lufs", "max_true_peak_db", "max_silence_seconds"))
            )
        )
        if needs_decode:
            sp = _get_or_run_single_pass(asset, slot, context=context)
            if vqc_req.get("no_black_frames"):
                blacks = sp["black_segments"]
                ok = len(blacks) == 0
                results.append(
                    ValidationResult(
                        rule_id="L2.video.no_black_frames",
                        layer=2,
                        layer_name="Technical Compliance",
                        status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot.id,
                        expected="0 black segments",
                        actual=f"{len(blacks)} black segment(s)",
                        message="No black segments detected." if ok else f"Detected {len(blacks)} black segment(s).",
                        evidence={"black_segments": blacks},
                        requirement_source=src,
                    )
                )
            if vqc_req.get("no_freeze_frames"):
                freezes = sp["freeze_segments"]
                ok = len(freezes) == 0
                results.append(
                    ValidationResult(
                        rule_id="L2.video.no_freeze_frames",
                        layer=2,
                        layer_name="Technical Compliance",
                        status=ValidationStatus.PASS if ok else ValidationStatus.WARNING,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot.id,
                        expected="0 freeze segments",
                        actual=f"{len(freezes)} freeze segment(s)",
                        message="No prolonged frozen frames detected." if ok else f"Detected {len(freezes)} frozen frame segment(s).",
                        evidence={"freeze_segments": freezes},
                        requirement_source=src,
                    )
                )

        # Audio presence check
        if aud_req.get("required"):
            has_audio = len(asset.audio_streams) > 0
            results.append(
                ValidationResult(
                    rule_id="L2.video.audio_present",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if has_audio else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=">= 1 audio stream",
                    actual=len(asset.audio_streams),
                    message=f"Found {len(asset.audio_streams)} audio stream(s)." if has_audio else "Required audio track is missing.",
                    requirement_source=src,
                )
            )

        # Subtitle presence check
        sub_req = reqs.get("subtitles") or {}
        if sub_req.get("required"):
            sidecars = (context or {}).get("subtitle_assets", [])
            ok = len(asset.subtitle_streams) > 0 or len(sidecars) > 0
            results.append(
                ValidationResult(
                    rule_id="L2.video.subtitles_present",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f"subtitles present ({sub_req.get('language') or 'any'})",
                    actual={"embedded_streams": len(asset.subtitle_streams), "sidecar_files": len(sidecars)},
                    message="Subtitles verified (embedded or sidecar)." if ok else "Required subtitles missing.",
                    requirement_source=src,
                )
            )

        if "max_mb" in (reqs.get("file_size") or {}):
            ev_fs = evaluate_rule(asset, "file_size.max_mb", reqs["file_size"]["max_mb"])
            results.append(
                ValidationResult(
                    rule_id="L2.video.file_size",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ev_fs.passed else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f"<= {ev_fs.expected} MB",
                    actual=f"{ev_fs.actual} MB",
                    message=ev_fs.message,
                    requirement_source=src,
                )
            )

        return results
