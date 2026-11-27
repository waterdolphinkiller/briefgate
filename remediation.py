"""Module 07: Auto Remediation Engine with Mandatory Post-Fix Re-Validation."""

from __future__ import annotations

import re
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image

from .asset_intelligence import inspect_asset
from .manifest import Manifest
from .models import DeliverableSlot, ValidationResult, ValidationStatus
from .qc_engine import QCEngine


@dataclass
class RemediationAction:
    asset_path: str
    output_path: str
    action_type: str  # convert_rgb, resize_image, compress_image, rename_file, ffmpeg_command
    executed: bool
    details: str
    revalidation_passed: Optional[bool] = None
    revalidation_results: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "asset_path": self.asset_path,
            "output_path": self.output_path,
            "action_type": self.action_type,
            "executed": self.executed,
            "details": self.details,
            "revalidation_passed": self.revalidation_passed,
            "revalidation_results": self.revalidation_results,
        }


class AutoRemediator:
    """Safely fixes deterministic technical defects and ALWAYS re-runs QC rules afterwards."""

    def __init__(self, qc_engine: Optional[QCEngine] = None) -> None:
        self.qc_engine = qc_engine or QCEngine()

    def remediate_asset(
        self,
        asset_path: str | Path,
        slot: DeliverableSlot,
        output_dir: str | Path,
        failed_results: List[ValidationResult],
        dry_run: bool = False,
    ) -> List[RemediationAction]:
        src = Path(asset_path)
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        actions: List[RemediationAction] = []

        rule_ids = {r.rule_id for r in failed_results if r.status == ValidationStatus.FAIL}
        working_path = src

        # 1. Image remediation: CMYK->RGB, resize, compress
        image_fix_rules = {"L2.image.color_mode", "L2.image.resolution", "L2.image.file_size"}
        if rule_ids & image_fix_rules and src.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            out_path = out_dir / src.name
            if not dry_run:
                try:
                    img_ctx = Image.open(src)
                except Exception as exc:
                    actions.append(
                        RemediationAction(
                            asset_path=str(src),
                            output_path=str(out_path),
                            action_type="image_auto_fix",
                            executed=False,
                            details=f"Skipped unreadable/corrupt image: {exc}",
                            revalidation_passed=False,
                        )
                    )
                    return actions
                with img_ctx as img:
                    fixed = img
                    fixes_applied: List[str] = []

                    if "L2.image.color_mode" in rule_ids and fixed.mode not in ("RGB", "RGBA"):
                        fixed = fixed.convert("RGB")
                        fixes_applied.append(f"converted {img.mode}->RGB")

                    res_req = slot.requirements.get("resolution") or {}
                    if "L2.image.resolution" in rule_ids and res_req.get("width") and res_req.get("height"):
                        tw, th = int(res_req["width"]), int(res_req["height"])
                        fixed = fixed.resize((tw, th), Image.Resampling.LANCZOS)
                        fixes_applied.append(f"resized to {tw}x{th}")

                    save_kwargs: Dict[str, Any] = {}
                    if out_path.suffix.lower() in (".jpg", ".jpeg"):
                        if fixed.mode == "RGBA":
                            fixed = fixed.convert("RGB")
                        save_kwargs = {"quality": 85, "optimize": True}
                        if "L2.image.file_size" in rule_ids:
                            save_kwargs["quality"] = 72
                            fixes_applied.append("compressed JPEG quality=72")
                    fixed.save(out_path, **save_kwargs)
                working_path = out_path

                # MANDATORY RE-VALIDATION (never assume PASS!)
                re_meta = inspect_asset(out_path)
                re_results = []
                for v in self.qc_engine.registry.get_for_type(re_meta.media_type):
                    re_results.extend(v.validate(re_meta, slot))
                re_passed = all(r.status != ValidationStatus.FAIL for r in re_results)

                actions.append(
                    RemediationAction(
                        asset_path=str(src),
                        output_path=str(out_path),
                        action_type="image_auto_fix",
                        executed=True,
                        details=", ".join(fixes_applied) or "re-saved image",
                        revalidation_passed=re_passed,
                        revalidation_results=[r.to_dict() for r in re_results],
                    )
                )
            else:
                actions.append(
                    RemediationAction(
                        asset_path=str(src),
                        output_path=str(out_path),
                        action_type="image_auto_fix",
                        executed=False,
                        details=f"[dry-run] Would fix rules: {sorted(rule_ids & image_fix_rules)}",
                    )
                )

        # 2. Naming convention standardization
        if "L5.contract.naming_convention" in rule_ids:
            template = (slot.requirements.get("naming") or {}).get("template")
            if template:
                ext = working_path.suffix.lstrip(".")
                new_name = (
                    template.replace("{slot}", slot.id)
                    .replace("{platform}", slot.platform or "Generic")
                    .replace("{language}", slot.language or "en")
                    .replace("{market}", slot.market or "GLOBAL")
                    .replace("{version}", "v1")
                )
                if not new_name.endswith(f".{ext}"):
                    new_name = f"{new_name}.{ext}"
                new_name = Path(new_name.replace("\\", "/")).name
                renamed_path = out_dir / new_name
                if not dry_run:
                    if working_path.resolve() != renamed_path.resolve():
                        shutil.copy2(working_path, renamed_path)
                    pat = (slot.requirements.get("naming") or {}).get("pattern")
                    rename_ok = bool(re.match(pat, new_name)) if pat else True
                    actions.append(
                        RemediationAction(
                            asset_path=str(working_path),
                            output_path=str(renamed_path),
                            action_type="rename_file",
                            executed=True,
                            details=f"Standardized filename to {new_name}",
                            revalidation_passed=rename_ok,
                        )
                    )
                else:
                    actions.append(
                        RemediationAction(
                            asset_path=str(working_path),
                            output_path=str(renamed_path),
                            action_type="rename_file",
                            executed=False,
                            details=f"[dry-run] Would rename to {new_name}",
                        )
                    )

        # 3. Video transcode / audio loudnorm command generation (non-destructive task recommendation)
        video_fix_rules = {"L2.video.codec", "L2.video.container", "L2.video.cfr", "L2.audio.loudness_lufs"}
        if rule_ids & video_fix_rules:
            out_vid = out_dir / f"{src.stem}_fixed.mp4"
            cmd_parts = ["ffmpeg", "-y", "-i", str(src), "-c:v", "libx264", "-pix_fmt", "yuv420p"]
            if "L2.video.cfr" in rule_ids:
                cmd_parts.extend(["-vsync", "cfr", "-r", "30"])
            if "L2.audio.loudness_lufs" in rule_ids:
                cmd_parts.extend(["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"])
            cmd_parts.extend(["-c:a", "aac", "-b:a", "192k", str(out_vid)])
            actions.append(
                RemediationAction(
                    asset_path=str(src),
                    output_path=str(out_vid),
                    action_type="ffmpeg_reencode_plan",
                    executed=False,
                    details="Recommended FFmpeg command: " + " ".join(shlex.quote(c) for c in cmd_parts),
                )
            )

        return actions
