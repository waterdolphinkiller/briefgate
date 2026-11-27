"""Layer 2 Validator: Audio Loudness (EBU R128 LUFS), True Peak & Silence (v2.0 Single-Pass Reuse)."""

from __future__ import annotations

from typing import Dict, List, Optional

from ..media_probe import run_single_pass_video_analysis
from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator


class AudioValidator(BaseValidator):
    name = "audio-validator"
    supported_types = ["video", "audio"]

    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        if asset.decode_error or not slot or not asset.audio_streams:
            return []

        audio_req = slot.requirements.get("audio") or {}
        if not audio_req:
            return []

        results: List[ValidationResult] = []
        src = slot.requirement_sources[0] if slot.requirement_sources else None
        primary = asset.audio_streams[0]

        # Sample rate check
        if "min_sample_rate" in audio_req and primary.get("sample_rate"):
            ok = int(primary["sample_rate"]) >= int(audio_req["min_sample_rate"])
            results.append(
                ValidationResult(
                    rule_id="L2.audio.sample_rate",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f">= {audio_req['min_sample_rate']} Hz",
                    actual=f"{primary['sample_rate']} Hz",
                    message=f"Audio sample rate {primary['sample_rate']} Hz.",
                    requirement_source=src,
                )
            )

        needs_audio_decode = any(
            k in audio_req for k in ("min_lufs", "max_lufs", "max_true_peak_db", "max_silence_seconds")
        )
        if not needs_audio_decode:
            return results

        # Reuse Single-Pass FFmpeg output computed by VideoValidator or cache!
        sp = asset.extra.get("single_pass_qc")
        cache = (context or {}).get("cache")
        if sp is None and cache is not None:
            sp = cache.get_single_pass_qc(asset.sha256)
        if sp is None:
            sp = run_single_pass_video_analysis(
                asset.file_path,
                has_audio=True,
                need_black=False,
                need_freeze=False,
                need_ebur128=any(k in audio_req for k in ("min_lufs", "max_lufs", "max_true_peak_db")),
                need_silence=("max_silence_seconds" in audio_req),
                silence_min_dur=float(audio_req.get("max_silence_seconds", 1.5)),
                duration_seconds=asset.duration_seconds,
            )
            asset.extra["single_pass_qc"] = sp
            if cache is not None:
                cache.put_single_pass_qc(asset.sha256, sp)

        lufs = sp.get("integrated_lufs")
        peak = sp.get("true_peak_db")

        if lufs is not None and ("min_lufs" in audio_req or "max_lufs" in audio_req):
            ok = True
            if "min_lufs" in audio_req and lufs < float(audio_req["min_lufs"]):
                ok = False
            if "max_lufs" in audio_req and lufs > float(audio_req["max_lufs"]):
                ok = False
            results.append(
                ValidationResult(
                    rule_id="L2.audio.loudness_lufs",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected={"min_lufs": audio_req.get("min_lufs"), "max_lufs": audio_req.get("max_lufs")},
                    actual=lufs,
                    message=f"Integrated loudness is {lufs} LUFS.",
                    evidence={"integrated_lufs": lufs, "true_peak_db": peak},
                    requirement_source=src,
                    remediation_hint=None if ok else "Normalize audio with ffmpeg loudnorm filter.",
                )
            )

        if peak is not None and "max_true_peak_db" in audio_req:
            ok = peak <= float(audio_req["max_true_peak_db"])
            results.append(
                ValidationResult(
                    rule_id="L2.audio.true_peak",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f"<= {audio_req['max_true_peak_db']} dBTP",
                    actual=f"{peak} dBTP",
                    message=f"Audio True Peak is {peak} dBTP.",
                    evidence={"integrated_lufs": lufs, "true_peak_db": peak},
                    requirement_source=src,
                )
            )

        if "max_silence_seconds" in audio_req:
            silences = sp.get("silence_segments", [])
            ok = len(silences) == 0
            results.append(
                ValidationResult(
                    rule_id="L2.audio.no_prolonged_silence",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.WARNING,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f"no silence >= {audio_req['max_silence_seconds']}s",
                    actual=f"{len(silences)} silent segment(s)",
                    message="No prolonged silence detected." if ok else f"Detected {len(silences)} prolonged silence segment(s).",
                    evidence={"silence_segments": silences},
                    requirement_source=src,
                )
            )

        return results
