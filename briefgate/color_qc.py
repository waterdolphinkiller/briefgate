"""Colour-space and HDR detection and checks.

`describe_color(stream, frame_side_data)` turns the colour fields ffprobe reports for a video
stream into plain facts: primaries, transfer, matrix, range, bit depth, and a dynamic range class
(sdr, hdr10, hdr10plus, hlg, dolby_vision) with the HDR10 static metadata found.

`check_color(asset, color_req)` compares those facts with a slot's `color:` requirement block and
also flags combinations that are wrong on any platform (8-bit HDR, HDR transfer on BT.709
primaries, BT.601 matrix on HD video). Each finding is a plain dict the VideoValidator turns into
a ValidationResult.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

PQ = "smpte2084"
HLG = "arib-std-b67"
DYNAMIC_RANGES = ("sdr", "hdr10", "hdr10plus", "hlg", "dolby_vision")
HDR_CLASSES = {"hdr10", "hdr10plus", "hlg", "dolby_vision"}
_UNSET = {"", "unknown", "unspecified", "reserved", "n/a", None}
_RANGE_NAMES = {"tv": "limited", "mpeg": "limited", "limited": "limited", "pc": "full", "jpeg": "full", "full": "full"}
_BT601_MATRICES = {"smpte170m", "bt470bg"}
_SIXTEEN_BIT_PACKED = re.compile(r"^(rgb|bgr|rgba|bgra)(48|64)(le|be)$")


def _clean(value: Any) -> Optional[str]:
    v = str(value).strip().lower() if value is not None else None
    return None if v in _UNSET else v


def bit_depth_from_stream(stream: Dict[str, Any]) -> Optional[int]:
    """Bits per colour sample, from bits_per_raw_sample or the pixel format name."""
    raw = stream.get("bits_per_raw_sample")
    try:
        if raw not in (None, "", "N/A") and int(raw) > 0:
            return int(raw)
    except (TypeError, ValueError):
        pass
    pix = _clean(stream.get("pix_fmt"))
    if not pix:
        return None
    if _SIXTEEN_BIT_PACKED.match(pix):
        return 16
    m = re.search(r"(\d+)(le|be)$", pix)
    if m:
        return int(m.group(1))
    return 8


def _side_data_types(entries: Iterable[Dict[str, Any]]) -> List[str]:
    return [str(e.get("side_data_type") or "").lower() for e in entries or [] if isinstance(e, dict)]


def _first(entries: Iterable[Dict[str, Any]], needle: str) -> Optional[Dict[str, Any]]:
    for e in entries or []:
        if isinstance(e, dict) and needle in str(e.get("side_data_type") or "").lower():
            return e
    return None


def describe_color(stream: Dict[str, Any], frame_side_data: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Colour facts for one ffprobe video stream (plus the first frame's side data, if probed)."""
    side = list(stream.get("side_data_list") or []) + list(frame_side_data or [])
    pix = _clean(stream.get("pix_fmt"))
    rng = _RANGE_NAMES.get(_clean(stream.get("color_range")) or "")
    if rng is None and pix and pix.startswith("yuvj"):
        rng = "full"  # yuvj* formats are full range by definition
    primaries = _clean(stream.get("color_primaries"))
    transfer = _clean(stream.get("color_transfer"))
    matrix = _clean(stream.get("color_space"))

    types = _side_data_types(side)
    codec_tag = str(stream.get("codec_tag_string") or "").lower()
    mastering = _first(side, "mastering display")
    light = _first(side, "content light level")
    if any("dovi" in t for t in types) or codec_tag in {"dvh1", "dvhe", "dav1", "dvav", "dva1"}:
        dynamic_range = "dolby_vision"
    elif transfer == PQ:
        dynamic_range = "hdr10plus" if any("2094-40" in t or "hdr10+" in t for t in types) else "hdr10"
    elif transfer == HLG:
        dynamic_range = "hlg"
    else:
        dynamic_range = "sdr"

    hdr_metadata: Dict[str, Any] = {"mastering_display": mastering is not None}
    if light is not None:
        for key in ("max_content", "max_average"):
            if light.get(key) is not None:
                hdr_metadata["max_cll" if key == "max_content" else "max_fall"] = light.get(key)
    if mastering is not None:
        for key in ("min_luminance", "max_luminance"):
            if mastering.get(key) is not None:
                hdr_metadata[key] = mastering.get(key)

    return {
        "color_primaries": primaries,
        "color_transfer": transfer,
        "color_matrix": matrix,
        "color_range": rng,
        "pix_fmt": pix,
        "bit_depth": bit_depth_from_stream(stream),
        "dynamic_range": dynamic_range,
        "hdr_metadata": hdr_metadata if dynamic_range in HDR_CLASSES else {},
    }


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip().lower() for v in value]
    return [str(value).strip().lower()]


def _finding(rule: str, ok: Optional[bool], expected: Any, actual: Any, message: str, hint: Optional[str] = None, severity: str = "fail") -> Dict[str, Any]:
    if ok is None:
        status = "REVIEW_REQUIRED"
    elif ok:
        status = "PASS"
    else:
        status = "WARNING" if severity == "warning" else "FAIL"
    return {"rule_id": f"L2.video.color.{rule}", "status": status, "expected": expected, "actual": actual, "message": message, "hint": None if ok else hint}


