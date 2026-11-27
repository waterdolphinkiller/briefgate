"""Module 06: Version Intelligence & Requirement Change Impact Analysis (v2.0 Shared Rule Evaluator)."""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .asset_intelligence import hamming_distance_hex
from .manifest import Manifest
from .models import AssetMetadata, ImpactItem, SlotMatch, VersionStatus
from .rule_evaluator import evaluate_rule


@dataclass
class VersionDiff:
    old_file: str
    new_file: str
    same_binary: bool
    same_name_different_content: bool
    different_name_same_content: bool
    perceptual_distance: Optional[int] = None
    keyframe_distances: List[int] = field(default_factory=list)
    metadata_changes: Dict[str, Tuple[Any, Any]] = field(default_factory=dict)
    ocr_diff: List[str] = field(default_factory=list)
    approval_invalidated: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "old_file": self.old_file,
            "new_file": self.new_file,
            "same_binary": self.same_binary,
            "same_name_different_content": self.same_name_different_content,
            "different_name_same_content": self.different_name_same_content,
            "perceptual_distance": self.perceptual_distance,
            "keyframe_distances": self.keyframe_distances,
            "metadata_changes": {k: {"old": v[0], "new": v[1]} for k, v in self.metadata_changes.items()},
            "ocr_diff": self.ocr_diff,
            "approval_invalidated": self.approval_invalidated,
        }


def compare_asset_versions(
    old_asset: AssetMetadata,
    new_asset: AssetMetadata,
    old_status: VersionStatus = VersionStatus.DRAFT,
) -> VersionDiff:
    same_binary = old_asset.sha256 == new_asset.sha256
    same_name_diff = old_asset.file_name == new_asset.file_name and not same_binary
    diff_name_same = old_asset.file_name != new_asset.file_name and same_binary

    p_dist = None
    if old_asset.perceptual_hash and new_asset.perceptual_hash:
        p_dist = hamming_distance_hex(old_asset.perceptual_hash, new_asset.perceptual_hash)

    kf_dists: List[int] = []
    if old_asset.keyframe_hashes and new_asset.keyframe_hashes:
        for h1, h2 in zip(old_asset.keyframe_hashes, new_asset.keyframe_hashes):
            kf_dists.append(hamming_distance_hex(h1, h2))

    meta_changes: Dict[str, Tuple[Any, Any]] = {}
    for attr in ("width", "height", "duration_seconds", "fps", "codec", "color_mode", "file_size_bytes", "rotation"):
        v1 = getattr(old_asset, attr)
        v2 = getattr(new_asset, attr)
        if v1 != v2:
            meta_changes[attr] = (v1, v2)

    ocr_diff = list(
        difflib.unified_diff(
            (old_asset.ocr_text or "").splitlines(),
            (new_asset.ocr_text or "").splitlines(),
            fromfile=old_asset.file_name,
            tofile=new_asset.file_name,
            lineterm="",
        )
    )

    approval_invalidated = (old_status == VersionStatus.APPROVED) and (not same_binary)

    return VersionDiff(
        old_file=old_asset.file_path,
        new_file=new_asset.file_path,
        same_binary=same_binary,
        same_name_different_content=same_name_diff,
        different_name_same_content=diff_name_same,
        perceptual_distance=p_dist,
        keyframe_distances=kf_dists,
        metadata_changes=meta_changes,
        ocr_diff=ocr_diff,
        approval_invalidated=approval_invalidated,
    )


