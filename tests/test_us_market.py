"""US-Market DTC, Broadcast/CTV & FTC Compliance Regression Suite (v3.4.0)."""

from __future__ import annotations

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from briefgate.asset_intelligence import classify_asset, inspect_asset
from briefgate.brief_intelligence import BriefParser
from briefgate.certificate import build_delivery_receipt, export_certificate_pdf
from briefgate.cross_asset import RegexEntityExtractor, run_cross_asset_consistency
from briefgate.manifest import Manifest, load_rule_pack
from briefgate.models import AssetCategory, AssetMetadata, ValidationStatus
from briefgate.qc_engine import QCEngine
from briefgate.rule_evaluator import evaluate_rule
from briefgate.validators.subtitle_validator import parse_subtitle_cues


class TestUSMarketReadiness(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bg_us_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_us_01_ftc_banned_claims_us_prices_dates_and_promos(self) -> None:
        ext = RegexEntityExtractor()
        ents = ext.extract(
            "Black Friday: $1,299.00 or $29.99! Use code BFCM-40, SAVE40NOW, BLACKFRIDAY2026. "
            "Valid 11/27/2026 through Nov 30, 2026."
        )
        self.assertIn("$1299", ents["prices"])
        self.assertIn("$29.99", ents["prices"])
        self.assertIn("BFCM-40", ents["promo_codes"])
        self.assertIn("SAVE40NOW", ents["promo_codes"])
        self.assertIn("BLACKFRIDAY2026", ents["promo_codes"])
        self.assertIn("11/27/2026", ents["dates"])
        self.assertIn("Nov 30, 2026", ents["dates"])

        # FTC banned claims with non-word boundaries (#1, 100%, $0, Guaranteed!)
        a = AssetMetadata(
            "spot.vtt", "spot.vtt", "vtt", "text/vtt", "subtitle", 50, "h1", "", "",
            ocr_text="Rated #1 wellness device! Save 100% today! Pay $0 down! Guaranteed!",
        )
        ca = run_cross_asset_consistency([a], {"banned_words": ["#1", "100%", "$0", "Guaranteed!"]})
        caught = {r.rule_id for r in ca.validation_results}
        for bw in ("#1", "100%", "$0", "GUARANTEED!"):
            self.assertIn(f"L4.cross_asset.banned_word.{bw}", caught)

    def test_us_02_strict_ntsc_fps_and_atsc_a85_rule_pack(self) -> None:
        pack = load_rule_pack("broadcast/atsc-a85-us")
        self.assertIsNotNone(pack)
        self.assertEqual(pack["requirements"]["audio"]["max_true_peak_db"], -2.0)

        vid_30 = AssetMetadata("v.mp4", "v.mp4", "mp4", "video/mp4", "video", 100, "h", "", "", fps=30.0)
        vid_2997 = AssetMetadata("v2.mp4", "v2.mp4", "mp4", "video/mp4", "video", 100, "h2", "", "", fps=29.97)
        # Strict 29.97 rejects integer 30.000
        self.assertFalse(evaluate_rule(vid_30, "fps.max", 29.97).passed)
        self.assertTrue(evaluate_rule(vid_2997, "fps.max", 29.97).passed)
        self.assertTrue(evaluate_rule(vid_2997, "fps.min", 29.97).passed)

    def test_us_03_brief_lkfs_191_ratio_and_html5_cross_asset(self) -> None:
        parsed = BriefParser().parse_text(
            "US CTV Broadcast Spot: loudness target -24 LKFS. Meta Link Ad 1.91:1 (1200x628). "
            "Use code BFCM-40. HTML5 banner max 150 KB. Video MP4 max 50 MB."
        )
        keys = {r.rule_key for r in parsed.requirements}
        self.assertIn("audio.target_lufs", keys)
        self.assertTrue(any(r.expected_value == "1.91:1" for r in parsed.requirements))
        self.assertTrue(any(r.expected_value == "BFCM-40" for r in parsed.requirements))
        # Video max_mb must NOT be clobbered by HTML5 150 KB
        vid_slot = parsed.suggested_manifest["delivery"]["slots"][0]
        self.assertEqual(vid_slot["requirements"]["file_size"]["max_mb"], 50.0)

        # HTML5 ZIP extracts ad.size dimensions & visible copy for Cross-Asset QC
        h5_zip = self.tmp / "display_300x250_bfcm.zip"
        with zipfile.ZipFile(h5_zip, "w") as zf:
            zf.writestr(
                "index.html",
                '<html><head><meta name="ad.size" content="width=300,height=250">'
                '<script>var clickTag="https://shop.acmedtc.com/bfcm";</script></head>'
                '<body><h1>BFCM Sale $49.99 Code BFCM25</h1></body></html>',
            )
        meta = inspect_asset(h5_zip)
        self.assertEqual((meta.width, meta.height), (300, 250))
        self.assertIn("$49.99", meta.ocr_text)
        ca = run_cross_asset_consistency([meta], {"expected_price": "$29.99", "expected_promo_code": "BFCM40"})
        self.assertEqual(len(ca.discrepancies), 2)

    def test_us_04_bfcm_hero_classification_vtt_note_and_companion_sync(self) -> None:
        # *_bfcm_* must NOT be misclassified as Alternative Creative
        img_meta = AssetMetadata("meta_feed_4x5_bfcm_v1.png", "meta_feed_4x5_bfcm_v1.png", "png", "image/png", "image", 100, "h", "", "")
        self.assertEqual(classify_asset(img_meta), AssetCategory.MAIN_CREATIVE)

        # WebVTT NOTE block containing --> must be skipped
        cues = parse_subtitle_cues("WEBVTT\n\nNOTE timing note 00:00 --> 00:01\n\n00:00:01.000 --> 00:00:03.000\n<i>Hello US</i>\n")
        self.assertEqual(len(cues), 1)
        self.assertNotIn("invalid_timestamp", cues[0])

        # Multi-spot companion subtitle sync (19s cue on 15s cutdown must FAIL even when 30s hero exists!)
        vtt_15 = self.tmp / "us_yt_cutdown_15s.vtt"
        vtt_15.write_text("WEBVTT\n\n00:00:01.000 --> 00:00:19.000\nToo long for 15s cutdown\n", encoding="utf-8")
        v30 = AssetMetadata(str(self.tmp / "us_ctv_hero_30s.mp4"), "us_ctv_hero_30s.mp4", "mp4", "video/mp4", "video", 100, "h30", "", "", duration_seconds=30.0)
        v15 = AssetMetadata(str(self.tmp / "us_yt_cutdown_15s.mp4"), "us_yt_cutdown_15s.mp4", "mp4", "video/mp4", "video", 100, "h15", "", "", duration_seconds=15.0)
        sub_meta = inspect_asset(vtt_15)
        m = Manifest({"manifest_version": "1.0", "project": {"id": "US", "client": "C", "name": "N"}, "delivery": {"slots": [{"id": "sub", "type": "subtitle"}]}})
        rep = QCEngine().run_on_assets([v30, v15, sub_meta], m)
        self.assertTrue(any(r.rule_id == "L4.subtitle.video_duration_sync" and r.status == ValidationStatus.FAIL for r in rep.results))


if __name__ == "__main__":
    unittest.main()
