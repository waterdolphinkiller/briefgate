"""Layer 1 Validator: File Integrity (corruption, completeness, MIME vs extension, duplicates, safety)."""

from __future__ import annotations

from typing import Dict, List, Optional

from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator

EXPECTED_MIME_PREFIXES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
    "mp4": "video/mp4",
    "mov": "video/quicktime",
    "pdf": "application/pdf",
    "zip": "application/zip",
    "wav": "audio/x-wav",
    "mp3": "audio/mpeg",
}

DANGEROUS_EXTENSIONS = {"exe", "bat", "cmd", "sh", "ps1", "dll", "msi", "scr"}
DANGEROUS_MIMES = {"application/x-dosexec", "application/x-executable", "application/x-mach-binary", "application/x-msdownload", "application/x-sh"}


class FileIntegrityValidator(BaseValidator):
    name = "integrity-validator"
    supported_types = []  # applies to all assets

    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        results: List[ValidationResult] = []
        slot_id = slot.id if slot else None

        # 1. Zero-byte check
        if asset.file_size_bytes == 0:
            results.append(
                ValidationResult(
                    rule_id="L1.file.non_empty",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="> 0 bytes",
                    actual=0,
                    message="File is empty (0 bytes).",
                )
            )
        else:
            results.append(
                ValidationResult(
                    rule_id="L1.file.non_empty",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.PASS,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="> 0 bytes",
                    actual=asset.file_size_bytes,
                    message=f"File size verified ({asset.file_size_bytes} bytes).",
                )
            )

        # 2. Decode / corruption check
        if asset.decode_error:
            results.append(
                ValidationResult(
                    rule_id="L1.file.decodable",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="valid decodable file",
                    actual=asset.decode_error,
                    message=f"File appears corrupted or unreadable: {asset.decode_error}",
                )
            )
        else:
            results.append(
                ValidationResult(
                    rule_id="L1.file.decodable",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.PASS,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="valid decodable file",
                    actual="ok",
                    message="File decoded cleanly without structural corruption.",
                )
            )

        # 3. Missing extension or MIME/extension mismatch
        ext = asset.extension.lower()
        if not ext:
            results.append(
                ValidationResult(
                    rule_id="L1.file.extension_present",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.WARNING,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="file extension matching MIME",
                    actual=f"missing extension (detected {asset.detected_mime})",
                    message=f"File has no extension; detected MIME type is {asset.detected_mime}.",
                    remediation_hint="Append canonical file extension matching detected MIME.",
                )
            )
        elif ext in EXPECTED_MIME_PREFIXES:
            expected_mime = EXPECTED_MIME_PREFIXES[ext]
            actual_mime = asset.detected_mime.lower()
            compatible = (
                actual_mime == expected_mime
                or (ext == "wav" and "wav" in actual_mime)
                or (ext == "mov" and actual_mime in ("video/quicktime", "video/mp4"))
                or (ext == "mp4" and actual_mime in ("video/mp4", "application/mp4"))
            )
            if not compatible and actual_mime != "application/octet-stream":
                results.append(
                    ValidationResult(
                        rule_id="L1.file.mime_matches_extension",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected=expected_mime,
                        actual=actual_mime,
                        message=f"Extension '.{ext}' does not match detected MIME '{actual_mime}'.",
                    )
                )

        # 4. Security check for executable extensions
        if ext in DANGEROUS_EXTENSIONS or asset.detected_mime.lower() in DANGEROUS_MIMES:
            results.append(
                ValidationResult(
                    rule_id="L1.file.security_safe_type",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="non-executable creative asset",
                    actual=ext,
                    message=f"Potentially unsafe executable file extension '.{ext}' detected.",
                )
            )

        # 5. Duplicate hash check across project
        hash_map: Dict[str, List[str]] = (context or {}).get("hash_map", {})
        dupes = [p for p in hash_map.get(asset.sha256, []) if p != asset.file_path]
        if dupes:
            results.append(
                ValidationResult(
                    rule_id="L1.file.no_duplicates",
                    layer=1,
                    layer_name="File Integrity",
                    status=ValidationStatus.WARNING,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="unique asset content",
                    actual=dupes,
                    message=f"Duplicate content detected (identical SHA-256 to {len(dupes)} other file(s)).",
                    evidence={"duplicate_paths": dupes},
                )
            )

        return results
