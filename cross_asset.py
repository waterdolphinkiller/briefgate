"""Module 05: Cross-Asset Intelligence (v2.0) — Pluggable Multilingual EntityExtractor."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .interfaces import EntityExtractor
from .models import AssetMetadata, ValidationResult, ValidationStatus

PRICE_RE = re.compile(r"((?:RM|MYR|USD|SGD|CNY|RMB|\$|€|£|¥|￥)\s?\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|满\d+减\d+)", re.I)
PROMO_RE = re.compile(r"\b([A-Z]{2,14}-?\d{1,4}[A-Z0-9]{0,6})\b")
DATE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?:\s+\d{4})?|"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2}(?:,?\s+\d{4})?|"
    r"\d{1,2}/\d{1,2}/\d{2,4})\b",
    re.I,
)
URL_RE = re.compile(r"(https?://[^\s\"'<>]+|(?:www\.)[a-z0-9.-]+\.[a-z]{2,}[^\s\"'<>]*)", re.I)


class RegexEntityExtractor(EntityExtractor):
    """Default deterministic multilingual entity extractor (EN / MS / ZH)."""

    name = "regex-multilingual"

    def extract(self, text: str) -> Dict[str, List[str]]:
        prices = [re.sub(r"\.00$", "", re.sub(r"[\s,]+", "", m.group(1)).upper()) for m in PRICE_RE.finditer(text)]
        promos = [m.group(1).upper() for m in PROMO_RE.finditer(text) if m.group(1).upper() not in {"UTF8", "H264", "H265", "MP4", "RGB8", "AAC2"} and not re.match(r"^(?:USD|RM|MYR|SGD|CNY|RMB)\d", m.group(1).upper())]
        dates = [m.group(1).strip() for m in DATE_RE.finditer(text)]
        urls = [m.group(1).strip() for m in URL_RE.finditer(text)]
        return {
            "prices": sorted(set(prices)),
            "promo_codes": sorted(set(promos)),
            "dates": sorted(set(dates)),
            "urls": sorted(set(urls)),
        }


DEFAULT_EXTRACTOR = RegexEntityExtractor()


@dataclass
class CrossAssetReport:
    matrix: List[Dict[str, Any]] = field(default_factory=list)
    discrepancies: List[Dict[str, Any]] = field(default_factory=list)
    validation_results: List[ValidationResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "matrix": self.matrix,
            "discrepancies": self.discrepancies,
            "validation_results": [r.to_dict() for r in self.validation_results],
        }


def extract_entities(text: str, extractor: Optional[EntityExtractor] = None) -> Dict[str, Any]:
    return (extractor or DEFAULT_EXTRACTOR).extract(text)


def run_cross_asset_consistency(
    assets: List[AssetMetadata],
    cross_rules: Dict[str, Any],
    extractor: Optional[EntityExtractor] = None,
) -> CrossAssetReport:
    """Compare extracted entities across all project assets using a pluggable EntityExtractor."""
    ext = extractor or DEFAULT_EXTRACTOR
    report = CrossAssetReport()
    expected_price = re.sub(r"\.00$", "", re.sub(r"[\s,]+", "", (cross_rules.get("expected_price") or "").upper()))
    expected_promo = (cross_rules.get("expected_promo_code") or "").strip().upper()
    expected_date = (cross_rules.get("expected_campaign_date") or "").strip()
    expected_url = (cross_rules.get("expected_url") or "").strip().lower()
    expected_disclaimer = (cross_rules.get("expected_disclaimer") or "").strip().lower()
    banned_words = [w.upper() for w in cross_rules.get("banned_words", [])]

    observed_prices: Dict[str, List[str]] = {}

    for asset in assets:
        text = asset.ocr_text or ""
        entities = ext.extract(text)
        report.matrix.append(
            {
                "file_name": asset.file_name,
                "file_path": asset.file_path,
                "sha256": asset.sha256,
                "media_type": asset.media_type,
                "prices": entities.get("prices", []),
                "promo_codes": entities.get("promo_codes", []),
                "dates": entities.get("dates", []),
                "urls": entities.get("urls", []),
                "has_text": bool(text.strip()),
            }
        )

        for p in entities.get("prices", []):
            observed_prices.setdefault(p, []).append(asset.file_name)

        if expected_price and entities.get("prices"):
            mismatched = [p for p in entities["prices"] if p != expected_price]
            if mismatched:
                report.discrepancies.append({"field": "price", "file_name": asset.file_name, "expected": expected_price, "actual": mismatched})
                report.validation_results.append(
                    ValidationResult(
                        rule_id="L4.cross_asset.price_consistency",
                        layer=4,
                        layer_name="Cross-Asset Consistency",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        expected=expected_price,
                        actual=mismatched,
                        message=f"Price mismatch in {asset.file_name}: found {mismatched}, expected {expected_price}.",
                        evidence={"ocr_excerpt": text[:200]},
                        confidence=0.85,
                        requires_human_confirmation=True,
                    )
                )

        if expected_promo and entities.get("promo_codes"):
            if expected_promo not in entities["promo_codes"]:
                report.discrepancies.append({"field": "promo_code", "file_name": asset.file_name, "expected": expected_promo, "actual": entities["promo_codes"]})
                report.validation_results.append(
                    ValidationResult(
                        rule_id="L4.cross_asset.promo_code_consistency",
                        layer=4,
                        layer_name="Cross-Asset Consistency",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        expected=expected_promo,
                        actual=entities["promo_codes"],
                        message=f"Promo code mismatch in {asset.file_name}: found {entities['promo_codes']}, expected {expected_promo}.",
                        evidence={"ocr_excerpt": text[:200]},
                        confidence=0.85,
                        requires_human_confirmation=True,
                    )
                )

        if expected_date and entities.get("dates"):
            if not any(expected_date.lower() in d.lower() for d in entities["dates"]):
                report.discrepancies.append({"field": "campaign_date", "file_name": asset.file_name, "expected": expected_date, "actual": entities["dates"]})
                report.validation_results.append(
                    ValidationResult(
                        rule_id="L4.cross_asset.date_consistency",
                        layer=4,
                        layer_name="Cross-Asset Consistency",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        expected=expected_date,
                        actual=entities["dates"],
                        message=f"Campaign date mismatch in {asset.file_name}: found {entities['dates']}, expected '{expected_date}'.",
                        requires_human_confirmation=True,
                    )
                )

        if expected_url and entities.get("urls"):
            if not any(expected_url in u.lower() for u in entities["urls"]):
                report.discrepancies.append({"field": "url", "file_name": asset.file_name, "expected": expected_url, "actual": entities["urls"]})
                report.validation_results.append(
                    ValidationResult(
                        rule_id="L4.cross_asset.url_consistency",
                        layer=4,
                        layer_name="Cross-Asset Consistency",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        expected=expected_url,
                        actual=entities["urls"],
                        message=f"Landing page URL mismatch in {asset.file_name}.",
                        requires_human_confirmation=True,
                    )
                )

        if expected_disclaimer and text.strip():
            if expected_disclaimer not in text.lower():
                report.validation_results.append(
                    ValidationResult(
                        rule_id="L4.cross_asset.disclaimer_present",
                        layer=4,
                        layer_name="Cross-Asset Consistency",
                        status=ValidationStatus.REVIEW_REQUIRED,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        expected=expected_disclaimer,
                        actual="not detected in OCR",
                        message=f"Disclaimer not detected via OCR in {asset.file_name}; confirm visually.",
                        requires_human_confirmation=True,
                    )
                )

        for bw in banned_words:
            if bw and re.search(rf"(?<!\w){re.escape(bw)}(?!\w)", text.upper()):
                report.validation_results.append(
                    ValidationResult(
                        rule_id=f"L4.cross_asset.banned_word.{bw}",
                        layer=4,
                        layer_name="Cross-Asset Consistency",
                        status=ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=None,
                        expected=f"absent: {bw}",
                        actual=bw,
                        message=f"Banned phrase '{bw}' detected in {asset.file_name}.",
                        requires_human_confirmation=True,
                    )
                )

    if cross_rules.get("require_consistent_entities", True) and len(observed_prices) > 1 and not expected_price:
        report.discrepancies.append({"field": "price_peer_divergence", "observed": observed_prices})
        report.validation_results.append(
            ValidationResult(
                rule_id="L4.cross_asset.price_peer_consistency",
                layer=4,
                layer_name="Cross-Asset Consistency",
                status=ValidationStatus.FAIL,
                asset_path=None,
                asset_sha256=None,
                slot_id=None,
                expected="single consistent price across campaign assets",
                actual=observed_prices,
                message=f"Divergent prices detected across assets: {observed_prices}",
                requires_human_confirmation=True,
            )
        )

    return report
