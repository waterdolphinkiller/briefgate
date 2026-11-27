"""Official Ad Platform Spec Change Tracker (Section 13.6).

Scans all `rule-packs/**/*.yaml`, compares normalized snapshots of each
`official_source_url` against `rule-packs/spec-snapshots.json`, and flags
any changed platform spec pages for human review (NEVER auto-mutates active rules).
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
RULE_PACKS_DIR = REPO_ROOT / "rule-packs"
SNAPSHOT_FILE = RULE_PACKS_DIR / "spec-snapshots.json"


def normalize_html_text(raw_html: str) -> str:
    no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", no_script)
    return re.sub(r"\s+", " ", text).strip()


def fetch_url_digest(url: str, timeout: int = 15) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "BriefGate-SpecTracker/3.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    norm = normalize_html_text(raw)
    return {
        "sha256": hashlib.sha256(norm.encode("utf-8")).hexdigest(),
        "content_length": len(norm),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def diff_rule_pack_snapshots(
    packs: List[Dict[str, Any]],
    previous_snapshots: Dict[str, Dict[str, Any]],
    current_snapshots: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Pure diff helper comparing previous vs current source URL digests."""
    changes: List[Dict[str, Any]] = []
    for p in packs:
        pid = p.get("pack_id", "unknown")
        url = p.get("official_source_url", "")
        if not url or pid not in current_snapshots:
            continue
        prev = previous_snapshots.get(pid)
        curr = current_snapshots[pid]
        if prev is None:
            changes.append(
                {
                    "pack_id": pid,
                    "platform": p.get("platform"),
                    "official_source_url": url,
                    "change_type": "BASELINE_RECORDED",
                    "old_sha256": None,
                    "new_sha256": curr["sha256"],
                    "requires_human_review": False,
                }
            )
        elif prev.get("sha256") != curr.get("sha256"):
            changes.append(
                {
                    "pack_id": pid,
                    "platform": p.get("platform"),
                    "official_source_url": url,
                    "change_type": "OFFICIAL_SPEC_CHANGED",
                    "old_sha256": prev.get("sha256"),
                    "new_sha256": curr["sha256"],
                    "requires_human_review": True,
                }
            )
    return changes


def run_tracker(update_baseline: bool = False) -> Dict[str, Any]:
    packs: List[Dict[str, Any]] = []
    for path in sorted(RULE_PACKS_DIR.rglob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("official_source_url"):
            packs.append(data)

    prev_snaps: Dict[str, Dict[str, Any]] = {}
    if SNAPSHOT_FILE.exists():
        prev_snaps = json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))

    curr_snaps: Dict[str, Dict[str, Any]] = {}
    errors: List[Dict[str, str]] = []
    for p in packs:
        pid = p["pack_id"]
        url = p["official_source_url"]
        try:
            curr_snaps[pid] = fetch_url_digest(url)
        except Exception as exc:
            errors.append({"pack_id": pid, "url": url, "error": str(exc)})

    changes = diff_rule_pack_snapshots(packs, prev_snaps, curr_snaps)
    if update_baseline and curr_snaps:
        merged = {**prev_snaps, **curr_snaps}
        SNAPSHOT_FILE.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "checked_packs": len(packs),
        "changes": changes,
        "errors": errors,
        "requires_review_count": sum(1 for c in changes if c["requires_human_review"]),
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Check official ad spec URLs for rule-pack drift.")
    ap.add_argument("--update-baseline", action="store_true")
    args = ap.parse_args()
    print(json.dumps(run_tracker(update_baseline=args.update_baseline), indent=2))
