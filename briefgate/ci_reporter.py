"""CI/CD Pull Request Markdown & Slack Block Kit Summary Reporter."""

from __future__ import annotations

from typing import Any, Dict, Optional

from .qc_engine import QCRunReport


def format_pr_markdown(
    report: QCRunReport,
    impact: Optional[Dict[str, Any]] = None,
) -> str:
    """Format a scannable GitHub PR / CI Gate summary comment."""
    inv = report.inventory
    cnt = report.counts_by_status
    icon = {"PASS": "✅", "FAIL": "❌", "WARNING": "⚠️", "REVIEW_REQUIRED": "🟣"}.get(
        report.overall_status.value, "⚪"
    )

    lines = [
        f"## {icon} BriefGate Delivery Gate — `{report.overall_status.value}`",
        "",
        f"- **Project:** `{report.project_id}` | **Manifest SHA-256:** `{report.manifest_sha256[:12]}`",
        f"- **Slots:** `{inv.get('matched_slots', 0)}/{inv.get('total_slots', 0)}` matched | **Missing:** `{inv.get('missing_slots', 0)}` | **Assets Scanned:** `{inv.get('total_assets_scanned', 0)}`",
        f"- **6-State Counts:** PASS `{cnt.get('PASS', 0)}` · FAIL `{cnt.get('FAIL', 0)}` · WARN `{cnt.get('WARNING', 0)}` · REVIEW `{cnt.get('REVIEW_REQUIRED', 0)}`",
    ]

    if inv.get("missing_slot_ids"):
        lines.append(f"- **Missing Slots:** `{', '.join(inv['missing_slot_ids'])}`")

    failures = [r for r in report.results if r.status.value in ("FAIL", "REVIEW_REQUIRED")]
    if failures:
        lines.extend(["", "### Action Required", "| Status | Layer | Rule | Slot | Message |", "|---|---|---|---|---|"])
        for r in failures[:25]:
            lines.append(f"| `{r.status.value}` | L{r.layer} | `{r.rule_id}` | `{r.slot_id or '-'}` | {r.message} |")

    if impact and impact.get("total_changes", 0) > 0:
        lines.extend(
            [
                "",
                "### Requirement Change Impact",
                f"- **Changed Rules:** `{impact['total_changes']}`",
                f"- **Assets Needing Re-Export:** `{', '.join(impact.get('assets_need_reexport', [])) or 'None'}`",
                f"- **Invalidated Approvals:** `{', '.join(impact.get('invalidated_approvals', [])) or 'None'}`",
            ]
        )

    return "\n".join(lines) + "\n"


def format_slack_blocks(
    report: QCRunReport,
    impact: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Format a Slack Block Kit webhook payload for agency operations channels."""
    inv = report.inventory
    text_summary = (
        f"*BriefGate Delivery Gate*: `{report.overall_status.value}` for `{report.project_id}`\n"
        f"Slots: {inv.get('matched_slots', 0)}/{inv.get('total_slots', 0)} matched · "
        f"Missing: {inv.get('missing_slots', 0)} · FAIL: {report.counts_by_status.get('FAIL', 0)} · "
        f"REVIEW: {report.counts_by_status.get('REVIEW_REQUIRED', 0)}"
    )
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"BriefGate QC: {report.overall_status.value}"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": text_summary}},
    ]
    if impact and impact.get("assets_need_reexport"):
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Brief Change Impact — Re-export needed:*\n`"
                    + ", ".join(impact["assets_need_reexport"])
                    + "`",
                },
            }
        )
    return {"text": f"BriefGate {report.overall_status.value}: {report.project_id}", "blocks": blocks}
