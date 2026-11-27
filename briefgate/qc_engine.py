"""Module 04: Multi-Layer QC Engine (v2.0) — Parallel Multi-Core Pipeline, Incremental Cache, EventBus & Declarative Rules."""

from __future__ import annotations

import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import __version__
from .asset_intelligence import AssetMatcher, scan_delivery_folder
from .cache import FingerprintCache
from .cross_asset import CrossAssetReport, run_cross_asset_consistency
from .interfaces import EntityExtractor, EventBus
from .manifest import Manifest
from .models import AssetMetadata, DeliverableSlot, SlotMatch, ValidationResult, ValidationStatus
from .plugin_sdk import ValidatorRegistry
from .rule_evaluator import evaluate_expression, evaluate_rule
from .validators import (
    AudioValidator,
    DocumentValidator,
    FileIntegrityValidator,
    HTML5Validator,
    ImageValidator,
    SubtitleValidator,
    VideoValidator,
)


@dataclass
class QCRunReport:
    project_id: str
    manifest_sha256: str
    engine_version: str
    overall_status: ValidationStatus
    assets: List[AssetMetadata] = field(default_factory=list)
    matches: List[SlotMatch] = field(default_factory=list)
    results: List[ValidationResult] = field(default_factory=list)
    cross_asset: Optional[CrossAssetReport] = None
    inventory: Dict[str, Any] = field(default_factory=dict)
    counts_by_status: Dict[str, int] = field(default_factory=dict)
    cache_stats: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "project_id": self.project_id,
            "manifest_sha256": self.manifest_sha256,
            "engine_version": self.engine_version,
            "overall_status": self.overall_status.value,
            "inventory": self.inventory,
            "counts_by_status": self.counts_by_status,
            "cache_stats": self.cache_stats,
            "assets": [a.to_dict() for a in self.assets],
            "matches": [m.to_dict() for m in self.matches],
            "results": [r.to_dict() for r in self.results],
            "cross_asset": self.cross_asset.to_dict() if self.cross_asset else None,
        }


def default_registry() -> ValidatorRegistry:
    reg = ValidatorRegistry()
    reg.register(FileIntegrityValidator())
    reg.register(ImageValidator())
    reg.register(VideoValidator())
    reg.register(AudioValidator())
    reg.register(SubtitleValidator())
    reg.register(DocumentValidator())
    reg.register(HTML5Validator())
    return reg