def check_color(asset: Any, color_req: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Findings for one video asset. Without a requirement block only clear mistakes are reported."""
    req = color_req or {}
    severity = str(req.get("severity", "fail")).lower()
    dr = getattr(asset, "dynamic_range", None)
    if dr is None:
        return []  # no colour facts (not probed, or not a video)
    prim = getattr(asset, "color_primaries", None)
    trc = getattr(asset, "color_transfer", None)
    mat = getattr(asset, "color_matrix", None)
    rng = getattr(asset, "color_range", None)
    depth = getattr(asset, "bit_depth", None)
    hdr_meta = getattr(asset, "hdr_metadata", None) or {}
    out: List[Dict[str, Any]] = []

    allowed_dr = _as_list(req.get("dynamic_range"))
    if allowed_dr:
        unknown = [d for d in allowed_dr if d not in DYNAMIC_RANGES and d != "hdr"]
        if unknown:
            raise ValueError(f"color.dynamic_range: unknown value(s) {unknown}; use {list(DYNAMIC_RANGES)}")
        ok = dr in allowed_dr or ("hdr" in allowed_dr and dr in HDR_CLASSES)
        hint = None
        if not ok and dr in HDR_CLASSES and "sdr" in allowed_dr:
            hint = "Deliver an SDR grade, or tone-map: ffmpeg -vf zscale=t=linear:npl=100,tonemap=hable,zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p"
        elif not ok:
            hint = f"Re-export as {', '.join(allowed_dr)}."
        out.append(_finding("dynamic_range", ok, allowed_dr, dr,
                            f"Dynamic range is {dr.upper()}" + ("." if ok else f"; the spec allows {', '.join(a.upper() for a in allowed_dr)}."),
                            hint, severity))

    tagged = all(v is not None for v in (prim, trc, mat))
    if req.get("require_tags"):
        missing = [name for name, v in (("primaries", prim), ("transfer", trc), ("matrix", mat)) if v is None]
        out.append(_finding("tags", not missing, "primaries, transfer and matrix tagged", {"missing": missing},
                            "Colour tags present." if not missing else f"Colour tags missing: {', '.join(missing)}. Players and platforms will guess the colour space.",
                            "Tag the export, e.g. ffmpeg ... -color_primaries bt709 -color_trc bt709 -colorspace bt709", severity))

    for key, actual, label in (("primaries", prim, "primaries"), ("transfer", trc, "transfer"), ("matrix", mat, "matrix")):
        allowed = _as_list(req.get(key))
        if not allowed:
            continue
        if actual is None:
            out.append(_finding(key, None, allowed, None, f"Colour {label} not tagged; cannot confirm {', '.join(allowed)}."))
            continue
        ok = actual in allowed
        out.append(_finding(key, ok, allowed, actual, f"Colour {label} {actual}" + ("." if ok else f"; expected {', '.join(allowed)}."),
                            f"Convert and tag {label} as {allowed[0]}.", severity))

    if req.get("range"):
        want = _RANGE_NAMES.get(str(req["range"]).lower())
        if want is None:
            raise ValueError("color.range must be 'limited' or 'full'")
        if rng is None:
            out.append(_finding("range", None, want, None, f"Colour range not tagged; cannot confirm {want} range."))
        else:
            out.append(_finding("range", rng == want, want, rng, f"Colour range is {rng}" + ("." if rng == want else f"; expected {want}."),
                                "Convert with ffmpeg -vf scale=out_range=tv (limited) or out_range=pc (full), and tag -color_range.", severity))

    bd = req.get("bit_depth") or {}
    if isinstance(bd, (int, float)):
        bd = {"min": bd, "max": bd}
    if bd and depth is not None:
        lo, hi = bd.get("min"), bd.get("max")
        ok = (lo is None or depth >= int(lo)) and (hi is None or depth <= int(hi))
        out.append(_finding("bit_depth", ok, bd, depth, f"{depth}-bit video" + ("." if ok else f"; expected {lo or '?'}-{hi or '?'} bit."),
                            "Re-export with the required pixel format (yuv420p = 8-bit, yuv420p10le = 10-bit).", severity))

    if dr in {"hdr10", "hdr10plus"} and req.get("hdr_metadata_required", bool(allowed_dr)):
        has = bool(hdr_meta.get("mastering_display")) and hdr_meta.get("max_cll") is not None
        out.append(_finding("hdr_metadata", has, "mastering display (ST 2086) + MaxCLL/MaxFALL", hdr_meta,
                            "HDR10 static metadata present." if has else "HDR10 file without full static metadata (mastering display and MaxCLL/MaxFALL); displays will tone-map with defaults.",
                            "Add -x265-params master-display=...:max-cll=... when encoding.", "warning"))

    # Always-on sanity checks: wrong for every platform.
    problems = []
    if dr in HDR_CLASSES and depth is not None and depth < 10:
        problems.append(("fail", f"{dr.upper()} transfer in an {depth}-bit file; HDR needs 10-bit or it bands."))
    if trc in {PQ, HLG} and prim is not None and prim != "bt2020":
        problems.append(("warning", f"HDR transfer ({trc}) on {prim} primaries; HDR is mastered in BT.2020 and platforms may reject or misread it."))
    short_side = min(getattr(asset, "width", None) or 0, getattr(asset, "height", None) or 0)
    if short_side >= 720 and mat in _BT601_MATRICES:
        problems.append(("warning", f"HD video tagged with the SD matrix {mat} (BT.601); most HD pipelines expect BT.709 and colours can shift after re-encoding."))
    if tagged and prim == "bt709" and mat == "bt2020nc":
        problems.append(("warning", "BT.709 primaries with a BT.2020 matrix; the colour tags disagree."))
    if problems:
        worst = "fail" if any(s == "fail" for s, _ in problems) else "warning"
        out.append(_finding("consistency", False, "consistent colour tags for the dynamic range and resolution", [m for _, m in problems],
                            " ".join(m for _, m in problems), "Fix the export settings so primaries, transfer, matrix and bit depth agree.", worst))
    return out
