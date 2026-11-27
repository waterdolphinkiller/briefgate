"""v2.0 Engine Tests: Single-Pass FFmpeg, WAL Cache, Declarative Rules, 5-Pillar Interfaces & Async Jobs."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from briefgate.asset_intelligence import inspect_asset
from briefgate.cache import FingerprintCache
from briefgate.cross_asset import RegexEntityExtractor
from briefgate.db import EvidenceDB
from briefgate.interfaces import EventBus, NoOpAIProvider, StorageBackend
from briefgate.manifest import Manifest
from briefgate.models import DeliverableSlot, ValidationStatus
from briefgate.qc_engine import QCEngine
from briefgate.rule_evaluator import evaluate_expression, evaluate_rule
from tests.generate_fixtures import generate_all_fixtures


class TestBriefGateV2Engine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="briefgate_v2_test_"))
        cls.fixtures = generate_all_fixtures(cls.tmp_dir / "fixtures")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def test_v2_01_single_pass_ffmpeg_and_two_tier_cache(self) -> None:
        cache = FingerprintCache(self.tmp_dir / "cache.sqlite")
        try:
            vid = self.fixtures["normal_mp4"]
            m1 = inspect_asset(vid, cache=cache)
            self.assertEqual(cache.stats["misses"], 1)

            # L1 stat-key hit (same path, mtime, size)
            m2 = inspect_asset(vid, cache=cache)
            self.assertEqual(cache.stats["l1_hits"], 1)
            self.assertEqual(m1.sha256, m2.sha256)

            # L2 content-key hit (copied to new path -> identical SHA-256)
            copied = self.tmp_dir / "copied_vid.mp4"
            shutil.copy2(vid, copied)
            m3 = inspect_asset(copied, cache=cache)
            self.assertEqual(cache.stats["l2_hits"], 1)
            self.assertEqual(m3.sha256, m1.sha256)

            # Single-pass QC shared between VideoValidator & AudioValidator
            slot = DeliverableSlot(
                id="strict-v2",
                type="video",
                requirements={
                    "audio": {"required": True, "min_lufs": -24.0, "max_lufs": -10.0, "max_silence_seconds": 1.5},
                    "video_qc": {"no_black_frames": True, "no_freeze_frames": True},
                },
            )
            manifest = Manifest({"manifest_version": "1.0", "project": {"id": "V2", "client": "C", "name": "N"}, "delivery": {"slots": [slot.to_dict()]}})
            engine = QCEngine()
            rep = engine.run_on_assets([m1], manifest, cache=cache)
            self.assertEqual(m1.extra["single_pass_qc"]["ffmpeg_passes"], 1)
            self.assertTrue(any(r.rule_id == "L2.video.no_black_frames" for r in rep.results))
            self.assertTrue(any(r.rule_id == "L2.audio.loudness_lufs" for r in rep.results))
        finally:
            cache.close()

    def test_v2_02_unified_declarative_rules_and_custom_expr(self) -> None:
        png = inspect_asset(self.fixtures["trans_png"])
        self.assertTrue(evaluate_rule(png, "aspect_ratio.value", "1:1").passed)
        self.assertTrue(evaluate_expression(png, "width", ">=", 1080).passed)
        self.assertFalse(evaluate_expression(png, "width", ">=", 2000).passed)

        slot = DeliverableSlot(
            id="img-custom",
            type="image",
            requirements={
                "custom_rules": [
                    {"id": "min_width_hd", "field": "width", "op": ">=", "value": 1080, "severity": "FAIL"},
                    {"id": "min_width_4k", "field": "width", "op": ">=", "value": 3840, "severity": "WARNING"},
                ]
            },
        )
        m = Manifest({"manifest_version": "1.0", "project": {"id": "CR", "client": "C", "name": "N"}, "delivery": {"slots": [slot.to_dict()]}})
        rep = QCEngine().run_on_assets([png], m)
        rmap = {r.rule_id: r.status for r in rep.results}
        self.assertEqual(rmap["L2.custom.min_width_hd"], ValidationStatus.PASS)
        self.assertEqual(rmap["L2.custom.min_width_4k"], ValidationStatus.WARNING)

    def test_v2_03_extensibility_interfaces_and_multilingual_entities(self) -> None:
        # StorageBackend contract
        db = EvidenceDB(":memory:")
        self.assertIsInstance(db, StorageBackend)
        db.close()

        # AIProvider default
        ai = NoOpAIProvider()
        self.assertEqual(ai.extract_brief_requirements("test"), [])

        # Multilingual EntityExtractor (EN + MS + ZH)
        ext = RegexEntityExtractor()
        ents = ext.extract("双十一大促 满300减50 到手价 ¥99 或 RM99 优惠码 SAVE20")
        self.assertIn("满300减50", ents["prices"])
        self.assertIn("¥99", ents["prices"])
        self.assertIn("RM99", ents["prices"])
        self.assertIn("SAVE20", ents["promo_codes"])

        # EventBus pub/sub
        bus = EventBus()
        seen = []
        bus.subscribe("qc.completed", lambda ev: seen.append(ev.event_type))
        m = Manifest({"manifest_version": "1.0", "project": {"id": "EV", "client": "C", "name": "N"}, "delivery": {"slots": []}})
        QCEngine(event_bus=bus).run_on_assets([], m)
        self.assertEqual(seen, ["qc.completed"])

    def test_v2_04_async_qc_job_lifecycle(self) -> None:
        os.environ["BRIEFGATE_DB_PATH"] = str(self.tmp_dir / "v2_api.sqlite")
        os.environ["BRIEFGATE_CACHE_PATH"] = str(self.tmp_dir / "v2_api_cache.sqlite")
        from briefgate.server import QCRunRequest, api_create_qc_job, api_get_qc_job

        delivery = self.tmp_dir / "async_delivery"
        delivery.mkdir(exist_ok=True)
        shutil.copy2(self.fixtures["trans_png"], delivery / "meta_image-en-square_v1.png")

        manifest_yaml = """manifest_version: "1.0"
