"""Layer 1 & 2 Validator: Document Integrity (PDF page count, DOCX & XLSX structure)."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from ..models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from ..plugin_sdk import BaseValidator


class DocumentValidator(BaseValidator):
    name = "document-validator"
    supported_types = ["document"]

    def validate(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        context: Optional[Dict] = None,
    ) -> List[ValidationResult]:
        results: List[ValidationResult] = []
        p = Path(asset.file_path)
        ext = p.suffix.lower()
        slot_id = slot.id if slot else None
        doc_req = (slot.requirements.get("document") or {}) if slot else {}

        if ext == ".pdf":
            try:
                from pypdf import PdfReader

                reader = PdfReader(str(p))
                pages = len(reader.pages)
                results.append(
                    ValidationResult(
                        rule_id="L1.document.pdf_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.PASS,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid PDF",
                        actual=f"{pages} page(s)",
                        message=f"PDF parsed cleanly ({pages} page(s)).",
                    )
                )
                if "min_pages" in doc_req or "max_pages" in doc_req:
                    ok = True
                    if "min_pages" in doc_req and pages < int(doc_req["min_pages"]):
                        ok = False
                    if "max_pages" in doc_req and pages > int(doc_req["max_pages"]):
                        ok = False
                    results.append(
                        ValidationResult(
                            rule_id="L2.document.page_count",
                            layer=2,
                            layer_name="Technical Compliance",
                            status=ValidationStatus.PASS if ok else ValidationStatus.FAIL,
                            asset_path=asset.file_path,
                            asset_sha256=asset.sha256,
                            slot_id=slot_id,
                            expected=doc_req,
                            actual=pages,
                            message=f"PDF page count {pages} vs requirement {doc_req}.",
                        )
                    )
            except Exception as exc:
                results.append(
                    ValidationResult(
                        rule_id="L1.document.pdf_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid PDF",
                        actual=str(exc),
                        message=f"Corrupt or unreadable PDF: {exc}",
                    )
                )

        elif ext == ".docx":
            try:
                import docx

                d = docx.Document(str(p))
                results.append(
                    ValidationResult(
                        rule_id="L1.document.docx_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.PASS,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid DOCX",
                        actual=f"{len(d.paragraphs)} paragraphs",
                        message="DOCX structure verified.",
                    )
                )
            except Exception as exc:
                results.append(
                    ValidationResult(
                        rule_id="L1.document.docx_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid DOCX",
                        actual=str(exc),
                        message=f"Corrupt DOCX: {exc}",
                    )
                )

        elif ext in (".xlsx", ".xlsm"):
            try:
                import openpyxl

                wb = openpyxl.load_workbook(str(p), read_only=True)
                sheets = wb.sheetnames
                wb.close()
                results.append(
                    ValidationResult(
                        rule_id="L1.document.xlsx_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.PASS,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid XLSX",
                        actual=f"{len(sheets)} sheet(s)",
                        message=f"XLSX structure verified ({len(sheets)} sheet(s)).",
                    )
                )
            except Exception as exc:
                results.append(
                    ValidationResult(
                        rule_id="L1.document.xlsx_readable",
                        layer=1,
                        layer_name="File Integrity",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot_id,
                        expected="valid XLSX",
                        actual=str(exc),
                        message=f"Corrupt XLSX: {exc}",
                    )
                )

        return results
