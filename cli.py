"""BriefGate CLI — Turn client briefs into verifiable delivery contracts from the terminal."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import click
import yaml
from rich.console import Console
from rich.table import Table

from . import __version__
from .asset_intelligence import AssetMatcher, scan_delivery_folder
from .brief_intelligence import BriefParser
from .cache import FingerprintCache
from .certificate import build_delivery_receipt, export_delivery_package
from .db import EvidenceDB
from .manifest import Manifest, list_rule_packs, validate_manifest_dict
from .qc_engine import QCEngine
from .remediation import AutoRemediator
from .version_engine import analyze_requirement_change_impact

console = Console()

STARTER_MANIFEST = """manifest_version: "1.0"

project:
  id: "CAMPAIGN-2026-001"
  client: "Demo Brand"
  name: "Summer Campaign"
  deadline: "2026-12-31T23:59:00+08:00"
  naming_convention: "{platform}_{slot}_{language}_{version}"

brief:
  version: 1
  source: "client-brief-v1.txt"

cross_asset_rules:
  expected_price: "RM99"
  expected_promo_code: "SAVE20"
  expected_campaign_date: "31 Dec"
  require_consistent_entities: true

delivery:
  slots:
    - id: "video-ms-916"
      type: "video"
      platform: "TikTok"
      market: "MY"
      language: "ms-MY"
      rule_pack: "tiktok/in-feed"
      required: true
      count: 1
      requirements:
        duration:
          max_seconds: 15
        subtitles:
          required: true
          language: "ms-MY"

    - id: "image-en-square"
      type: "image"
      platform: "Meta"
      market: "MY"
      language: "en"
      rule_pack: "google-ads/pmax"
      required: true
      count: 1
      requirements:
        format:
          allowed: ["jpg", "png"]
        aspect_ratio:
          value: "1:1"

approval:
  human_review_required: true
  ai_results_require_confirmation: true
  require_zero_fail: true
"""


@click.group()
@click.version_option(version=__version__, prog_name="briefgate")
def main() -> None:
    """BriefGate — The Creative Delivery Contract & Verification Platform."""


@main.command()
@click.argument("directory", type=click.Path(), default=".")
def init(directory: str) -> None:
    """Initialize a new BriefGate campaign workspace with starter CDM v1.0 manifest."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    (target / "delivery").mkdir(exist_ok=True)
    (target / "reports").mkdir(exist_ok=True)
    manifest_path = target / "campaign.yaml"
    if not manifest_path.exists():
        manifest_path.write_text(STARTER_MANIFEST, encoding="utf-8")
    db = EvidenceDB(target / ".briefgate" / "evidence.sqlite")
    db.upsert_project("CAMPAIGN-2026-001", "Demo Brand", "Summer Campaign", "2026-12-31T23:59:00+08:00")
    db.close()
    console.print(f"[green]Initialized BriefGate workspace at[/green] {target.resolve()}")
    console.print(f"  Manifest: {manifest_path}")
    console.print(f"  Delivery folder: {target / 'delivery'}")


@main.group()
def brief() -> None:
    """Parse and inspect client briefs (PDF, DOCX, XLSX, CSV, TXT, EML)."""


