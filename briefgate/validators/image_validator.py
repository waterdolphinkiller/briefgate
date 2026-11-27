"""Layer 2 & 3 Validator: Image Technical & Content Compliance."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PIL import Image

from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator


def _parse_ratio(ar: str) -> Optional[float]:
    if ":" not in ar:
        return None
    a, b = ar.split(":", 1)
    try:
        return float(a) / float(b)
    except (ValueError, ZeroDivisionError):
        return None


def _decode_qr_codes(path: Path) -> List[str]:
    try:
        from pyzbar.pyzbar import decode as zbar_decode  # type: ignore

        with Image.open(path) as img:
            decoded = zbar_decode(img)
            return [d.data.decode("utf-8", errors="replace") for d in decoded]
    except Exception:
        return []


class ImageValidator(BaseValidator):
    name = "image-validator"
    supported_types = ["image"]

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

        # Format check
        allowed_fmts = [f.lower() for f in (reqs.get("format") or {}).get("allowed", [])]
        if allowed_fmts:
            actual_fmt = (asset.container or asset.extension).lower()
            norm_allowed = set(allowed_fmts)
            if "jpg" in norm_allowed:
                norm_allowed.add("jpeg")
            if "jpeg" in norm_allowed:
                norm_allowed.add("jpg")
            passed = actual_fmt in norm_allowed
            results.append(
                ValidationResult(
                    rule_id="L2.image.format",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if passed else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=allowed_fmts,
                    actual=actual_fmt,
                    message=f"Image format '{actual_fmt}' {'matches' if passed else 'not in'} allowed {allowed_fmts}.",
                    requirement_source=src,
                )
            )

        # Resolution check
        res_req = reqs.get("resolution") or {}
        if res_req and asset.width and asset.height:
            ok = True
            if "width" in res_req and asset.width != res_req["width"]:
                ok = False
            if "height" in res_req and asset.height != res_req["height"]:
                ok = False
            if "min_width" in res_req and asset.width < res_req["min_width"]:
                ok = False
            if "min_height" in res_req and asset.height < res_req["min_height"]:
                ok = False
            results.append(
                ValidationResult(
                    rule_id="L2.image.resolution",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=res_req,
                    actual={"width": asset.width, "height": asset.height},
                    message=f"Image resolution {asset.width}x{asset.height} {'meets' if ok else 'violates'} {res_req}.",
                    requirement_source=src,
                    remediation_hint=None if ok else "Safe-resize image to target dimensions.",
                )
            )

        # Aspect ratio check
        ar_req = reqs.get("aspect_ratio") or {}
        if ar_req.get("value") and asset.width and asset.height:
            target = _parse_ratio(ar_req["value"])
            tol = float(ar_req.get("tolerance", 0.03))
            actual_r = asset.width / asset.height
            ok = target is not None and abs(actual_r - target) / target <= tol
            results.append(
                ValidationResult(
                    rule_id="L2.image.aspect_ratio",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=ar_req["value"],
                    actual=asset.aspect_ratio,
                    message=f"Image aspect ratio {asset.aspect_ratio} ({actual_r:.3f}) vs expected {ar_req['value']}.",
                    requirement_source=src,
                )
            )

        # Color mode check (catches CMYK JPGs for digital ad delivery)
        cm_req = reqs.get("color_mode") or {}
        allowed_modes = cm_req.get("allowed") or ["RGB", "RGBA"]
        if asset.color_mode:
            ok = asset.color_mode in allowed_modes
            results.append(
                ValidationResult(
                    rule_id="L2.image.color_mode",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=allowed_modes,
                    actual=asset.color_mode,
                    message=f"Color mode is {asset.color_mode} (allowed: {allowed_modes}).",
                    requirement_source=src,
                    remediation_hint=None if ok else "Convert color mode to RGB.",
                )
            )

        # File size check
        fs_req = reqs.get("file_size") or {}
        if "max_mb" in fs_req:
            actual_mb = round(asset.file_size_bytes / (1024 * 1024), 4)
            ok = actual_mb <= float(fs_req["max_mb"])
            results.append(
                ValidationResult(
                    rule_id="L2.image.file_size",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=f"<= {fs_req['max_mb']} MB",
                    actual=f"{actual_mb} MB",
                    message=f"File size {actual_mb} MB vs limit {fs_req['max_mb']} MB.",
                    requirement_source=src,
                    remediation_hint=None if ok else "Compress image to meet size budget.",
                )
            )

        # Layer 3: Content Compliance (OCR, banned words, QR code, Logo review)
        content_req = reqs.get("content") or {}
        ocr_upper = (asset.ocr_text or "").upper()

        for req_txt in content_req.get("required_text", []):
            found = req_txt.upper() in ocr_upper
            # Strict rule: OCR/AI checks require human confirmation if unverified or missing
            results.append(
                ValidationResult(
                    rule_id=f"L3.content.required_text.{req_txt}",
                    layer=3,
                    layer_name="Content Compliance",
                    status=ValidationStatus.REVIEW_REQUIRED if (found or not asset.ocr_text) else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected=req_txt,
                    actual=asset.ocr_text[:160] if asset.ocr_text else "<no OCR text>",
                    message=f"Required copy '{req_txt}' {'detected via OCR (confirm visually)' if found else 'not found in OCR text'}.",
                    requirement_source=src,
                    confidence=0.82 if found else 0.75,
                    requires_human_confirmation=True,
                )
            )

        for banned in content_req.get("banned_words", []):
            if banned.upper() in ocr_upper:
                results.append(
                    ValidationResult(
                        rule_id=f"L3.content.banned_word.{banned}",
                        layer=3,
                        layer_name="Content Compliance",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot.id,
                        expected=f"absent: {banned}",
                        actual=banned,
                        message=f"Prohibited copy '{banned}' detected via OCR.",
                        requirement_source=src,
                        confidence=0.85,
                        requires_human_confirmation=True,
                    )
                )

        if content_req.get("require_qr_code"):
            qrs = _decode_qr_codes(Path(asset.file_path))
            results.append(
                ValidationResult(
                    rule_id="L3.content.qr_code",
                    layer=3,
                    layer_name="Content Compliance",
                    status=ValidationStatus.PASS if qrs else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected="readable QR code",
                    actual=qrs or "none",
                    message=f"QR code {'decoded: ' + qrs[0] if qrs else 'not detected'}.",
                    evidence={"qr_payloads": qrs},
                    requirement_source=src,
                )
            )

        if content_req.get("require_logo_review"):
            # Never auto-PASS visual brand/logo judgment without human review
            results.append(
                ValidationResult(
                    rule_id="L3.content.logo_review",
                    layer=3,
                    layer_name="Content Compliance",
                    status=ValidationStatus.REVIEW_REQUIRED,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot.id,
                    expected="approved brand logo placement",
                    actual="pending visual confirmation",
                    message="Brand logo placement requires human visual confirmation.",
                    requirement_source=src,
                    confidence=0.0,
                    requires_human_confirmation=True,
                )
            )

        return results
