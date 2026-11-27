"""Unified Declarative Rule Evaluator (v2.0 Engine).

Single source of truth shared by BOTH:
1. Module 04 Multi-Layer QC Engine (custom & declarative rules)
2. Module 06 Requirement Change Impact Analysis (eliminates duplicated rule checks)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .models import AssetMetadata


@dataclass
class RuleEvalOutcome:
    rule_path: str
    passed: Optional[bool]  # None means not deterministically evaluable on this asset
    actual: Any
    expected: Any
    message: str


def _parse_ratio(ar: str) -> Optional[float]:
    if ":" not in str(ar):
        return None
    a, b = str(ar).split(":", 1)
    try:
        return float(a) / float(b)
    except (ValueError, ZeroDivisionError):
        return None


# Registry of declarative rule path evaluators: (asset, expected) -> RuleEvalOutcome
RULE_EVALUATORS: Dict[str, Callable[[AssetMetadata, Any], RuleEvalOutcome]] = {}


def register_rule_evaluator(rule_path: str):
    def decorator(fn: Callable[[AssetMetadata, Any], RuleEvalOutcome]):
        RULE_EVALUATORS[rule_path] = fn
        return fn
    return decorator


@register_rule_evaluator("duration.max_seconds")
def _eval_dur_max(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.duration_seconds is None:
        return RuleEvalOutcome("duration.max_seconds", None, None, expected, "No duration metadata.")
    ok = asset.duration_seconds <= float(expected) + 0.15
    return RuleEvalOutcome("duration.max_seconds", ok, round(asset.duration_seconds, 2), expected, f"Duration {asset.duration_seconds:.2f}s <= {expected}s")


@register_rule_evaluator("duration.min_seconds")
def _eval_dur_min(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.duration_seconds is None:
        return RuleEvalOutcome("duration.min_seconds", None, None, expected, "No duration metadata.")
    ok = asset.duration_seconds >= float(expected) - 0.15
    return RuleEvalOutcome("duration.min_seconds", ok, round(asset.duration_seconds, 2), expected, f"Duration {asset.duration_seconds:.2f}s >= {expected}s")


@register_rule_evaluator("file_size.max_mb")
def _eval_size_max(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    actual_mb = round(asset.file_size_bytes / (1024 * 1024), 4)
    ok = actual_mb <= float(expected)
    return RuleEvalOutcome("file_size.max_mb", ok, actual_mb, expected, f"Size {actual_mb} MB <= {expected} MB")


@register_rule_evaluator("aspect_ratio.value")
def _eval_aspect_ratio(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if not asset.width or not asset.height:
        return RuleEvalOutcome("aspect_ratio.value", None, None, expected, "No dimensions.")
    eff_w, eff_h = (asset.height, asset.width) if asset.rotation in (90, 270) else (asset.width, asset.height)
    target = _parse_ratio(str(expected))
    actual_r = eff_w / eff_h
    ok = target is not None and abs(actual_r - target) / target <= 0.03
    return RuleEvalOutcome("aspect_ratio.value", ok, asset.aspect_ratio, expected, f"Aspect ratio {asset.aspect_ratio} vs {expected}")


@register_rule_evaluator("resolution.width")
def _eval_res_w(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.width is None:
        return RuleEvalOutcome("resolution.width", None, None, expected, "No width.")
    return RuleEvalOutcome("resolution.width", asset.width == int(expected), asset.width, expected, f"Width {asset.width} == {expected}")


@register_rule_evaluator("resolution.height")
def _eval_res_h(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.height is None:
        return RuleEvalOutcome("resolution.height", None, None, expected, "No height.")
    return RuleEvalOutcome("resolution.height", asset.height == int(expected), asset.height, expected, f"Height {asset.height} == {expected}")


@register_rule_evaluator("resolution.min_width")
def _eval_res_min_w(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.width is None:
        return RuleEvalOutcome("resolution.min_width", None, None, expected, "No width.")
    return RuleEvalOutcome("resolution.min_width", asset.width >= int(expected), asset.width, expected, f"Width {asset.width} >= {expected}")


@register_rule_evaluator("resolution.min_height")
def _eval_res_min_h(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.height is None:
        return RuleEvalOutcome("resolution.min_height", None, None, expected, "No height.")
    return RuleEvalOutcome("resolution.min_height", asset.height >= int(expected), asset.height, expected, f"Height {asset.height} >= {expected}")


@register_rule_evaluator("container.allowed")
def _eval_container(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    allowed = [str(x).lower() for x in (expected or [])]
    ok = asset.extension.lower() in allowed
    return RuleEvalOutcome("container.allowed", ok, asset.extension.lower(), allowed, f"Container .{asset.extension} in {allowed}")


@register_rule_evaluator("format.allowed")
def _eval_format(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    allowed = {str(x).lower() for x in (expected or [])}
    if "jpg" in allowed:
        allowed.add("jpeg")
    if "jpeg" in allowed:
        allowed.add("jpg")
    actual = (asset.container or asset.extension).lower()
    return RuleEvalOutcome("format.allowed", actual in allowed, actual, sorted(allowed), f"Format {actual} in {sorted(allowed)}")


@register_rule_evaluator("codec.allowed")
def _eval_codec(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if not asset.codec:
        return RuleEvalOutcome("codec.allowed", None, None, expected, "No codec.")
    allowed = [str(x).lower() for x in (expected or [])]
    return RuleEvalOutcome("codec.allowed", asset.codec.lower() in allowed, asset.codec, allowed, f"Codec {asset.codec} in {allowed}")


@register_rule_evaluator("fps.min")
def _eval_fps_min(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.fps is None:
        return RuleEvalOutcome("fps.min", None, None, expected, "No fps.")
    return RuleEvalOutcome("fps.min", asset.fps >= float(expected) - 0.015, asset.fps, expected, f"FPS {asset.fps} >= {expected}")


@register_rule_evaluator("fps.max")
def _eval_fps_max(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if asset.fps is None:
        return RuleEvalOutcome("fps.max", None, None, expected, "No fps.")
    return RuleEvalOutcome("fps.max", asset.fps <= float(expected) + 0.015, asset.fps, expected, f"FPS {asset.fps} <= {expected}")


@register_rule_evaluator("fps.cfr_required")
def _eval_cfr(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if not expected:
        return RuleEvalOutcome("fps.cfr_required", True, asset.is_vfr, expected, "CFR not required.")
    if asset.is_vfr is None:
        return RuleEvalOutcome("fps.cfr_required", None, None, expected, "VFR status unavailable.")
    return RuleEvalOutcome("fps.cfr_required", not asset.is_vfr, "VFR" if asset.is_vfr else "CFR", "CFR", "CFR check")


@register_rule_evaluator("color_mode.allowed")
def _eval_color_mode(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    if not asset.color_mode:
        return RuleEvalOutcome("color_mode.allowed", None, None, expected, "No color_mode.")
    return RuleEvalOutcome("color_mode.allowed", asset.color_mode in list(expected), asset.color_mode, expected, f"Color mode {asset.color_mode}")


@register_rule_evaluator("naming.pattern")
def _eval_naming(asset: AssetMetadata, expected: Any) -> RuleEvalOutcome:
    try:
        ok = bool(re.match(str(expected), asset.file_name))
    except re.error as exc:
        return RuleEvalOutcome("naming.pattern", False, asset.file_name, expected, f"Invalid regex pattern: {exc}")
    return RuleEvalOutcome("naming.pattern", ok, asset.file_name, expected, f"Filename matches {expected}")


def evaluate_rule(asset: AssetMetadata, rule_path: str, expected: Any) -> RuleEvalOutcome:
    """Evaluate a single declarative rule path against an AssetMetadata instance."""
    fn = RULE_EVALUATORS.get(rule_path)
    if fn is None:
        return RuleEvalOutcome(rule_path, None, None, expected, f"No deterministic evaluator registered for '{rule_path}'.")
    try:
        return fn(asset, expected)
    except (TypeError, ValueError) as exc:
        return RuleEvalOutcome(rule_path, None, None, expected, f"Non-evaluable rule value: {exc}")


def evaluate_expression(asset: AssetMetadata, field: str, op: str, value: Any) -> RuleEvalOutcome:
    """Evaluate a generic declarative expression (field, op, value) for custom rules."""
    actual = getattr(asset, field, None)
    if actual is None:
        return RuleEvalOutcome(f"expr.{field}", None, None, value, f"Field '{field}' missing on asset.")
    ops: Dict[str, Callable[[Any, Any], bool]] = {
        "==": lambda a, b: a == b,
        "!=": lambda a, b: a != b,
        "<=": lambda a, b: float(a) <= float(b),
        ">=": lambda a, b: float(a) >= float(b),
        "<": lambda a, b: float(a) < float(b),
        ">": lambda a, b: float(a) > float(b),
        "in": lambda a, b: a in b,
        "contains": lambda a, b: str(b).lower() in str(a).lower(),
        "regex": lambda a, b: bool(re.search(str(b), str(a))),
    }
    fn = ops.get(op)
    if not fn:
        return RuleEvalOutcome(f"expr.{field}", None, actual, value, f"Unsupported operator '{op}'.")
    passed = fn(actual, value)
    return RuleEvalOutcome(f"expr.{field}", passed, actual, value, f"{field} ({actual}) {op} {value}")