project:
  id: "ASYNC-01"
  client: "Demo"
  name: "Async Test"
delivery:
  slots:
    - id: "image-en-square"
      type: "image"
      requirements:
        aspect_ratio:
          value: "1:1"
"""
        job_info = api_create_qc_job(QCRunRequest(delivery_dir=str(delivery), manifest_yaml=manifest_yaml))
        jid = job_info["job_id"]
        for _ in range(50):
            st = api_get_qc_job(jid)
            if st["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        final = api_get_qc_job(jid)
        self.assertEqual(final["status"], "completed", final.get("error"))
        self.assertIsNotNone(final["result"])


    def test_v2_05_dynamic_timeout_sqlite_job_persistence_and_sse_ui(self) -> None:
        from briefgate.media_probe import compute_ffmpeg_timeout
        from briefgate.server import QC_JOBS, QCRunRequest, api_create_qc_job, api_get_qc_job, serve_dashboard

        # Dynamic timeout scaling for short ads vs 30-min 4K masters
        self.assertEqual(compute_ffmpeg_timeout(15.0), 90)
        self.assertEqual(compute_ffmpeg_timeout(1800.0), 3600)

        # Persisted SQLite job survives in-memory QC_JOBS.clear()
        os.environ["BRIEFGATE_DB_PATH"] = str(self.tmp_dir / "v21_persist.sqlite")
        os.environ["BRIEFGATE_CACHE_PATH"] = str(self.tmp_dir / "v21_cache.sqlite")
        delivery = self.tmp_dir / "persist_delivery"
        delivery.mkdir(exist_ok=True)
        shutil.copy2(self.fixtures["trans_png"], delivery / "meta_image-en-square_v1.png")
        manifest_yaml = """manifest_version: "1.0"
project:
  id: "PERSIST-01"
  client: "Demo"
  name: "Persist Test"
delivery:
  slots:
    - id: "image-en-square"
      type: "image"
      requirements:
        aspect_ratio:
          value: "1:1"
"""
        jid = api_create_qc_job(QCRunRequest(delivery_dir=str(delivery), manifest_yaml=manifest_yaml))["job_id"]
        for _ in range(50):
            if api_get_qc_job(jid)["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)

        # Simulate server restart by wiping in-memory dict
        QC_JOBS.clear()
        reloaded = api_get_qc_job(jid)
        self.assertEqual(reloaded["status"], "completed")
        self.assertIsNotNone(reloaded["result"])

        # Verify Dashboard HTML wired to EventSource + /api/qc/jobs
        html_body = serve_dashboard().body.decode("utf-8")
        self.assertIn("EventSource", html_body)
        self.assertIn("/api/qc/jobs", html_body)

if __name__ == "__main__":
    unittest.main()
