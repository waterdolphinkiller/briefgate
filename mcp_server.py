"""Native BriefGate MCP Server (Model Context Protocol — JSON-RPC 2.0 over stdio).

Allows Claude Code, Cursor, Windsurf, and autonomous AI creative pipelines to invoke
BriefGate directly as a zero-upload quality gate:
  - briefgate_parse_brief
  - briefgate_validate_manifest
  - briefgate_run_qc
  - briefgate_analyze_impact
  - briefgate_remediate_assets
  - briefgate_export_review_bundle
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from . import __version__
from .asset_intelligence import AssetMatcher, scan_delivery_folder
from .brief_intelligence import BriefParser
from .cache import FingerprintCache
from .certificate import build_delivery_receipt, export_delivery_package
from .client_review import export_client_review_bundle
from .manifest import Manifest, validate_manifest_dict
from .qc_engine import QCEngine
from .remediation import AutoRemediator
from .version_engine import analyze_requirement_change_impact

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "briefgate_parse_brief",
        "description": "Parse a client brief (text or file path) into traceable Requirement Evidence and a draft CDM v1.0 YAML manifest.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Raw brief text (optional if file_path is provided)."},
                "file_path": {"type": "string", "description": "Path to a local brief file (PDF, DOCX, XLSX, CSV, TXT, EML)."},
                "source_name": {"type": "string", "default": "client-brief.txt"},
            },
        },
    },
    {
        "name": "briefgate_validate_manifest",
        "description": "Validate a Creative Delivery Manifest (CDM v1.0) YAML string or file path against the official JSON Schema and expand conditional delivery slots.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "manifest_yaml": {"type": "string"},
                "manifest_path": {"type": "string"},
            },
        },
    },
    {
        "name": "briefgate_run_qc",
        "description": "Run the 5-Layer Multi-Layer QC Engine against a local delivery folder using a CDM v1.0 manifest with SQLite WAL incremental caching.",
        "inputSchema": {
            "type": "object",
            "required": ["delivery_dir"],
            "properties": {
                "delivery_dir": {"type": "string"},
                "manifest_yaml": {"type": "string"},
                "manifest_path": {"type": "string"},
                "enable_ocr": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "briefgate_analyze_impact",
        "description": "Compare Manifest v1 vs v2 to identify changed requirements, affected slots, assets needing re-export, and invalidated approvals.",
        "inputSchema": {
            "type": "object",
            "required": ["old_manifest_path", "new_manifest_path"],
            "properties": {
                "old_manifest_path": {"type": "string"},
                "new_manifest_path": {"type": "string"},
                "delivery_dir": {"type": "string"},
            },
        },
    },
    {
        "name": "briefgate_remediate_assets",
        "description": "Auto-fix deterministic asset failures (CMYK->RGB, resize, compress, naming) and mandatory re-validate every fixed file.",
        "inputSchema": {
            "type": "object",
            "required": ["delivery_dir", "manifest_path", "output_dir"],
            "properties": {
                "delivery_dir": {"type": "string"},
                "manifest_path": {"type": "string"},
                "output_dir": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "briefgate_export_review_bundle",
        "description": "Export delivery-receipt.json, HTML/PDF certificates, and a zero-upload interactive Client Review HTML Bundle with visual safe-zone overlays.",
        "inputSchema": {
            "type": "object",
            "required": ["delivery_dir", "manifest_path", "output_dir"],
            "properties": {
                "delivery_dir": {"type": "string"},
                "manifest_path": {"type": "string"},
                "output_dir": {"type": "string"},
                "enable_ocr": {"type": "boolean", "default": False},
            },
        },
    },
]


def _load_manifest(args: Dict[str, Any]) -> Manifest:
    if args.get("manifest_path"):
        return Manifest.from_file(args["manifest_path"])
    if args.get("manifest_yaml"):
        raw = yaml.safe_load(args["manifest_yaml"])
        errs = validate_manifest_dict(raw)
        if errs:
            raise ValueError("Invalid manifest: " + "; ".join(errs))
        return Manifest(raw)
    raise ValueError("Provide either 'manifest_path' or 'manifest_yaml'.")


def dispatch_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Execute a BriefGate MCP tool call and return structured JSON output."""
    if name == "briefgate_parse_brief":
        parser = BriefParser()
        if arguments.get("file_path"):
            parsed = parser.parse_file(arguments["file_path"])
        elif arguments.get("text"):
            parsed = parser.parse_text(arguments["text"], source_name=arguments.get("source_name", "client-brief.txt"))
        else:
            raise ValueError("Provide either 'file_path' or 'text'.")
        out = parsed.to_dict()
        out["suggested_manifest_yaml"] = yaml.safe_dump(parsed.suggested_manifest, sort_keys=False, allow_unicode=True)
        return out

    if name == "briefgate_validate_manifest":
        if arguments.get("manifest_path"):
            raw = yaml.safe_load(Path(arguments["manifest_path"]).read_text(encoding="utf-8"))
        elif arguments.get("manifest_yaml") is not None:
            raw = yaml.safe_load(arguments["manifest_yaml"])
        else:
            raise ValueError("Provide either 'manifest_path' or 'manifest_yaml'.")
        errors = validate_manifest_dict(raw)
        if errors:
            return {"valid": False, "errors": errors, "slots": []}
        m = Manifest(raw)
        return {
            "valid": True,
            "manifest_sha256": m.sha256,
            "matrix_stats": m.matrix_stats,
            "slot_count": len(m.slots),
            "slots": [s.to_dict() for s in m.slots],
        }

    if name == "briefgate_run_qc":
        if not arguments.get("delivery_dir") or not Path(arguments["delivery_dir"]).is_dir():
            raise ValueError(f"Delivery directory not found: {arguments['delivery_dir']}")
        m = _load_manifest(arguments)
        cache = FingerprintCache()
        try:
            report = QCEngine().run_on_folder(
                arguments["delivery_dir"], m, enable_ocr=bool(arguments.get("enable_ocr", False)), cache=cache
            )
        finally:
            cache.close()
        return report.to_dict()

    if name == "briefgate_analyze_impact":
        m_old = Manifest.from_file(arguments["old_manifest_path"])
        m_new = Manifest.from_file(arguments["new_manifest_path"])
        ddir = arguments.get("delivery_dir")
        assets = scan_delivery_folder(ddir) if (ddir and Path(ddir).exists()) else []
        matches = AssetMatcher().match_assets(assets, m_old.slots) if assets else []
        approved = set(arguments.get("approved_asset_hashes") or [])
        return analyze_requirement_change_impact(m_old, m_new, assets=assets, matches=matches, approved_asset_hashes=approved)

    if name == "briefgate_remediate_assets":
        m = _load_manifest(arguments)
        engine = QCEngine()
        report = engine.run_on_folder(arguments["delivery_dir"], m)
        rem = AutoRemediator(engine)
        slot_by_id = {s.id: s for s in m.slots}
        match_by_path = {mt.asset_path: mt for mt in report.matches}
        actions_out = []
        for asset in report.assets:
            mt = match_by_path.get(asset.file_path)
            slot = slot_by_id.get(mt.slot_id) if (mt and mt.slot_id) else None
            if not slot:
                continue
            failed = [r for r in report.results if r.asset_path == asset.file_path and r.status.value == "FAIL"]
            if not failed:
                continue
            acts = rem.remediate_asset(
                asset.file_path, slot, arguments["output_dir"], failed, dry_run=bool(arguments.get("dry_run", False))
            )
            actions_out.extend([a.to_dict() for a in acts])
        return {"remediation_count": len(actions_out), "actions": actions_out}

    if name == "briefgate_export_review_bundle":
        if not arguments.get("delivery_dir") or not Path(arguments["delivery_dir"]).is_dir():
            raise ValueError(f"Delivery directory not found: {arguments['delivery_dir']}")
        m = _load_manifest(arguments)
        report = QCEngine().run_on_folder(
            arguments["delivery_dir"], m, enable_ocr=bool(arguments.get("enable_ocr", False))
        )
        receipt = build_delivery_receipt(m, report)
        outputs = export_delivery_package(receipt, arguments["output_dir"], include_pdf=True)
        review_html = export_client_review_bundle(
            m, report, receipt, Path(arguments["output_dir"]) / "client-review-bundle.html"
        )
        outputs["client_review_html"] = str(review_html)
        return {"delivery_package_id": receipt["delivery_package_id"], "outputs": outputs}

    raise ValueError(f"Unknown BriefGate MCP tool: {name}")


def handle_jsonrpc_message(msg: Any) -> Optional[Dict[str, Any]]:
    """Process a single JSON-RPC 2.0 MCP request and return a response dict (or None for notifications)."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request: expected JSON object"}}
    req_id = msg.get("id")
    method = msg.get("method", "")
    raw_params = msg.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params: expected JSON object"}}
    params = raw_params or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "briefgate-mcp", "version": __version__},
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            payload = dispatch_tool(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server() -> None:
    """Run blocking JSON-RPC 2.0 MCP server over stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            resp = handle_jsonrpc_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
