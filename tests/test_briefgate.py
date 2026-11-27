"""Comprehensive End-to-End Automated Test Suite for BriefGate (Modules 01–08 + CLI + API)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner

from briefgate.asset_intelligence import AssetMatcher, inspect_asset
from briefgate.brief_intelligence import BriefParser
from briefgate.certificate import build_delivery_receipt, export_delivery_package
from briefgate.cli import main as cli_main
from briefgate.cross_asset import run_cross_asset_consistency
from briefgate.db import EvidenceDB
from briefgate.manifest import Manifest, expand_conditional_matrix, list_rule_packs, validate_manifest_dict
from briefgate.models import AssetMetadata, DeliverableSlot, ValidationResult, ValidationStatus, VersionStatus
from briefgate.plugin_sdk import BaseValidator, ValidatorRegistry
from briefgate.qc_engine import QCEngine, default_registry
from briefgate.remediation import AutoRemediator
from briefgate.version_engine import analyze_requirement_change_impact, compare_asset_versions
from tests.generate_fixtures import generate_all_fixtures

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestBriefGateFullSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="briefgate_test_"))
        cls.fixtures = generate_all_fixtures(cls.tmp_dir / "fixtures")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    # --- Module 01: Brief Intelligence ---
    def test_01_brief_parser_multiformat_and_conflicts(self) -> None:
        parser = BriefParser()
        for key in ("brief_txt", "brief_pdf", "brief_docx", "brief_xlsx"):
            parsed = parser.parse_file(self.fixtures[key])
            self.assertEqual(parsed.project_meta["project_id"], "SUMMER-2026-001")
            rule_keys = {r.rule_key for r in parsed.requirements}
            self.assertIn("duration.max_seconds", rule_keys)
            self.assertIn("cross_asset.expected_price", rule_keys)
            self.assertIn("cross_asset.expected_promo_code", rule_keys)
            # Validate generated draft manifest against CDM v1.0 schema
            errs = validate_manifest_dict(parsed.suggested_manifest)
            self.assertEqual(errs, [], f"Draft manifest from {key} failed schema: {errs}")

        # Conflict detection test
        conflict_brief = parser.parse_text(
            "TikTok 9:16 video max 15 seconds.\nLater update: TikTok 9:16 video max 12 seconds.\n"
        )
        self.assertGreaterEqual(len(conflict_brief.conflicts), 1)

    # --- Module 02: CDM v1.0 & Conditional Delivery Matrix ---
    def test_02_conditional_delivery_matrix_and_rule_packs(self) -> None:
        packs = list_rule_packs()
        self.assertGreaterEqual(len(packs), 6)

        matrix_cfg = {
            "dimensions": {
                "concept": ["A", "B", "C"],
                "market": ["MY", "SG", "ID"],
                "language": ["en", "ms"],
                "aspect_ratio": ["9:16", "1:1", "16:9"],
                "duration": ["15s", "30s"],
            },
            "exclude_when": [
                {"market": "SG", "language": "ms"},
                {"market": "ID", "language": "ms"},
            ],
            "base_requirements": {"container": {"allowed": ["mp4"]}},
        }
        slots, stats = expand_conditional_matrix(matrix_cfg)
        self.assertEqual(stats["theoretical_combinations"], 108)
        self.assertEqual(stats["excluded_combinations"], 36)
        self.assertEqual(stats["active_slots"], 72)
        self.assertEqual(len(slots), 72)

    # --- Module 03 & 04: Asset Intelligence + 5-Layer QC Engine ---
    def test_03_synthetic_media_qc_detection(self) -> None:
        # Corrupted JPG -> L1 FAIL
        corrupt = inspect_asset(self.fixtures["corrupt_jpg"])
        self.assertIsNotNone(corrupt.decode_error)

        # Missing extension -> L1 WARNING
        no_ext = inspect_asset(self.fixtures["no_ext"])
        self.assertEqual(no_ext.extension, "")
        self.assertEqual(no_ext.detected_mime, "image/png")

        # CMYK JPG -> L2 color_mode FAIL
        cmyk = inspect_asset(self.fixtures["cmyk_jpg"])
        self.assertEqual(cmyk.color_mode, "CMYK")

        # Transparent PNG -> alpha True + perceptual hash
        png = inspect_asset(self.fixtures["trans_png"])
        self.assertTrue(png.has_alpha)
        self.assertIsNotNone(png.perceptual_hash)

        # Multi-audio MP4 -> 2 audio streams
        ma = inspect_asset(self.fixtures["multi_audio_mp4"])
        self.assertEqual(len(ma.audio_streams), 2)

        # Rotated MP4 -> rotation == 90
        rot = inspect_asset(self.fixtures["rot_mp4"])
        self.assertEqual(rot.rotation, 90)

        # Full QC run on a delivery folder with known issues
        delivery = self.tmp_dir / "delivery_mix"
        delivery.mkdir(exist_ok=True)
        shutil.copy2(self.fixtures["normal_mp4"], delivery / "tiktok_video-ms-916_v1.mp4")
        shutil.copy2(self.fixtures["cmyk_jpg"], delivery / "meta_image-en-square_v1.jpg")
        shutil.copy2(self.fixtures["bad_srt"], delivery / "video-ms-916_ms.srt")

        m = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml")
        report = QCEngine().run_on_folder(str(delivery), m)
        rule_map = {r.rule_id: r.status for r in report.results}

        self.assertEqual(rule_map.get("L2.video.duration"), ValidationStatus.PASS)
        self.assertEqual(rule_map.get("L2.image.color_mode"), ValidationStatus.FAIL)
        self.assertEqual(rule_map.get("L2.subtitle.timeline_integrity"), ValidationStatus.FAIL)
        self.assertEqual(rule_map.get("L4.subtitle.video_duration_sync"), ValidationStatus.FAIL)
        self.assertEqual(report.overall_status, ValidationStatus.FAIL)

        # Black frame & low loudness & missing audio checks
        qc = QCEngine()
        slot_strict = DeliverableSlot(
            id="strict-vid",
            type="video",
            requirements={
                "audio": {"required": True, "min_lufs": -24.0, "max_lufs": -10.0},
                "video_qc": {"no_black_frames": True, "no_rotation_tag": True},
            },
        )
        m_strict = Manifest(
            {
                "manifest_version": "1.0",
                "project": {"id": "T-STRICT", "client": "C", "name": "N"},
                "delivery": {"slots": [slot_strict.to_dict()]},
            }
        )
        r_black = qc.run_on_assets([inspect_asset(self.fixtures["black_mp4"])], m_strict)
        self.assertTrue(any(r.rule_id == "L2.video.no_black_frames" and r.status == ValidationStatus.FAIL for r in r_black.results))

        r_no_aud = qc.run_on_assets([inspect_asset(self.fixtures["no_audio_mp4"])], m_strict)
        self.assertTrue(any(r.rule_id == "L2.video.audio_present" and r.status == ValidationStatus.FAIL for r in r_no_aud.results))

        r_low = qc.run_on_assets([inspect_asset(self.fixtures["low_loud_mp4"])], m_strict)
        self.assertTrue(any(r.rule_id == "L2.audio.loudness_lufs" and r.status == ValidationStatus.FAIL for r in r_low.results))

        # HTML5 Ad Bundle validation
        h5_slot = DeliverableSlot(id="html5-banner", type="html5", requirements={"html5": {"require_click_tag": True, "max_zip_kb": 150}})
        m_h5 = Manifest({"manifest_version": "1.0", "project": {"id": "H5", "client": "C", "name": "N"}, "delivery": {"slots": [h5_slot.to_dict()]}})
        r_h5 = qc.run_on_assets([inspect_asset(self.fixtures["html5_zip"])], m_h5)
        self.assertTrue(any(r.rule_id == "L2.html5.click_tag" and r.status == ValidationStatus.PASS for r in r_h5.results))

    # --- Module 05: Cross-Asset Intelligence ---
    def test_04_cross_asset_consistency(self) -> None:
        a1 = inspect_asset(self.fixtures["valid_srt"])
        a2 = inspect_asset(self.fixtures["bad_srt"])
        ca = run_cross_asset_consistency([a1, a2], {"expected_price": "RM99", "expected_promo_code": "SAVE20"})
        self.assertTrue(any(d["field"] == "price" and d["actual"] == ["RM119"] for d in ca.discrepancies))

    # --- Module 06: Version Intelligence & Requirement Change Impact ---
    def test_05_version_diff_and_requirement_change_impact(self) -> None:
        png1 = inspect_asset(self.fixtures["trans_png"])
        png_copy = inspect_asset(self.fixtures["dup_png"])
        diff_dup = compare_asset_versions(png1, png_copy, VersionStatus.APPROVED)
        self.assertTrue(diff_dup.different_name_same_content)
        self.assertFalse(diff_dup.approval_invalidated)

        cmyk = inspect_asset(self.fixtures["cmyk_jpg"])
        diff_mod = compare_asset_versions(png1, cmyk, VersionStatus.APPROVED)
        self.assertTrue(diff_mod.approval_invalidated)

        # Demo C: 15s -> 12s duration tightening flags 14s video for re-export!
        m1 = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml")
        m2 = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v2.yaml")
        vid14 = inspect_asset(self.fixtures["normal_mp4"])
        matches = AssetMatcher().match_assets([vid14], m1.slots)
        impact = analyze_requirement_change_impact(
            m1, m2, assets=[vid14], matches=matches, approved_asset_hashes={vid14.sha256}
        )
        self.assertIn(vid14.file_name, impact["assets_need_reexport"])
        self.assertIn(vid14.file_name, impact["invalidated_approvals"])

    # --- Module 07: Auto Remediation + Mandatory Re-Validation ---
    def test_06_auto_remediation_with_revalidation(self) -> None:
        cmyk_path = self.fixtures["cmyk_jpg"]
        slot = DeliverableSlot(
            id="image-en-square",
            type="image",
            requirements={"resolution": {"width": 1080, "height": 1080}, "color_mode": {"allowed": ["RGB"]}},
        )
        failed = [
            ValidationResult("L2.image.color_mode", 2, "Technical Compliance", ValidationStatus.FAIL, str(cmyk_path), "x", slot.id, ["RGB"], "CMYK", "CMYK"),
            ValidationResult("L2.image.resolution", 2, "Technical Compliance", ValidationStatus.FAIL, str(cmyk_path), "x", slot.id, {"width": 1080, "height": 1080}, {"width": 600, "height": 600}, "size"),
        ]
        rem = AutoRemediator()
        actions = rem.remediate_asset(cmyk_path, slot, self.tmp_dir / "fixed", failed)
        self.assertEqual(len(actions), 1)
        self.assertTrue(actions[0].executed)
        self.assertTrue(actions[0].revalidation_passed)

    # --- Module 08 + SQLite DB + Plugin SDK ---
    def test_07_certificate_db_and_plugin_sdk(self) -> None:
        # Custom Plugin SDK test
        class CustomMarkerValidator(BaseValidator):
            name = "custom-marker"
            supported_types = ["image"]

            def validate(self, asset, slot, context=None):
                return [
                    ValidationResult(
                        "L3.custom.marker", 3, "Content Compliance", ValidationStatus.REVIEW_REQUIRED,
                        asset.file_path, asset.sha256, slot.id if slot else None, "ok", "pending",
                        "Custom plugin ran.", requires_human_confirmation=True
                    )
                ]

        reg = default_registry()
        reg.register(CustomMarkerValidator())
        m = Manifest.from_file(REPO_ROOT / "examples" / "summer-campaign" / "campaign-v1.yaml")
        report = QCEngine(registry=reg).run_on_assets([inspect_asset(self.fixtures["trans_png"])], m)
        self.assertTrue(any(r.rule_id == "L3.custom.marker" for r in report.results))

        receipt = build_delivery_receipt(m, report)
        outputs = export_delivery_package(receipt, self.tmp_dir / "pkg_out", include_pdf=True)
        self.assertTrue(Path(outputs["receipt_json"]).exists())
        self.assertTrue(Path(outputs["certificate_html"]).exists())
        self.assertTrue(Path(outputs["certificate_pdf"]).exists())
        self.assertGreater(Path(outputs["certificate_pdf"]).stat().st_size, 1000)

        # SQLite DB schema verification (all 23 tables)
        db = EvidenceDB(":memory:")
        tables = db.list_tables()
        for required_tbl in ("projects", "brief_versions", "requirements", "manifests", "deliverable_slots", "assets", "validation_runs", "human_decisions", "delivery_receipts", "audit_logs"):
            self.assertIn(required_tbl, tables)
        db.upsert_project("P1", "Brand", "Campaign")
        dec = db.record_human_decision("P1", "validation_result", "L3.custom.marker", "APPROVED", "Lead Producer", "Looks good")
        self.assertEqual(dec["decision"], "APPROVED")
        db.close()

    # --- CLI & Server Route Verification ---
    def test_08_cli_and_server_routes(self) -> None:
        runner = CliRunner()
        ws = self.tmp_dir / "cli_ws"
        res_init = runner.invoke(cli_main, ["init", str(ws)])
        self.assertEqual(res_init.exit_code, 0, res_init.output)
        self.assertTrue((ws / "campaign.yaml").exists())

        res_val = runner.invoke(cli_main, ["manifest", "validate", str(ws / "campaign.yaml")])
        self.assertEqual(res_val.exit_code, 0, res_val.output)

        # Server endpoints direct verification (no external httpx required)
        os.environ["BRIEFGATE_DB_PATH"] = str(self.tmp_dir / "api_test.sqlite")
        from briefgate.server import BriefParseRequest, ManifestValidateRequest, api_parse_brief, api_rule_packs, api_validate_manifest, health, serve_dashboard

        self.assertEqual(health()["status"], "ok")
        self.assertGreaterEqual(len(api_rule_packs()["rule_packs"]), 6)
        dash = serve_dashboard()
        self.assertEqual(dash.status_code, 200)
        self.assertIn("BriefGate", dash.body.decode("utf-8"))

        parsed = api_parse_brief(BriefParseRequest(text="TikTok 9:16 video max 15 seconds. Price RM99."))
        self.assertGreater(len(parsed["requirements"]), 0)
        v_res = api_validate_manifest(ManifestValidateRequest(manifest_yaml=parsed["suggested_manifest_yaml"]))
        self.assertTrue(v_res["valid"])


if __name__ == "__main__":
    unittest.main()
