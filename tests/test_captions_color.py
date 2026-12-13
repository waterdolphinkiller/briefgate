"""Caption style checks (reading speed, lines, durations, format) and colour space / HDR checks."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from briefgate.asset_intelligence import inspect_asset
from briefgate.color_qc import bit_depth_from_stream, check_color, describe_color
from briefgate.manifest import load_rule_pack, validate_manifest_dict
from briefgate.models import DeliverableSlot
from briefgate.validators import SubtitleValidator, VideoValidator
from briefgate.validators.subtitle_validator import parse_subtitle_cues


def by_rule(results):
    return {r.rule_id: r for r in results}


def fake_video(**color):
    base = dict(width=1920, height=1080, color_primaries="bt709", color_transfer="bt709", color_matrix="bt709",
                color_range="limited", bit_depth=8, dynamic_range="sdr", hdr_metadata={})
    base.update(color)
    return SimpleNamespace(**base)


HDR10_STREAM = {
    "pix_fmt": "yuv420p10le", "color_range": "tv", "color_primaries": "bt2020", "color_transfer": "smpte2084",
    "color_space": "bt2020nc",
    "side_data_list": [
        {"side_data_type": "Mastering display metadata", "max_luminance": "1000/1", "min_luminance": "1/10000"},
        {"side_data_type": "Content light level metadata", "max_content": 1000, "max_average": 400},
    ],
}


class TestDescribeColor(unittest.TestCase):
    def test_bit_depth_from_pixel_format(self) -> None:
        self.assertEqual(bit_depth_from_stream({"pix_fmt": "yuv420p"}), 8)
        self.assertEqual(bit_depth_from_stream({"pix_fmt": "yuv420p10le"}), 10)
        self.assertEqual(bit_depth_from_stream({"pix_fmt": "p010le"}), 10)
        self.assertEqual(bit_depth_from_stream({"pix_fmt": "yuv444p12le"}), 12)
        self.assertEqual(bit_depth_from_stream({"pix_fmt": "rgb48le"}), 16)
        self.assertEqual(bit_depth_from_stream({"pix_fmt": "yuv420p", "bits_per_raw_sample": "10"}), 10)
        self.assertIsNone(bit_depth_from_stream({}))

    def test_sdr_hdr10_hlg_and_dolby_vision(self) -> None:
        sdr = describe_color({"pix_fmt": "yuv420p", "color_range": "tv", "color_primaries": "bt709", "color_transfer": "bt709", "color_space": "bt709"})
        self.assertEqual((sdr["dynamic_range"], sdr["color_range"], sdr["bit_depth"], sdr["hdr_metadata"]), ("sdr", "limited", 8, {}))

        hdr = describe_color(HDR10_STREAM)
        self.assertEqual(hdr["dynamic_range"], "hdr10")
        self.assertEqual(hdr["hdr_metadata"]["max_cll"], 1000)
        self.assertTrue(hdr["hdr_metadata"]["mastering_display"])

        plus = describe_color(dict(HDR10_STREAM, side_data_list=[]), [{"side_data_type": "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)"}])
        self.assertEqual(plus["dynamic_range"], "hdr10plus")

        hlg = describe_color({"pix_fmt": "yuv420p10le", "color_transfer": "arib-std-b67", "color_primaries": "bt2020"})
        self.assertEqual(hlg["dynamic_range"], "hlg")

        dv = describe_color(dict(HDR10_STREAM, codec_tag_string="dvh1"))
        self.assertEqual(dv["dynamic_range"], "dolby_vision")

    def test_untagged_and_full_range(self) -> None:
        c = describe_color({"pix_fmt": "yuvj420p", "color_primaries": "unknown", "color_transfer": "unspecified"})
        self.assertEqual((c["color_primaries"], c["color_transfer"], c["color_matrix"], c["color_range"]), (None, None, None, "full"))
        self.assertEqual(c["dynamic_range"], "sdr")


class TestCheckColor(unittest.TestCase):
    def test_hdr_delivered_to_an_sdr_spec_fails_with_a_tonemap_hint(self) -> None:
        asset = fake_video(color_primaries="bt2020", color_transfer="smpte2084", color_matrix="bt2020nc", bit_depth=10,
                           dynamic_range="hdr10", hdr_metadata={"mastering_display": True, "max_cll": 1000})
        f = {x["rule_id"]: x for x in check_color(asset, {"dynamic_range": ["sdr"]})}
        self.assertEqual(f["L2.video.color.dynamic_range"]["status"], "FAIL")
        self.assertIn("tonemap", f["L2.video.color.dynamic_range"]["hint"])
        soft = {x["rule_id"]: x for x in check_color(asset, {"dynamic_range": ["sdr"], "severity": "warning"})}
        self.assertEqual(soft["L2.video.color.dynamic_range"]["status"], "WARNING")
        ok = {x["rule_id"]: x for x in check_color(asset, {"dynamic_range": ["hdr"]})}
        self.assertEqual(ok["L2.video.color.dynamic_range"]["status"], "PASS")
        self.assertEqual(ok["L2.video.color.hdr_metadata"]["status"], "PASS")

    def test_hdr10_without_static_metadata_is_a_warning(self) -> None:
        asset = fake_video(color_primaries="bt2020", color_transfer="smpte2084", color_matrix="bt2020nc", bit_depth=10,
                           dynamic_range="hdr10", hdr_metadata={"mastering_display": False})
        f = {x["rule_id"]: x for x in check_color(asset, {"dynamic_range": ["sdr", "hdr10"]})}
        self.assertEqual(f["L2.video.color.hdr_metadata"]["status"], "WARNING")

    def test_colorimetry_range_bit_depth_and_tags(self) -> None:
        spec = {"primaries": ["bt709"], "transfer": "bt709", "matrix": ["bt709"], "range": "limited", "bit_depth": {"min": 8, "max": 8}, "require_tags": True}
        self.assertTrue(all(x["status"] == "PASS" for x in check_color(fake_video(), spec)))

        bad = {x["rule_id"]: x for x in check_color(fake_video(color_range="full", bit_depth=10, color_matrix=None), spec)}
        self.assertEqual(bad["L2.video.color.range"]["status"], "FAIL")
        self.assertEqual(bad["L2.video.color.bit_depth"]["status"], "FAIL")
        self.assertEqual(bad["L2.video.color.tags"]["actual"], {"missing": ["matrix"]})
        self.assertEqual(bad["L2.video.color.matrix"]["status"], "REVIEW_REQUIRED", "untagged value cannot be confirmed")

    def test_always_on_sanity_checks(self) -> None:
        self.assertEqual(check_color(fake_video()), [], "a clean SDR file with no spec reports nothing")
        eight_bit_pq = check_color(fake_video(color_primaries="bt2020", color_transfer="smpte2084", dynamic_range="hdr10", bit_depth=8))
        self.assertEqual(eight_bit_pq[-1]["rule_id"], "L2.video.color.consistency")
        self.assertEqual(eight_bit_pq[-1]["status"], "FAIL")
        hd_601 = check_color(fake_video(color_matrix="smpte170m"))
        self.assertEqual(hd_601[-1]["status"], "WARNING")
        self.assertIn("BT.601", hd_601[-1]["message"])
        self.assertEqual(check_color(fake_video(width=720, height=480, color_matrix="smpte170m")), [], "SD with BT.601 is correct")
        self.assertEqual(check_color(SimpleNamespace(dynamic_range=None)), [], "no colour facts, no findings")

    def test_bad_config_is_reported(self) -> None:
        with self.assertRaises(ValueError):
            check_color(fake_video(), {"dynamic_range": ["hdr11"]})
        with self.assertRaises(ValueError):
            check_color(fake_video(), {"range": "studio-ish"})


class TestSchemaAndPacks(unittest.TestCase):
    def manifest(self, requirements):
        return {
            "manifest_version": "1.0",
            "project": {"id": "P-1", "client": "C", "name": "N"},
            "delivery": {"slots": [{"id": "s1", "type": "video", "requirements": requirements}]},
        }

    def test_schema_accepts_color_and_caption_keys(self) -> None:
        good = {"color": {"dynamic_range": ["sdr"], "primaries": "bt709", "range": "limited", "bit_depth": {"min": 8, "max": 10}},
                "subtitles": {"max_cps": 17, "max_lines": 2, "min_gap_seconds": 0.083}}
        self.assertEqual(validate_manifest_dict(self.manifest(good)), [])
        errors = validate_manifest_dict(self.manifest({"color": {"dynamic_range": ["hdr11"]}}))
        self.assertTrue(any("hdr11" in e for e in errors), errors)

    def test_broadcast_pack_requires_sdr_bt709(self) -> None:
        color = load_rule_pack("broadcast/atsc-a85-us")["requirements"]["color"]
        self.assertEqual((color["dynamic_range"], color["range"]), (["sdr"], "limited"))


SRT = """1
00:00:01,000 --> 00:00:03,000
Hello there.

