"""Module 02: Creative Delivery Manifest (CDM v1.0) & Conditional Delivery Matrix Engine."""

from __future__ import annotations

import copy
import hashlib
import itertools
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import jsonschema
import yaml

from .models import DeliverableSlot

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCHEMA_PATH = REPO_ROOT / "schemas" / "cdm-v1.0.schema.json"
DEFAULT_RULE_PACKS_DIR = REPO_ROOT / "rule-packs"


def _deep_merge(base: Optional[Dict[str, Any]], override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    result = copy.deepcopy(base or {})
    for k, v in (override or {}).items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def load_rule_pack(pack_id: str, rule_packs_dir: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    base_dir = (rule_packs_dir or DEFAULT_RULE_PACKS_DIR).resolve()
    if not pack_id or ".." in str(pack_id) or str(pack_id).startswith(("/", "\\")):
        return None
    candidates = [
        base_dir / f"{pack_id}.yaml",
        base_dir / f"{pack_id}.yml",
        base_dir / f"{pack_id}.json",
    ]
    for path in candidates:
        resolved = path.resolve()
        if not resolved.is_relative_to(base_dir):
            continue
        if resolved.exists():
            with resolved.open("r", encoding="utf-8") as fh:
                return yaml.safe_load(fh)
    return None


def list_rule_packs(rule_packs_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    base_dir = rule_packs_dir or DEFAULT_RULE_PACKS_DIR
    packs: List[Dict[str, Any]] = []
    if not base_dir.exists():
        return packs
    for path in sorted(base_dir.rglob("*.yaml")):
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
            if isinstance(data, dict):
                packs.append(data)
    return packs


def validate_manifest_dict(data: Dict[str, Any], schema_path: Optional[Path] = None) -> List[str]:
    """Validate a CDM dictionary against schemas/cdm-v1.0.schema.json. Returns list of errors."""
    spath = schema_path or DEFAULT_SCHEMA_PATH
    with spath.open("r", encoding="utf-8") as fh:
        schema = json.load(fh)
    validator = jsonschema.Draft202012Validator(schema)
    errors = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.path)):
        path = ".".join(str(p) for p in err.path) or "<root>"
        errors.append(f"{path}: {err.message}")
    if isinstance(data, dict):
        import re as _re
        for idx, slot in enumerate(((data.get("delivery") or {}).get("slots") or [])):
            if isinstance(slot, dict):
                pat = ((slot.get("requirements") or {}).get("naming") or {}).get("pattern")
                if pat:
                    try:
                        _re.compile(str(pat))
                    except _re.error as exc:
                        errors.append(f"delivery.slots.{idx}.requirements.naming.pattern: invalid regex ({exc})")
    return errors


def _matches_condition(combo: Dict[str, str], cond: Dict[str, Any]) -> bool:
    if not isinstance(cond, dict) or not cond:
        return False
    for key, expected in cond.items():
        if key not in combo or expected is None:
            return False
        val = combo.get(key)
        if isinstance(expected, list):
            if val not in expected:
                return False
        else:
            if val != expected:
                return False
    return True


def expand_conditional_matrix(matrix_cfg: Dict[str, Any]) -> Tuple[List[DeliverableSlot], Dict[str, Any]]:
    """Expand a multi-dimensional delivery matrix with conditional exclusions and requirements.

    Prevents naive Cartesian explosion by applying `exclude_when` filters and
    `conditional_requirements` overlays.
    """
    dimensions: Dict[str, List[str]] = matrix_cfg.get("dimensions", {})
    if not dimensions:
        return [], {"theoretical_combinations": 0, "excluded_combinations": 0, "active_slots": 0}

    keys = [k for k, v in dimensions.items() if isinstance(v, list) and len(v) > 0]
    if not keys:
        return [], {"theoretical_combinations": 0, "excluded_combinations": 0, "active_slots": 0}
    value_lists = [[str(x) for x in dimensions[k]] for k in keys]
    exclude_rules: List[Dict[str, Any]] = matrix_cfg.get("exclude_when") or []
    base_reqs: Dict[str, Any] = matrix_cfg.get("base_requirements") or {}
    cond_reqs: List[Dict[str, Any]] = matrix_cfg.get("conditional_requirements") or []

    theoretical = 0
    excluded = 0
    slots: List[DeliverableSlot] = []

    for values in itertools.product(*value_lists):
        theoretical += 1
        combo = dict(zip(keys, values))
        if any(_matches_condition(combo, rule) for rule in exclude_rules):
            excluded += 1
            continue

        reqs = copy.deepcopy(base_reqs)
        if "aspect_ratio" in combo:
            reqs = _deep_merge(reqs, {"aspect_ratio": {"value": combo["aspect_ratio"]}})
        if "duration" in combo:
            raw_dur = str(combo["duration"]).lower().replace("s", "").strip()
            try:
                dur_val = float(raw_dur)
                reqs = _deep_merge(reqs, {"duration": {"max_seconds": dur_val}})
            except ValueError:
                pass
        if "export_format" in combo:
            fmt = combo["export_format"].lower()
            slot_type = "video" if fmt in ("mp4", "mov", "webm") else (
                "image" if fmt in ("jpg", "jpeg", "png", "webp") else (
                    "subtitle" if fmt in ("srt", "vtt") else "video"
                )
            )
            if slot_type == "video":
                reqs = _deep_merge(reqs, {"container": {"allowed": [fmt]}})
            elif slot_type == "image":
                reqs = _deep_merge(reqs, {"format": {"allowed": [fmt]}})
        else:
            slot_type = combo.get("type", "video")

        for cr in cond_reqs:
            if _matches_condition(combo, cr.get("when", {})):
                reqs = _deep_merge(reqs, cr.get("requirements", {}))

        slug_parts = [
            str(combo[k]).lower().replace(":", "").replace(" ", "-")
            for k in keys
        ]
        slot_id = "-".join(slug_parts)

        slots.append(
            DeliverableSlot(
                id=slot_id,
                type=slot_type,
                concept=combo.get("concept", ""),
                platform=combo.get("platform", ""),
                placement=combo.get("placement", ""),
                market=combo.get("market", ""),
                language=combo.get("language", ""),
                subtitle_version=combo.get("subtitle_version", ""),
                audio_version=combo.get("audio_version", ""),
                brand_version=combo.get("brand_version", ""),
                required=True,
                count=1,
                requirements=reqs,
            )
        )

    stats = {
        "theoretical_combinations": theoretical,
        "excluded_combinations": excluded,
        "active_slots": len(slots),
    }
    return slots, stats


class Manifest:
    """Loaded and resolved Creative Delivery Manifest (CDM v1.0)."""

    def __init__(
        self,
        raw: Dict[str, Any],
        source_path: Optional[str] = None,
        rule_packs_dir: Optional[Path] = None,
    ) -> None:
        self.raw = raw
        self.source_path = source_path
        self.rule_packs_dir = rule_packs_dir or DEFAULT_RULE_PACKS_DIR
        self.manifest_version: str = raw.get("manifest_version", "1.0")
        self.project: Dict[str, Any] = raw.get("project", {})
        self.brief: Dict[str, Any] = raw.get("brief", {})
        self.cross_asset_rules: Dict[str, Any] = raw.get("cross_asset_rules", {})
        self.approval: Dict[str, Any] = raw.get(
            "approval",
            {"human_review_required": True, "ai_results_require_confirmation": True, "require_zero_fail": True},
        )
        self.rule_pack_versions: Dict[str, Dict[str, Any]] = {}
        self.matrix_stats: Dict[str, Any] = {}
        self.slots: List[DeliverableSlot] = self._resolve_slots()
        canonical = json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str)
        self.sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _resolve_slots(self) -> List[DeliverableSlot]:
        delivery = self.raw.get("delivery") or {}
        resolved: List[DeliverableSlot] = []

        if "matrix" in delivery and delivery["matrix"]:
            matrix_slots, self.matrix_stats = expand_conditional_matrix(delivery["matrix"])
            resolved.extend(matrix_slots)

        for s in (delivery.get("slots") or []):
            reqs = copy.deepcopy(s.get("requirements", {}))
            pack_id = s.get("rule_pack")
            if pack_id:
                pack = load_rule_pack(pack_id, self.rule_packs_dir)
                if pack:
                    self.rule_pack_versions[pack_id] = {
                        "rule_version": pack.get("rule_version", "unknown"),
                        "effective_date": pack.get("effective_date"),
                        "last_checked_date": pack.get("last_checked_date"),
                        "official_source_url": pack.get("official_source_url"),
                    }
                    reqs = _deep_merge(pack.get("requirements", {}), reqs)
            resolved.append(
                DeliverableSlot(
                    id=s["id"],
                    type=s["type"],
                    concept=s.get("concept", ""),
                    platform=s.get("platform", ""),
                    placement=s.get("placement", ""),
                    market=s.get("market", ""),
                    language=s.get("language", ""),
                    subtitle_version=s.get("subtitle_version", ""),
                    audio_version=s.get("audio_version", ""),
                    brand_version=s.get("brand_version", ""),
                    required=bool(s.get("required", True)),
                    count=int(s.get("count", 1)),
                    rule_pack=pack_id,
                    requirements=reqs,
                    requirement_sources=s.get("requirement_sources", []),
                )
            )
        return resolved

    def get_slot(self, slot_id: str) -> Optional[DeliverableSlot]:
        for s in self.slots:
            if s.id == slot_id:
                return s
        return None

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.raw, sort_keys=False, allow_unicode=True)

    @classmethod
    def from_file(cls, path: str | Path, rule_packs_dir: Optional[Path] = None) -> "Manifest":
        p = Path(path)
        try:
            with p.open("r", encoding="utf-8") as fh:
                if p.suffix.lower() == ".json":
                    data = json.load(fh)
                else:
                    data = yaml.safe_load(fh)
        except Exception as exc:
            raise ValueError(f"Failed to parse manifest file '{p.name}': {exc}") from exc
        errors = validate_manifest_dict(data)
        if errors:
            raise ValueError("Invalid Creative Delivery Manifest:\n- " + "\n- ".join(errors))
        return cls(data, source_path=str(p), rule_packs_dir=rule_packs_dir)
