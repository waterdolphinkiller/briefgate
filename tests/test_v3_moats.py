"""v3.0 Competitive Moats Test Suite:
1. Native MCP Server (JSON-RPC 2.0 initialize, tools/list, tools/call)
2. Visual Safe-Zone Overlay Generator (TikTok / Instagram Reels PNG + base64 URI)
3. Zero-Upload Interactive Client Review HTML Bundle
4. GitHub Action PR Markdown & Slack Block Kit CI Reporter
5. Official Ad Spec Change Tracker Snapshot Diff Engine
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner

from briefgate.asset_intelligence import inspect_asset
from briefgate.certificate import build_delivery_receipt
from briefgate.ci_reporter import format_pr_markdown, format_slack_blocks
from briefgate.cli import main as cli_main
from briefgate.client_review import export_client_review_bundle
from briefgate.manifest import Manifest
from briefgate.mcp_server import handle_jsonrpc_message
from briefgate.qc_engine import QCEngine
from briefgate.visual_evidence import build_asset_preview_data_uri, save_safe_zone_preview_png
from scripts.check_spec_updates import diff_rule_pack_snapshots, normalize_html_text
from tests.generate_fixtures import generate_all_fixtures

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBriefGateV3Moats(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="briefgate_v3_test_"))
        cls.fixtures = generate_all_fixtures(cls.tmp_dir / "fixtures")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def test_v3_01_native_mcp_server_jsonrpc(self) -> None:
        init_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "briefgate-mcp")

        list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = [t["name"] for t in list_resp["result"]["tools"]]
        self.assertIn("briefgate_parse_brief", tool_names)
        self.assertIn("briefgate_run_qc", tool_names)
        self.assertIn("briefgate_export_review_bundle", tool_names)

        # Call briefgate_parse_brief via MCP
        call_resp = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "briefgate_parse_brief",
                    "arguments": {"text": "TikTok 9:16 video max 15 seconds. Price RM99. Code SAVE20."},
                },
            }
        )
        self.assertFalse(call_resp["result"]["isError"])
        payload = json.loads(call_resp["result"]["content"][0]["text"])
        self.assertGreaterEqual(len(payload["requirements"]), 3)

        # Call briefgate_export_review_bundle via MCP
        bundle_out = self.tmp_dir / "mcp_bundle"
        exp_resp = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "briefgate_export_review_bundle",
                    "arguments": {
                        "delivery_dir": str(self.tmp_dir / "fixtures"),
                        "manifest_path": str(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml"),
                        "output_dir": str(bundle_out),
                    },
                },
            }
        )
        self.assertFalse(exp_resp["result"]["isError"])
        self.assertTrue((bundle_out / "client-review-bundle.html").exists())
        self.assertTrue((bundle_out / "delivery-receipt.json").exists())

    def test_v3_02_visual_safe_zone_overlays(self) -> None:
        m = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml")
        vid = inspect_asset(self.fixtures["normal_mp4"])
        slot = m.get_slot("video-ms-916")

        uri = build_asset_preview_data_uri(vid, slot=slot)
        self.assertIsNotNone(uri)
        self.assertTrue(uri.startswith("data:image/jpeg;base64,"))

        out_png = save_safe_zone_preview_png(vid, self.tmp_dir / "safezone.png", slot=slot)
        self.assertIsNotNone(out_png)
        self.assertTrue(out_png.exists())
        self.assertGreater(out_png.stat().st_size, 2000)

    def test_v3_03_zero_upload_client_review_bundle(self) -> None:
        m = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml")
        delivery = self.tmp_dir / "review_dir"
        delivery.mkdir(exist_ok=True)
        shutil.copy2(self.fixtures["normal_mp4"], delivery / "tiktok_video-ms-916_v1.mp4")
        shutil.copy2(self.fixtures["trans_png"], delivery / "meta_image-en-square_v1.png")

        report = QCEngine().run_on_folder(str(delivery), m)
        receipt = build_delivery_receipt(m, report)
        out_html = export_client_review_bundle(m, report, receipt, self.tmp_dir / "review.html")
        content = out_html.read_text(encoding="utf-8")
        self.assertIn("data:image/jpeg;base64,", content)
        self.assertIn("exportSignedReceipt", content)
        self.assertIn("BriefGate Zero-Upload Client Review", content)

    def test_v3_04_ci_pr_markdown_slack_and_cli(self) -> None:
        m = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml")
        report = QCEngine().run_on_folder(str(self.tmp_dir / "fixtures"), m)
        md = format_pr_markdown(report)
        self.assertIn("BriefGate Delivery Gate", md)
        slack = format_slack_blocks(report)
        self.assertIn("blocks", slack)

        runner = CliRunner()
        md_out = self.tmp_dir / "pr.md"
        slack_out = self.tmp_dir / "slack.json"
        res = runner.invoke(
            cli_main,
            [
                "ci-report",
                str(self.tmp_dir / "fixtures"),
                "-m",
                str(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml"),
                "--old-manifest",
                str(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v2.yaml"),
                "--out-md",
                str(md_out),
                "--out-slack",
                str(slack_out),
            ],
        )
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertTrue(md_out.exists())
        self.assertTrue(slack_out.exists())
        self.assertIn("Requirement Change Impact", md_out.read_text(encoding="utf-8"))

    def test_v3_05_spec_tracker_diff_engine(self) -> None:
        norm = normalize_html_text("<html><script>x=1</script><body>Max <b>60s</b> video</body></html>")
        self.assertEqual(norm, "Max 60s video")

        packs = [{"pack_id": "tiktok/in-feed", "platform": "TikTok", "official_source_url": "https://ads.tiktok.com/help"}]
        prev = {"tiktok/in-feed": {"sha256": "aaa"}}
        curr = {"tiktok/in-feed": {"sha256": "bbb"}}
        changes = diff_rule_pack_snapshots(packs, prev, curr)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["change_type"], "OFFICIAL_SPEC_CHANGED")
        self.assertTrue(changes[0]["requires_human_review"])


    def test_v3_06_ui_drag_drop_safezone_and_review_download(self) -> None:
        import asyncio
        import io
        import os
        import time
        from fastapi import UploadFile
        from briefgate.server import (
            ExportRequest,
            SafeZonePreviewRequest,
            api_download_review_bundle,
            api_get_qc_job,
            api_preview_safezone,
            api_upload_and_run_qc,
            api_upload_brief,
            serve_dashboard,
        )

        os.environ["BRIEFGATE_DB_PATH"] = str(self.tmp_dir / "v31_ui.sqlite")
        os.environ["BRIEFGATE_CACHE_PATH"] = str(self.tmp_dir / "v31_cache.sqlite")
        os.environ["BRIEFGATE_UPLOADS_DIR"] = str(self.tmp_dir / "v31_uploads")

        # 1. Brief drag-and-drop upload (PDF)
        pdf_bytes = self.fixtures["brief_pdf"].read_bytes()
        uf_brief = UploadFile(filename="client-brief.pdf", file=io.BytesIO(pdf_bytes))
        brief_res = asyncio.run(api_upload_brief(uf_brief))
        self.assertGreaterEqual(len(brief_res["requirements"]), 3)

        # 2. Media drag-and-drop upload & SSE background QC job
        manifest_yaml = (REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml").read_text(encoding="utf-8")
        uf_png = UploadFile(filename="meta_image-en-square_v1.png", file=io.BytesIO(self.fixtures["trans_png"].read_bytes()))
        uf_vid = UploadFile(filename="tiktok_video-ms-916_v1.mp4", file=io.BytesIO(self.fixtures["normal_mp4"].read_bytes()))
        job_info = asyncio.run(api_upload_and_run_qc(files=[uf_png, uf_vid], manifest_yaml=manifest_yaml, enable_ocr=False))
        jid = job_info["job_id"]
        for _ in range(80):
            st = api_get_qc_job(jid)
            if st["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        final_job = api_get_qc_job(jid)
        self.assertEqual(final_job["status"], "completed", final_job.get("error"))

        # 3. Live Safe-Zone preview API
        prev = api_preview_safezone(
            SafeZonePreviewRequest(
                file_path=str(self.fixtures["normal_mp4"]),
                slot_id="video-ms-916",
                manifest_yaml=manifest_yaml,
            )
        )
        self.assertTrue(prev["preview_uri"].startswith("data:image/jpeg;base64,"))

        # 4. Direct browser download of Zero-Upload Client Review Bundle
        dl_resp = api_download_review_bundle(
            ExportRequest(delivery_dir=job_info["delivery_dir"], manifest_yaml=manifest_yaml)
        )
        self.assertEqual(dl_resp.status_code, 200)
        self.assertIn("attachment; filename=", dl_resp.headers.get("content-disposition", ""))

        # 5. Dashboard DOM audit for all 4 UX upgrades
        html_body = serve_dashboard().body.decode("utf-8")
        for token in ("brief-drop", "media-drop", "webkitdirectory", "matrix-visual-panel", "cmd-backdrop", "/api/preview/safezone", "recordDecision"):
            self.assertIn(token, html_body)

if __name__ == "__main__":
    unittest.main()
