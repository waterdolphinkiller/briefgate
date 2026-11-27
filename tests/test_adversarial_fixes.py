"""Adversarial Security, Fuzzing & Concurrency Regression Suite (v3.2.0 Hardening)."""

from __future__ import annotations

import asyncio
import io
import os
import shutil
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

from fastapi import HTTPException, UploadFile

from briefgate.asset_intelligence import inspect_asset
from briefgate.brief_intelligence import BriefParser
from briefgate.certificate import build_delivery_receipt, export_certificate_pdf, render_certificate_html
from briefgate.client_review import render_client_review_bundle_html
from briefgate.cross_asset import run_cross_asset_consistency
from briefgate.db import EvidenceDB
from briefgate.manifest import Manifest, expand_conditional_matrix, load_rule_pack, validate_manifest_dict
from briefgate.mcp_server import handle_jsonrpc_message
from briefgate.models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus
from briefgate.qc_engine import QCEngine
from briefgate.remediation import AutoRemediator
from briefgate.rule_evaluator import evaluate_rule
from briefgate.server import SafeZonePreviewRequest, api_preview_safezone, api_upload_brief
from briefgate.version_engine import analyze_requirement_change_impact


class TestAdversarialHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bg_adv_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_adv_01_brief_corrupt_files_html_eml_and_multilingual_regex(self) -> None:
        parser = BriefParser()
        # Corrupt PDF raises clean ValueError (not raw PdfReadError)
        bad_pdf = self.tmp / "corrupt.pdf"
        bad_pdf.write_bytes(b"%PDF-1.7\nCORRUPT")
        with self.assertRaises(ValueError):
            parser.parse_file(bad_pdf)

        # HTML-only multipart EML extracts requirements
        eml = self.tmp / "html_only.eml"
        eml.write_text(
            "From: a@b.com\nSubject: Promo\nMIME-Version: 1.0\nContent-Type: multipart/alternative; boundary=bnd\n\n"
            "--bnd\nContent-Type: text/html\n\n<html><body><p>TikTok 9:16 video max 15 seconds. Price $49.99 and RM 1,299.00.</p></body></html>\n--bnd--\n",
            encoding="utf-8",
        )
        parsed_eml = parser.parse_file(eml)
        keys = {r.rule_key for r in parsed_eml.requirements}
        self.assertIn("duration.max_seconds", keys)
        prices = [r.expected_value for r in parsed_eml.requirements if r.rule_key == "cross_asset.expected_price"]
        self.assertIn("$49.99", prices)
        self.assertIn("RM1299", prices)

        # CJK subtitles, comma resolution, 满300减50, promo stop-word, multi-LUFS
        parsed_cjk = parser.parse_text(
            "分辨率 1,080 × 1,920，必须加中文字幕，活动满300减50。Promo code is required. Audio: -14 LUFS and -16 LUFS."
        )
        self.assertTrue(any(r.rule_key == "resolution" and r.expected_value == {"width": 1080, "height": 1920} for r in parsed_cjk.requirements))
        self.assertTrue(any(r.rule_key == "subtitles.required" for r in parsed_cjk.requirements))
        self.assertTrue(any(r.expected_value == "满300减50" for r in parsed_cjk.requirements))
        self.assertFalse(any(r.expected_value == "REQUIRED" for r in parsed_cjk.requirements))
        self.assertTrue(any(c.rule_key == "audio.target_lufs" for c in parsed_cjk.conflicts))

    def test_adv_02_manifest_path_traversal_null_guards_and_regex_validation(self) -> None:
        # Path traversal blocked
        self.assertIsNone(load_rule_pack("../examples/summer-campaign/campaign-v1"))

        # Malformed regex caught at schema validation
        errs = validate_manifest_dict(
            {
                "manifest_version": "1.0",
                "project": {"id": "P", "client": "C", "name": "N"},
                "delivery": {
                    "slots": [
                        {"id": "s1", "type": "image", "requirements": {"naming": {"pattern": "[unclosed("}}}
                    ]
                },
            }
        )
        self.assertTrue(any("invalid regex" in e for e in errs))

        # Null & empty exclude_when guards
        slots, stats = expand_conditional_matrix(
            {"dimensions": {"platform": ["TikTok", "Meta"], "bad_str": "ABC"}, "exclude_when": [{}, {"x": None}]}
        )
        self.assertEqual(stats["active_slots"], 2)

    def test_adv_03_zip_slip_script_evasion_bom_vtt_and_remediation_safety(self) -> None:
        # Zip Slip + protocol-relative external script
        evil_zip = self.tmp / "evil_ad.zip"
        with zipfile.ZipFile(evil_zip, "w") as zf:
            zf.writestr("../evil.txt", "pwn")
            zf.writestr("index.html", '<script src="//evil.test/x.js"></script><script>var clickTag="x";</script>')
        m = Manifest(
            {
                "manifest_version": "1.0",
                "project": {"id": "H5", "client": "C", "name": "N"},
                "delivery": {
                    "slots": [{"id": "h5", "type": "html5", "requirements": {"html5": {"disallow_external_scripts": True}}}]
                },
            }
        )
        rep = QCEngine().run_on_assets([inspect_asset(evil_zip)], m)
        rmap = {r.rule_id: r.status for r in rep.results}
        self.assertEqual(rmap.get("L1.html5.zip_slip_safe"), ValidationStatus.FAIL)
        self.assertEqual(rmap.get("L3.html5.no_external_scripts"), ValidationStatus.FAIL)

        # BOM + WebVTT MM:SS.mmm short timestamp
        vtt = self.tmp / "short.vtt"
        vtt.write_bytes("\ufeffWEBVTT\r\n\r\n00:01.000 --> 00:02.500 align:start\r\nHello\r\n".encode("utf-8"))
        m_sub = Manifest({"manifest_version": "1.0", "project": {"id": "S", "client": "C", "name": "N"}, "delivery": {"slots": [{"id": "sub", "type": "subtitle"}]}})
        rep_sub = QCEngine().run_on_assets([inspect_asset(vtt)], m_sub)
        self.assertTrue(any(r.rule_id == "L2.subtitle.timeline_integrity" and r.status == ValidationStatus.PASS for r in rep_sub.results))

        # Corrupt 0-byte image remediation does not crash
        empty_png = self.tmp / "empty.png"
        empty_png.write_bytes(b"")
        slot = DeliverableSlot(id="../escaped", type="image", requirements={"color_mode": {"allowed": ["RGB"]}, "naming": {"template": "{slot}", "pattern": r"^STRICT_\d+\.png$"}})
        acts = AutoRemediator().remediate_asset(
            empty_png,
            slot,
            self.tmp / "rem_out",
            [ValidationResult("L2.image.color_mode", 2, "T", ValidationStatus.FAIL, str(empty_png), "x", slot.id, ["RGB"], "CMYK", "bad")],
        )
        self.assertFalse(acts[0].executed)
        self.assertFalse(acts[0].revalidation_passed)

        # Cross-asset normalized price & word-boundary banned words
        a1 = AssetMetadata("a.srt", "a.srt", "srt", "text/plain", "subtitle", 10, "h1", "", "", ocr_text="Class act. Price RM 99.00 UTF8")
        ca = run_cross_asset_consistency([a1], {"expected_price": "RM99", "expected_promo_code": "SAVE20", "banned_words": ["ASS"]})
        self.assertEqual(len(ca.validation_results), 0)

    def test_adv_04_xss_escaping_pdf_xml_and_sqlite_concurrency(self) -> None:
        xss = '"><img src=x onerror=alert(1)>'
        m = Manifest({"manifest_version": "1.0", "project": {"id": f"P-{xss}", "client": xss, "name": xss}, "delivery": {"slots": []}})
        rep = QCEngine().run_on_assets([], m)
        receipt = build_delivery_receipt(m, rep, package_id=f"PKG-{xss}")

        # PDF export handles XML special chars without crashing
        pdf_out = export_certificate_pdf(receipt, self.tmp / "xss_cert.pdf")
        self.assertTrue(pdf_out.exists())

        # HTML certificate & Client Review Bundle escape XSS payloads
        cert_html = render_certificate_html(receipt)
        self.assertNotIn("<img src=x onerror=alert(1)>", cert_html)
        rev_html = render_client_review_bundle_html(m, rep, receipt)
        self.assertIn("function esc(v)", rev_html)

        # 8 concurrent threads sharing ONE EvidenceDB instance -> 0 errors
        db = EvidenceDB(self.tmp / "concurrent.sqlite")
        errors = []
        def worker(i: int) -> None:
            try:
                for j in range(15):
                    db.upsert_project(f"P{i}", "Client", f"Name {j}")
                    db.record_human_decision(f"P{i}", "validation_result", f"R{j}", "APPROVED", f"User{i}")
                    db.list_projects()
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        db.close()
        self.assertEqual(errors, [])

    def test_adv_05_server_mcp_and_impact_edge_cases(self) -> None:
        # Directory path passed to safezone preview -> HTTP 404 (not 500)
        with self.assertRaises(HTTPException) as ctx:
            api_preview_safezone(SafeZonePreviewRequest(file_path=str(self.tmp)))
        self.assertEqual(ctx.exception.status_code, 404)

        # Path traversal filename ".." in brief upload -> sanitized safely
        os.environ["BRIEFGATE_UPLOADS_DIR"] = str(self.tmp / "uploads")
        uf = UploadFile(filename="..", file=io.BytesIO(b"TikTok 9:16 max 15 seconds."))
        res = asyncio.run(api_upload_brief(uf))
        self.assertGreaterEqual(len(res["requirements"]), 1)

        # MCP non-dict msg & params -> clean JSON-RPC error codes
        r1 = handle_jsonrpc_message([1, 2, 3])
        self.assertEqual(r1["error"]["code"], -32600)
        r2 = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": "bad"})
        self.assertEqual(r2["error"]["code"], -32602)
        r3 = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "briefgate_run_qc", "arguments": {"delivery_dir": "/nonexistent_xyz_999", "manifest_yaml": ""}}})
        self.assertTrue(r3["result"]["isError"])

        # Impact: SLOT_REMOVED invalidates approvals & evaluate_rule handles bad types cleanly
        a = AssetMetadata("v.mp4", "v.mp4", "mp4", "video/mp4", "video", 100, "sha_v1", "", "", duration_seconds=10.0)
        self.assertIsNone(evaluate_rule(a, "duration.max_seconds", "15s").passed)
        m1 = Manifest({"manifest_version": "1.0", "project": {"id": "P", "client": "C", "name": "N"}, "delivery": {"slots": [{"id": "old_slot", "type": "video"}]}})
        m2 = Manifest({"manifest_version": "1.0", "project": {"id": "P", "client": "C", "name": "N"}, "delivery": {"slots": [{"id": "new_slot", "type": "video"}]}})
        from briefgate.models import SlotMatch
        imp = analyze_requirement_change_impact(m1, m2, assets=[a], matches=[SlotMatch("v.mp4", "sha_v1", "old_slot", 0.9)], approved_asset_hashes={"sha_v1"})
        self.assertIn("v.mp4", imp["invalidated_approvals"])


if __name__ == "__main__":
    unittest.main()