class QCEngine:
    """v2.0 Parallel 5-Layer QC Orchestrator with Single-Pass Cache, EventBus & Declarative Custom Rules."""

    def __init__(
        self,
        registry: Optional[ValidatorRegistry] = None,
        event_bus: Optional[EventBus] = None,
        entity_extractor: Optional[EntityExtractor] = None,
        max_workers: Optional[int] = None,
    ) -> None:
        self.registry = registry or default_registry()
        self.matcher = AssetMatcher()
        self.event_bus = event_bus or EventBus()
        self.entity_extractor = entity_extractor
        self.max_workers = max_workers or min(max(os.cpu_count() or 4, 2), 8)

    def run_on_folder(
        self,
        delivery_dir: str,
        manifest: Manifest,
        enable_ocr: bool = False,
        human_decisions: Optional[List[Dict[str, Any]]] = None,
        cache: Optional[FingerprintCache] = None,
        progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
    ) -> QCRunReport:
        self.event_bus.emit("qc.started", {"project_id": manifest.project.get("id"), "delivery_dir": delivery_dir})

        def _scan_cb(done: int, total: int, fname: str) -> None:
            if progress_cb:
                progress_cb("scan", done, total, fname)

        assets = scan_delivery_folder(
            delivery_dir,
            enable_ocr=enable_ocr,
            max_workers=self.max_workers,
            cache=cache,
            progress_cb=_scan_cb,
        )
        return self.run_on_assets(
            assets,
            manifest,
            human_decisions=human_decisions,
            cache=cache,
            progress_cb=progress_cb,
        )

    def _validate_single_asset(
        self,
        asset: AssetMetadata,
        slot: Optional[DeliverableSlot],
        match: Optional[SlotMatch],
        context: Dict[str, Any],
    ) -> List[ValidationResult]:
        res: List[ValidationResult] = []

        if match and match.needs_human_confirmation and match.slot_id:
            res.append(
                ValidationResult(
                    rule_id="L5.matching.confidence_review",
                    layer=5,
                    layer_name="Delivery Contract",
                    status=ValidationStatus.REVIEW_REQUIRED,
                    asset_path=asset.file_path,
                    asset_sha256=asset.sha256,
                    slot_id=match.slot_id,
                    expected="confidence >= 0.65",
                    actual=match.confidence,
                    message=f"Low-confidence slot match ({match.confidence}) for '{asset.file_name}' -> '{match.slot_id}'. Confirm assignment.",
                    evidence={"reasons": match.reasons},
                    confidence=match.confidence,
                    requires_human_confirmation=True,
                )
            )

        for validator in self.registry.get_for_type(asset.media_type):
            res.extend(validator.validate(asset, slot, context=context))

        if slot:
            naming_req = slot.requirements.get("naming") or {}
            pattern = naming_req.get("pattern")
            if pattern:
                ev = evaluate_rule(asset, "naming.pattern", pattern)
                res.append(
                    ValidationResult(
                        rule_id="L5.contract.naming_convention",
                        layer=5,
                        layer_name="Delivery Contract",
                        status=ValidationStatus.PASS if ev.passed else ValidationStatus.FAIL,
                        asset_path=asset.file_path,
                        asset_sha256=asset.sha256,
                        slot_id=slot.id,
                        expected=pattern,
                        actual=asset.file_name,
                        message=f"Filename '{asset.file_name}' {'matches' if ev.passed else 'violates'} naming pattern '{pattern}'.",
                        remediation_hint=None if ev.passed else f"Rename to match template: {naming_req.get('template', pattern)}",
                    )
                )

            # Declarative custom_rules evaluation via unified Rule Evaluator
            for cr in slot.requirements.get("custom_rules", []):
                ev = evaluate_expression(asset, cr["field"], cr["op"], cr["value"])
                if ev.passed is not None:
                    sev = cr.get("severity", "FAIL").upper()
                    fail_status = ValidationStatus.WARNING if sev == "WARNING" else ValidationStatus.FAIL
                    res.append(
                        ValidationResult(
                            rule_id=f"L2.custom.{cr.get('id', cr['field'])}",
                            layer=2,
                            layer_name="Technical Compliance",
                            status=ValidationStatus.PASS if ev.passed else fail_status,
                            asset_path=asset.file_path,
                            asset_sha256=asset.sha256,
                            slot_id=slot.id,
                            expected=ev.expected,
                            actual=ev.actual,
                            message=ev.message,
                        )
                    )
        return res

    def run_on_assets(
        self,
        assets: List[AssetMetadata],
        manifest: Manifest,
        human_decisions: Optional[List[Dict[str, Any]]] = None,
        cache: Optional[FingerprintCache] = None,
        progress_cb: Optional[Callable[[str, int, int, str], None]] = None,
    ) -> QCRunReport:
        matches = self.matcher.match_assets(assets, manifest.slots)
        slot_by_id = {s.id: s for s in manifest.slots}
        match_by_path = {m.asset_path: m for m in matches}

        hash_map: Dict[str, List[str]] = {}
        for a in assets:
            hash_map.setdefault(a.sha256, []).append(a.file_path)

        video_durations = [a.duration_seconds for a in assets if a.media_type == "video" and a.duration_seconds]
        subtitle_assets = [a for a in assets if a.media_type == "subtitle"]

        context: Dict[str, Any] = {
            "hash_map": hash_map,
            "video_durations": video_durations,
            "video_durations_by_stem": {Path(a.file_path).stem.lower(): a.duration_seconds for a in assets if a.media_type == "video" and a.duration_seconds},
            "subtitle_assets": subtitle_assets,
            "cache": cache,
        }

        all_results: List[ValidationResult] = []
        total = len(assets)

        # Parallel Layers 1-3 execution across assets
        if self.max_workers <= 1 or total <= 1:
            for idx, asset in enumerate(assets, start=1):
                m = match_by_path.get(asset.file_path)
                slot = slot_by_id.get(m.slot_id) if (m and m.slot_id) else None
                all_results.extend(self._validate_single_asset(asset, slot, m, context))
                self.event_bus.emit("qc.asset_completed", {"file": asset.file_name, "done": idx, "total": total})
                if progress_cb:
                    progress_cb("validate", idx, total, asset.file_name)
        else:
            ordered_results: Dict[str, List[ValidationResult]] = {}
            completed = 0
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                fut_map = {}
                for asset in assets:
                    m = match_by_path.get(asset.file_path)
                    slot = slot_by_id.get(m.slot_id) if (m and m.slot_id) else None
                    fut_map[pool.submit(self._validate_single_asset, asset, slot, m, context)] = asset
                for fut in as_completed(fut_map):
                    asset = fut_map[fut]
                    ordered_results[asset.file_path] = fut.result()
                    completed += 1
                    self.event_bus.emit("qc.asset_completed", {"file": asset.file_name, "done": completed, "total": total})
                    if progress_cb:
                        progress_cb("validate", completed, total, asset.file_name)
            for asset in assets:
                all_results.extend(ordered_results.get(asset.file_path, []))

        # Layer 4: Cross-Asset Consistency
        cross_report = run_cross_asset_consistency(assets, manifest.cross_asset_rules, extractor=self.entity_extractor)
        all_results.extend(cross_report.validation_results)

        # Layer 5: Delivery Contract Completeness
        slot_counts: Dict[str, int] = {}
        unassigned: List[str] = []
        for m in matches:
            if m.slot_id:
                slot_counts[m.slot_id] = slot_counts.get(m.slot_id, 0) + 1
            else:
                unassigned.append(m.asset_path)

        missing_slots: List[str] = []
        matched_slots = 0
        for slot in manifest.slots:
            actual_cnt = slot_counts.get(slot.id, 0)
            if actual_cnt >= slot.count:
                matched_slots += 1
                all_results.append(
                    ValidationResult(
                        rule_id="L5.contract.slot_fulfilled",
                        layer=5,
                        layer_name="Delivery Contract",
                        status=ValidationStatus.PASS,
                        asset_path=None,
                        asset_sha256=None,
                        slot_id=slot.id,
                        expected=slot.count,
                        actual=actual_cnt,
                        message=f"Slot '{slot.id}' fulfilled ({actual_cnt}/{slot.count} asset(s)).",
                    )
                )
            elif slot.required:
                missing_slots.append(slot.id)
                all_results.append(
                    ValidationResult(
                        rule_id="L5.contract.slot_missing",
                        layer=5,
                        layer_name="Delivery Contract",
                        status=ValidationStatus.FAIL,
                        asset_path=None,
                        asset_sha256=None,
                        slot_id=slot.id,
                        expected=slot.count,
                        actual=actual_cnt,
                        message=f"Required deliverable slot '{slot.id}' is missing ({actual_cnt}/{slot.count} delivered).",
                        requirement_source=slot.requirement_sources[0] if slot.requirement_sources else None,
                    )
                )
            else:
                all_results.append(
                    ValidationResult(
                        rule_id="L5.contract.slot_optional",
                        layer=5,
                        layer_name="Delivery Contract",
                        status=ValidationStatus.NOT_APPLICABLE,
                        asset_path=None,
                        asset_sha256=None,
                        slot_id=slot.id,
                        expected=0,
                        actual=actual_cnt,
                        message=f"Optional slot '{slot.id}' not provided.",
                    )
                )

        for upath in unassigned:
            all_results.append(
                ValidationResult(
                    rule_id="L5.contract.unassigned_asset",
                    layer=5,
                    layer_name="Delivery Contract",
                    status=ValidationStatus.WARNING,
                    asset_path=upath,
                    asset_sha256=next((a.sha256 for a in assets if a.file_path == upath), None),
                    slot_id=None,
                    expected="matched to a manifest slot",
                    actual="unassigned",
                    message=f"File '{upath}' did not match any deliverable slot in the manifest.",
                )
            )

        counts = {s.value: 0 for s in ValidationStatus}
        for r in all_results:
            counts[r.status.value] = counts.get(r.status.value, 0) + 1

        if counts["FAIL"] > 0:
            overall = ValidationStatus.FAIL
        elif counts["BLOCKED_UNKNOWN"] > 0:
            overall = ValidationStatus.BLOCKED_UNKNOWN
        elif counts["REVIEW_REQUIRED"] > 0:
            overall = ValidationStatus.REVIEW_REQUIRED
        elif counts["WARNING"] > 0:
            overall = ValidationStatus.WARNING
        else:
            overall = ValidationStatus.PASS

        duplicate_files = sum(1 for paths in hash_map.values() if len(paths) > 1)
        inventory = {
            "total_required_slots": sum(1 for s in manifest.slots if s.required),
            "total_slots": len(manifest.slots),
            "matched_slots": matched_slots,
            "missing_slots": len(missing_slots),
            "missing_slot_ids": missing_slots,
            "total_assets_scanned": len(assets),
            "unassigned_assets": len(unassigned),
            "duplicate_groups": duplicate_files,
            "failed_assets": len({r.asset_path for r in all_results if r.status == ValidationStatus.FAIL and r.asset_path}),
        }

        report = QCRunReport(
            project_id=manifest.project.get("id", "UNKNOWN"),
            manifest_sha256=manifest.sha256,
            engine_version=__version__,
            overall_status=overall,
            assets=assets,
            matches=matches,
            results=all_results,
            cross_asset=cross_report,
            inventory=inventory,
            counts_by_status=counts,
            cache_stats=dict(cache.stats) if cache else {},
        )
        self.event_bus.emit("qc.completed", {"project_id": report.project_id, "overall_status": overall.value})
        return report
