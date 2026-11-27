"""Layer 1/2/3 Validator: HTML5 Ad Bundle Validator (index.html, clickTag, ad.size, payload KB, external scripts)."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator


class HTML5Validator(BaseValidator):
    name = "html5-validator"
    supported_types = ["html5"]

    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        results: List[ValidationResult] = []
        p = Path(asset.file_path)
        slot_id = slot.id if slot else None
        h5_req = (slot.requirements.get("html5") or {}) if slot else {}

        html_content = ""
        has_index = False

        if p.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(p, "r") as zf:
                    names = zf.namelist()
                    unsafe_entries = [n for n in names if n.startswith("/") or ".." in Path(n.replace("\\", "/")).parts]
                    if unsafe_entries:
                        results.append(
                            ValidationResult(
                                rule_id="L1.html5.zip_slip_safe",
                                layer=1,
                                layer_name="File Integrity",
                                status=ValidationStatus.FAIL,
                                asset_path=asset.file_path,
                                asset_sha256=asset.sha256,
                                slot_id=slot_id,
                                expected="relative paths inside archive",
                                actual=unsafe_entries,
                                message=f"Zip Slip path traversal entries detected: {unsafe_entries}",
                            )
                        )
                    idx_file = next((n for n in names if n.lower().endswith("index.html")), None)
                    has_index = idx_file is not None
                    if idx_file:
                        html_content = zf.read(idx_file).decode("utf-8", errors="replace")
            except Exception as exc:
                results.append(
                    ValidationResult(
                        rule_id="L1.html5.zip_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid HTML5 ZIP bundle",
                        actual=str(exc),
                        message=f"Unable to read HTML5 ZIP bundle: {exc}",
                    )
                )
                return results
        else:
            has_index = True
            html_content = p.read_text(encoding="utf-8", errors="replace")

        results.append(
            ValidationResult(
                rule_id="L2.html5.index_present",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if has_index else ValidationStatus.FAIL,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected="index.html present",
                actual=has_index,
                message="index.html located in HTML5 bundle." if has_index else "Missing index.html in HTML5 bundle.",
            )
        )

        # Payload KB budget
        max_kb = float(h5_req.get("max_zip_kb", 150))
        actual_kb = round(asset.file_size_bytes / 1024.0, 2)
        ok_size = actual_kb <= max_kb
        results.append(
            ValidationResult(
                rule_id="L2.html5.payload_size",
                layer=2,
                layer_name="Technical Compliance",
                status=ValidationStatus.PASS if ok_size else ValidationStatus.FAIL,
                asset_path=asset.file_path,
                asset_sha256=asset.sha256,
                slot_id=slot_id,
                expected=f"<= {max_kb} KB",
                actual=f"{actual_kb} KB",
                message=f"HTML5 payload size {actual_kb} KB vs limit {max_kb} KB.",
            )
        )

        # clickTag check
        if h5_req.get("require_click_tag", True):
            has_clicktag = bool(re.search(r"\bclickTag\b", html_content, re.I))
            results.append(
                ValidationResult(
                    rule_id="L2.html5.click_tag",
                    layer=2,
                    layer_name="Technical Compliance",
                    status=ValidationStatus.PASS if has_clicktag else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="clickTag variable defined",
                    actual=has_clicktag,
                    message="clickTag found." if has_clicktag else "Missing clickTag definition in HTML5 ad.",
                )
            )

        # External script safety check
        if h5_req.get("disallow_external_scripts") and has_index:
            ext_scripts = re.findall(r'<script[^>]+src\s*=\s*["\']?((?:https?:)?//[^"\'\s>]+)', html_content, re.I)
            ok_ext = len(ext_scripts) == 0
            results.append(
                ValidationResult(
                    rule_id="L3.html5.no_external_scripts",
                    layer=3,
                    layer_name="Content Compliance",
                    status=ValidationStatus.PASS if ok_ext else ValidationStatus.FAIL,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=slot_id,
                    expected="0 external script URLs",
                    actual=ext_scripts,
                    message="No disallowed external scripts." if ok_ext else f"Found external scripts: {ext_scripts}",
                )
            )

        return results