def _flatten_dict(d: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(_flatten_dict(v, key))
        else:
            out[key] = v
    return out


def analyze_requirement_change_impact(
    old_manifest: Manifest,
    new_manifest: Manifest,
    assets: Optional[List[AssetMetadata]] = None,
    matches: Optional[List[SlotMatch]] = None,
    approved_asset_hashes: Optional[set[str]] = None,
) -> Dict[str, Any]:
    """Requirement-to-Asset Dependency Tracking powered by the unified declarative Rule Evaluator."""
    assets_by_path = {a.file_path: a for a in (assets or [])}
    slot_to_assets: Dict[str, List[AssetMetadata]] = {}
    for m in (matches or []):
        if m.slot_id and m.asset_path in assets_by_path:
            slot_to_assets.setdefault(m.slot_id, []).append(assets_by_path[m.asset_path])

    approved_hashes = approved_asset_hashes or set()
    old_slots = {s.id: s for s in old_manifest.slots}
    new_slots = {s.id: s for s in new_manifest.slots}
    impacts: List[ImpactItem] = []

    for sid, ns in new_slots.items():
        if sid not in old_slots:
            impacts.append(ImpactItem(slot_id=sid, change_type="SLOT_ADDED", rule_path="*", old_value=None, new_value=ns.type))

    for sid, os_slot in old_slots.items():
        if sid not in new_slots:
            slot_assets = slot_to_assets.get(sid, [])
            affected = [a.file_name for a in slot_assets]
            inv_app = [a.file_name for a in slot_assets if a.sha256 in approved_hashes]
            impacts.append(ImpactItem(slot_id=sid, change_type="SLOT_REMOVED", rule_path="*", old_value=os_slot.type, new_value=None, affected_assets=affected, invalidated_approvals=inv_app))

    for sid in sorted(set(old_slots.keys()) & set(new_slots.keys())):
        old_flat = _flatten_dict(old_slots[sid].requirements)
        new_flat = _flatten_dict(new_slots[sid].requirements)
        all_keys = sorted(set(old_flat.keys()) | set(new_flat.keys()))
        slot_assets = slot_to_assets.get(sid, [])

        for k in all_keys:
            ov = old_flat.get(k)
            nv = new_flat.get(k)
            if ov == nv:
                continue
            ctype = "ADDED_RULE" if k not in old_flat else ("REMOVED_RULE" if k not in new_flat else "MODIFIED_RULE")
            need_reexport: List[str] = []
            still_valid: List[str] = []
            inv_approvals: List[str] = []

            for a in slot_assets:
                check = evaluate_rule(a, k, nv).passed if nv is not None else True
                if check is False:
                    need_reexport.append(a.file_name)
                    if a.sha256 in approved_hashes:
                        inv_approvals.append(a.file_name)
                elif check is True:
                    still_valid.append(a.file_name)
                else:
                    need_reexport.append(f"{a.file_name} (re-check)")
                    if a.sha256 in approved_hashes:
                        inv_approvals.append(a.file_name)

            impacts.append(
                ImpactItem(
                    slot_id=sid,
                    change_type=ctype,
                    rule_path=k,
                    old_value=ov,
                    new_value=nv,
                    affected_assets=[a.file_name for a in slot_assets],
                    assets_need_reexport=need_reexport,
                    assets_still_valid=still_valid,
                    invalidated_approvals=inv_approvals,
                )
            )

    old_ca = _flatten_dict(old_manifest.cross_asset_rules)
    new_ca = _flatten_dict(new_manifest.cross_asset_rules)
    for k in sorted(set(old_ca.keys()) | set(new_ca.keys())):
        if old_ca.get(k) != new_ca.get(k):
            all_names = [a.file_name for a in (assets or [])]
            impacts.append(
                ImpactItem(
                    slot_id="<cross-asset>",
                    change_type=("ADDED_RULE" if k not in old_ca else ("REMOVED_RULE" if k not in new_ca else "MODIFIED_RULE")),
                    rule_path=f"cross_asset.{k}",
                    old_value=old_ca.get(k),
                    new_value=new_ca.get(k),
                    affected_assets=all_names,
                    assets_need_reexport=all_names,
                    invalidated_approvals=[a.file_name for a in (assets or []) if a.sha256 in approved_hashes],
                )
            )

    raw_re = {x for imp in impacts for x in imp.assets_need_reexport}
    bare_re = {x for x in raw_re if not x.endswith(" (re-check)")}
    all_reexport = sorted(x for x in raw_re if x in bare_re or x.replace(" (re-check)", "") not in bare_re)
    reexport_base = {x.replace(" (re-check)", "") for x in all_reexport}
    all_valid = sorted({x for imp in impacts for x in imp.assets_still_valid if x not in reexport_base})
    all_inv_approvals = sorted({x for imp in impacts for x in imp.invalidated_approvals})

    return {
        "old_brief_version": old_manifest.brief.get("version"),
        "new_brief_version": new_manifest.brief.get("version"),
        "old_manifest_sha256": old_manifest.sha256,
        "new_manifest_sha256": new_manifest.sha256,
        "total_changes": len(impacts),
        "assets_need_reexport": all_reexport,
        "assets_still_valid": all_valid,
        "invalidated_approvals": all_inv_approvals,
        "impacts": [imp.to_dict() for imp in impacts],
    }