@brief.command("parse")
@click.argument("brief_file", type=click.Path(exists=True))
@click.option("--out", "-o", type=click.Path(), help="Write draft CDM YAML manifest to this path.")
@click.option("--json-out", is_flag=True, help="Print full parsed RequirementEvidence as JSON.")
def brief_parse(brief_file: str, out: Optional[str], json_out: bool) -> None:
    """Extract traceable Requirement Evidence and draft Manifest from a client brief."""
    parser = BriefParser()
    parsed = parser.parse_file(brief_file)

    if out:
        Path(out).write_text(
            yaml.safe_dump(parsed.suggested_manifest, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        console.print(f"[green]Draft manifest written to[/green] {out} (review & confirm rules before activation)")

    if json_out:
        click.echo(json.dumps(parsed.to_dict(), indent=2, ensure_ascii=False))
        return

    table = Table(title=f"Parsed Requirements — {parsed.source_file}")
    table.add_column("ID", style="cyan")
    table.add_column("Type")
    table.add_column("Rule")
    table.add_column("Source")
    table.add_column("Conf")
    table.add_column("Status")
    for r in parsed.requirements:
        table.add_row(
            r.requirement_id,
            r.requirement_type.value,
            r.parsed_rule,
            f"p.{r.page} ¶{r.paragraph}",
            f"{r.confidence:.2f}",
            r.status.value,
        )
    console.print(table)
    if parsed.conflicts:
        console.print(f"[bold red]Detected {len(parsed.conflicts)} brief conflict(s):[/bold red]")
        for c in parsed.conflicts:
            console.print(f"  - {c.description}")


@main.group()
def manifest() -> None:
    """Validate and inspect Creative Delivery Manifests (CDM v1.0)."""


@manifest.command("validate")
@click.argument("manifest_file", type=click.Path(exists=True))
def manifest_validate(manifest_file: str) -> None:
    """Validate a YAML or JSON manifest against the CDM v1.0 JSON Schema."""
    p = Path(manifest_file)
    data = json.loads(p.read_text(encoding="utf-8")) if p.suffix.lower() == ".json" else yaml.safe_load(p.read_text(encoding="utf-8"))
    errors = validate_manifest_dict(data)
    if errors:
        console.print("[bold red]Manifest validation FAILED:[/bold red]")
        for err in errors:
            console.print(f"  - {err}")
        sys.exit(1)
    m = Manifest(data, source_path=str(p))
    console.print(f"[green]Manifest valid (CDM v{m.manifest_version})[/green] — {len(m.slots)} resolved slot(s), SHA-256: {m.sha256[:16]}")


@main.command()
@click.argument("manifest_file", type=click.Path(exists=True))
def matrix(manifest_file: str) -> None:
    """Display the resolved conditional Delivery Matrix for a manifest."""
    m = Manifest.from_file(manifest_file)
    if m.matrix_stats:
        console.print(
            f"Matrix Expansion: theoretical={m.matrix_stats['theoretical_combinations']}, "
            f"excluded={m.matrix_stats['excluded_combinations']}, active={m.matrix_stats['active_slots']}"
        )
    table = Table(title=f"Delivery Matrix — {m.project.get('name')}")
    table.add_column("Slot ID", style="cyan")
    table.add_column("Type")
    table.add_column("Platform")
    table.add_column("Market")
    table.add_column("Lang")
    table.add_column("Rule Pack")
    table.add_column("Required")
    for s in m.slots:
        table.add_row(s.id, s.type, s.platform, s.market, s.language, s.rule_pack or "-", "Yes" if s.required else "No")
    console.print(table)


@main.command()
@click.argument("delivery_dir", type=click.Path(exists=True))
@click.option("--manifest", "-m", "manifest_file", required=True, type=click.Path(exists=True))
@click.option("--ocr/--no-ocr", default=False, help="Enable local Tesseract OCR for content & cross-asset checks.")
@click.option("--export-dir", type=click.Path(), help="Export delivery-receipt.json, HTML & PDF certificates.")
@click.option("--json-out", is_flag=True, help="Print full JSON report.")
def check(delivery_dir: str, manifest_file: str, ocr: bool, export_dir: Optional[str], json_out: bool) -> None:
    """Run the 5-Layer Multi-Layer QC Engine against a delivery folder."""
    m = Manifest.from_file(manifest_file)
    engine = QCEngine()
    cache = FingerprintCache()
    try:
        report = engine.run_on_folder(delivery_dir, m, enable_ocr=ocr, cache=cache)
    finally:
        cache.close()

    # Persist to local evidence DB
    db = EvidenceDB()
    db.upsert_project(
        m.project.get("id", "UNKNOWN"),
        m.project.get("client", "Client"),
        m.project.get("name", "Campaign"),
        m.project.get("deadline"),
    )
    run_id = db.save_validation_run(
        m.project.get("id", "UNKNOWN"),
        __version__,
        report.overall_status.value,
        report.inventory,
        [r.to_dict() for r in report.results],
    )

    if export_dir:
        receipt = build_delivery_receipt(m, report)
        outputs = export_delivery_package(receipt, export_dir, include_pdf=True)
        db.save_delivery_receipt(
            m.project.get("id", "UNKNOWN"),
            receipt["delivery_package_id"],
            receipt,
            receipt["integrity_digest"]["payload_sha256"],
            run_id=run_id,
            brief_version=m.brief.get("version"),
            manifest_sha256=m.sha256,
        )
        if not json_out:
            console.print(f"[green]Delivery package exported to[/green] {export_dir}: {list(outputs.keys())}")
    db.close()

    if json_out:
        click.echo(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        return

    color = {"PASS": "green", "FAIL": "red", "WARNING": "yellow", "REVIEW_REQUIRED": "magenta"}.get(
        report.overall_status.value, "white"
    )
    console.print(f"\nOverall Status: [bold {color}]{report.overall_status.value}[/bold {color}]")
    console.print(
        f"Slots: {report.inventory['matched_slots']}/{report.inventory['total_slots']} matched, "
        f"{report.inventory['missing_slots']} missing | Assets scanned: {report.inventory['total_assets_scanned']}"
    )

    table = Table(title="QC Validation Results")
    table.add_column("Status")
    table.add_column("Layer")
    table.add_column("Rule")
    table.add_column("Slot")
    table.add_column("Message")
    for r in report.results:
        table.add_row(r.status.value, f"L{r.layer}", r.rule_id, r.slot_id or "-", r.message)
    console.print(table)


@main.command()
@click.option("--old", "old_manifest", required=True, type=click.Path(exists=True))
@click.option("--new", "new_manifest", required=True, type=click.Path(exists=True))
@click.option("--delivery", "delivery_dir", type=click.Path(exists=True), help="Optional delivery folder to evaluate asset impact.")
@click.option("--json-out", is_flag=True)
def impact(old_manifest: str, new_manifest: str, delivery_dir: Optional[str], json_out: bool) -> None:
    """Analyze Requirement Change Impact between two Manifest versions."""
    m_old = Manifest.from_file(old_manifest)
    m_new = Manifest.from_file(new_manifest)
    assets = scan_delivery_folder(delivery_dir) if delivery_dir else []
    matches = AssetMatcher().match_assets(assets, m_old.slots) if assets else []
    result = analyze_requirement_change_impact(m_old, m_new, assets=assets, matches=matches)

    if json_out:
        click.echo(json.dumps(result, indent=2, ensure_ascii=False))
        return

    console.print(f"[bold]Requirement Change Impact[/bold] — {result['total_changes']} change(s)")
    console.print(f"  Assets needing re-export: {result['assets_need_reexport'] or 'None'}")
    console.print(f"  Assets still valid:       {result['assets_still_valid'] or 'None'}")
    for imp in result["impacts"]:
        console.print(
            f"  - [{imp['change_type']}] {imp['slot_id']} :: {imp['rule_path']} "
            f"({imp['old_value']} -> {imp['new_value']})"
        )


@main.command()
@click.argument("delivery_dir", type=click.Path(exists=True))
@click.option("--manifest", "-m", "manifest_file", required=True, type=click.Path(exists=True))
@click.option("--out", "-o", "output_dir", default="./remediated", type=click.Path())
@click.option("--dry-run", is_flag=True)
def remediate(delivery_dir: str, manifest_file: str, output_dir: str, dry_run: bool) -> None:
    """Auto-remediate deterministic asset failures and re-validate every fixed file."""
    m = Manifest.from_file(manifest_file)
    engine = QCEngine()
    report = engine.run_on_folder(delivery_dir, m)
    rem = AutoRemediator(engine)
    slot_by_id = {s.id: s for s in m.slots}
    match_by_path = {mt.asset_path: mt for mt in report.matches}

    total_actions = 0
    for asset in report.assets:
        mt = match_by_path.get(asset.file_path)
        slot = slot_by_id.get(mt.slot_id) if (mt and mt.slot_id) else None
        if not slot:
            continue
        failed = [r for r in report.results if r.asset_path == asset.file_path and r.status.value == "FAIL"]
        if not failed:
            continue
        actions = rem.remediate_asset(asset.file_path, slot, output_dir, failed, dry_run=dry_run)
        for act in actions:
            total_actions += 1
            console.print(f"[{act.action_type}] {act.asset_path} -> {act.details} (revalidated={act.revalidation_passed})")
    if total_actions == 0:
        console.print("[green]No auto-remediable failures found.[/green]")


@main.command()
@click.option("--project", required=True, help="Project ID.")
@click.option("--target", required=True, help="Target rule/asset/slot ID.")
@click.option("--decision", type=click.Choice(["APPROVED", "REJECTED", "EXCEPTION_GRANTED", "CONFIRMED"]), default="APPROVED")
@click.option("--reviewer", default="Producer")
@click.option("--notes", default="")
def approve(project: str, target: str, decision: str, reviewer: str, notes: str) -> None:
    """Record a traceable human review/approval decision in the local evidence database."""
    db = EvidenceDB()
    rec = db.record_human_decision(project, "validation_result", target, decision, reviewer, notes)
    db.close()
    console.print(f"[green]Recorded decision {rec['decision_id']}[/green]: {decision} on {target} by {reviewer}")


@main.group()
def report() -> None:
    """Export Delivery Receipts and Certificates."""


@report.command("export")
@click.argument("delivery_dir", type=click.Path(exists=True))
@click.option("--manifest", "-m", "manifest_file", required=True, type=click.Path(exists=True))
@click.option("--format", "fmt", type=click.Choice(["json", "html", "pdf", "all"]), default="all")
@click.option("--out", "-o", "out_dir", default="./reports", type=click.Path())
def report_export(delivery_dir: str, manifest_file: str, fmt: str, out_dir: str) -> None:
    """Generate delivery-receipt.json and printable HTML/PDF Delivery Certificates."""
    m = Manifest.from_file(manifest_file)
    qc = QCEngine().run_on_folder(delivery_dir, m)
    receipt = build_delivery_receipt(m, qc)
    outputs = export_delivery_package(receipt, out_dir, include_pdf=(fmt in ("pdf", "all")))
    console.print(f"[green]Exported delivery receipt ({receipt['delivery_package_id']}):[/green]")
    for k, v in outputs.items():
        console.print(f"  {k}: {v}")


@main.command("rule-packs")
def rule_packs_cmd() -> None:
    """List installed official & custom platform rule packs."""
    table = Table(title="BriefGate Rule Packs")
    table.add_column("Pack ID", style="cyan")
    table.add_column("Platform")
    table.add_column("Placement")
    table.add_column("Version")
    table.add_column("Last Checked")
    for p in list_rule_packs():
        table.add_row(
            p.get("pack_id", ""),
            p.get("platform", ""),
            p.get("placement", ""),
            p.get("rule_version", ""),
            p.get("last_checked_date", ""),
        )
    console.print(table)


@main.command()
@click.option("--host", default="127.0.0.1")
@click.option("--port", default=8420, type=int)
def serve(host: str, port: int) -> None:
    """Start the local-first BriefGate Web Dashboard & REST API."""
    import uvicorn

    console.print(f"[bold green]BriefGate Local Studio running at[/bold green] http://{host}:{port}")
    uvicorn.run("briefgate.server:app", host=host, port=port, log_level="info")



@main.command()
def mcp() -> None:
    """Start the native JSON-RPC 2.0 MCP Server over stdio (for Claude Code, Cursor & AI Agents)."""
    from .mcp_server import run_stdio_server

    run_stdio_server()


@main.command("review-bundle")
@click.argument("delivery_dir", type=click.Path(exists=True))
@click.option("--manifest", "-m", "manifest_file", required=True, type=click.Path(exists=True))
@click.option("--out", "-o", "output_html", default="./reports/client-review-bundle.html", type=click.Path())
@click.option("--ocr/--no-ocr", default=False)
def review_bundle_cmd(delivery_dir: str, manifest_file: str, output_html: str, ocr: bool) -> None:
    """Generate a single-file Zero-Upload Interactive Client Review HTML Bundle with Safe-Zone Overlays."""
    from .client_review import export_client_review_bundle

    m = Manifest.from_file(manifest_file)
    cache = FingerprintCache()
    try:
        report = QCEngine().run_on_folder(delivery_dir, m, enable_ocr=ocr, cache=cache)
    finally:
        cache.close()
    receipt = build_delivery_receipt(m, report)
    out = export_client_review_bundle(m, report, receipt, output_html)
    console.print(f"[green]Client Review Bundle generated:[/green] {out}")


@main.command("ci-report")
@click.argument("delivery_dir", type=click.Path(exists=True))
@click.option("--manifest", "-m", "manifest_file", required=True, type=click.Path(exists=True))
@click.option("--old-manifest", type=click.Path(exists=True), help="Previous manifest for Requirement Change Impact.")
@click.option("--ocr/--no-ocr", default=False)
@click.option("--out-md", type=click.Path(), help="Write GitHub PR Markdown report.")
@click.option("--out-slack", type=click.Path(), help="Write Slack Block Kit JSON payload.")
@click.option("--export-bundle", type=click.Path(), help="Also export zero-upload Client Review HTML Bundle.")
@click.option("--github-step-summary", is_flag=True, help="Append Markdown summary to $GITHUB_STEP_SUMMARY if set.")
def ci_report_cmd(
    delivery_dir: str,
    manifest_file: str,
    old_manifest: Optional[str],
    ocr: bool,
    out_md: Optional[str],
    out_slack: Optional[str],
    export_bundle: Optional[str],
    github_step_summary: bool,
) -> None:
    """Run QC + optional Change Impact and emit GitHub PR Markdown, Slack Block Kit & Delivery Receipt."""
    import os
    from .ci_reporter import format_pr_markdown, format_slack_blocks
    from .client_review import export_client_review_bundle

    m = Manifest.from_file(manifest_file)
    cache = FingerprintCache()
    try:
        report = QCEngine().run_on_folder(delivery_dir, m, enable_ocr=ocr, cache=cache)
    finally:
        cache.close()

    impact_data = None
    if old_manifest:
        m_old = Manifest.from_file(old_manifest)
        impact_data = analyze_requirement_change_impact(m_old, m, assets=report.assets, matches=report.matches)

    receipt = build_delivery_receipt(m, report)
    md = format_pr_markdown(report, impact=impact_data)
    slack = format_slack_blocks(report, impact=impact_data)

    if out_md:
        out_md_p = Path(out_md)
        out_md_p.parent.mkdir(parents=True, exist_ok=True)
        out_md_p.write_text(md, encoding="utf-8")
        (out_md_p.parent / "delivery-receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    if out_slack:
        out_sl_p = Path(out_slack)
        out_sl_p.parent.mkdir(parents=True, exist_ok=True)
        out_sl_p.write_text(json.dumps(slack, indent=2, ensure_ascii=False), encoding="utf-8")
    if export_bundle:
        export_client_review_bundle(m, report, receipt, export_bundle)
    if github_step_summary and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(md + "\n")

    console.print(md)


if __name__ == "__main__":
    main()