2
00:00:03,000 --> 00:00:03,400
Too quick

3
00:00:04.000 --> 00:00:05,000
This cue has far too many characters to read in a second.

4
00:00:06,000 --> 00:00:15,000
One
Two
Three
"""


class TestCaptionStyle(unittest.TestCase):
    def run_validator(self, name: str, text: str, sub_req=None):
        tmp = tempfile.mkdtemp()
        path = Path(tmp) / name
        path.write_text(text, encoding="utf-8")
        asset = inspect_asset(path)
        slot = DeliverableSlot(id="cc", type="subtitle", requirements={"subtitles": sub_req or {}})
        return by_rule(SubtitleValidator().validate(asset, slot))

    def test_subtitle_seconds_out_of_range(self) -> None:
        for timing in (
            "00:00:75,000 --> 00:00:77,000",
            "00:00:60,000 --> 00:01:01,000",
            "00:00:59,000 --> 00:00:60,000",
            "00:60:00,000 --> 01:00:01,000",
            "00:59:59,000 --> 00:60:01,000",
            "x00:00:01,000 --> 00:00:02,000",
            "00:00:01,000 --> 00:00:02,0000",
            "00:00:01,000 --> 00:00:02,000 garbage",
        ):
            with self.subTest(timing=timing):
                body = f"1\n{timing}\nHello\n"
                self.assertEqual(parse_subtitle_cues(body)[0].get("invalid_timestamp"), timing)
                rule = self.run_validator("invalid.srt", body)["L2.subtitle.timeline_integrity"]
                self.assertEqual(rule.status.value, "FAIL")
                self.assertEqual(rule.actual["malformed"], 1)

        for name, body in (
            ("valid.srt", "1\n00:00:59,000 --> 00:01:01,000\nHello\n"),
            ("valid.vtt", "WEBVTT\n\n00:59.000 --> 01:01.000 line:0 position:20% align:start\nHello\n"),
        ):
            cue = parse_subtitle_cues(body)[0]
            self.assertEqual((cue["start"], cue["end"]), (59, 61))
            self.assertEqual(self.run_validator(name, body)["L2.subtitle.timeline_integrity"].status.value, "PASS")

    def test_extreme_subtitle_hours(self) -> None:
        for digits in (400, 5000):
            with self.subTest(digits=digits):
                timing = "00:00:00.000 --> " + "9" * digits + ":00:00.000"
                cue = parse_subtitle_cues(f"WEBVTT\n\n{timing}\nHello\n")[0]
                self.assertEqual(cue.get("invalid_timestamp"), timing)
        valid = parse_subtitle_cues("WEBVTT\n\n100:00:00.000 --> 100:00:02.000\nHello\n")
        self.assertEqual(valid[0]["start"], 360000)

    def test_srt_style_checks(self) -> None:
        r = self.run_validator("spot_en.srt", SRT)
        self.assertEqual(r["L2.subtitle.timeline_integrity"].status.value, "PASS", "back-to-back cues are not overlaps")
        self.assertEqual(r["L2.subtitle.format"].status.value, "WARNING")
        self.assertIn("'.' instead of ','", r["L2.subtitle.format"].message)
        self.assertEqual(r["L2.subtitle.max_lines"].evidence["cues"], [{"cue": 4, "lines": 3}])
        fast = r["L2.subtitle.reading_speed"].evidence["fast_cues"]
        self.assertEqual([f["cue"] for f in fast], [3, 2])
        self.assertEqual(fast[0]["cps"], 57.0)
        dur = r["L2.subtitle.cue_duration"]
        self.assertEqual(dur.actual, {"too_short": 1, "too_long": 1})
        self.assertNotIn("L2.subtitle.min_gap", r, "gap check is opt-in")

    def test_limits_are_configurable(self) -> None:
        r = self.run_validator("spot_en.srt", SRT, {"max_cps": 60, "max_lines": 3, "min_duration_seconds": 0.4, "max_duration_seconds": 10, "min_gap_seconds": 0.083})
        self.assertEqual(r["L2.subtitle.reading_speed"].status.value, "PASS")
        self.assertEqual(r["L2.subtitle.max_lines"].status.value, "PASS")
        self.assertEqual(r["L2.subtitle.cue_duration"].status.value, "PASS")
        self.assertEqual([g["after_cue"] for g in r["L2.subtitle.min_gap"].evidence["gaps"]], [1])

    def test_webvtt_needs_its_header(self) -> None:
        body = "00:00:01.000 --> 00:00:03.000\nHello there.\n"
        self.assertEqual(self.run_validator("a.vtt", body)["L2.subtitle.format"].status.value, "FAIL")
        good = self.run_validator("b.vtt", "WEBVTT\n\n" + body)
        self.assertEqual(good["L2.subtitle.format"].status.value, "PASS")
        self.assertEqual(good["L2.subtitle.timeline_integrity"].status.value, "PASS")

    def test_reading_speed_ignores_tags(self) -> None:
        # 20 visible characters over one second: exactly at the limit once <i> tags are removed.
        r = self.run_validator("tags.srt", "1\n00:00:01,000 --> 00:00:02,000\n<i>abcdefghij</i>\n{\\an8}klmnopqrst\n")
        self.assertEqual(r["L2.subtitle.reading_speed"].status.value, "PASS")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg not installed")
class TestColorProbe(unittest.TestCase):
    def encode(self, out: Path, args) -> bool:
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:duration=1", *args, str(out)]
        return subprocess.run(cmd, capture_output=True).returncode == 0

    def test_sdr_and_hdr10_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdr = Path(tmp) / "sdr.mp4"
            self.assertTrue(self.encode(sdr, ["-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
                                              "-c:v", "libx264", "-pix_fmt", "yuv420p", "-color_primaries", "bt709",
                                              "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]))
            meta = inspect_asset(sdr, extract_keyframes=False)
            self.assertEqual((meta.dynamic_range, meta.color_primaries, meta.color_range, meta.bit_depth), ("sdr", "bt709", "limited", 8))

            hdr = Path(tmp) / "hdr10.mp4"
            x265 = "hdr10=1:hdr10-opt=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:" \
                   "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:log-level=error"
            if not self.encode(hdr, ["-vf", "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv",
                                     "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params", x265, "-tag:v", "hvc1",
                                     "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc"]):
                self.skipTest("ffmpeg has no libx265")
            meta = inspect_asset(hdr, extract_keyframes=False)
            self.assertEqual((meta.dynamic_range, meta.bit_depth, meta.color_transfer), ("hdr10", 10, "smpte2084"))
            self.assertTrue(meta.hdr_metadata.get("mastering_display"))
            self.assertEqual(int(meta.hdr_metadata.get("max_cll")), 1000)

            slot = DeliverableSlot(id="tiktok", type="video", requirements={"color": {"dynamic_range": ["sdr"]}})
            r = by_rule(VideoValidator().validate(meta, slot, context={}))
            self.assertEqual(r["L2.video.color.dynamic_range"].status.value, "FAIL")
            self.assertIn("tonemap", r["L2.video.color.dynamic_range"].remediation_hint)


if __name__ == "__main__":
    unittest.main()
