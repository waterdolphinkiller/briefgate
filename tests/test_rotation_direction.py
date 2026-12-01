"""Rotation is reported clockwise, the same way for the legacy `rotate` tag and the display matrix."""

import unittest

from briefgate.asset_intelligence import _rotation_from_stream


class TestRotationDirection(unittest.TestCase):
    def test_legacy_rotate_tag_is_clockwise(self) -> None:
        self.assertEqual(_rotation_from_stream({"tags": {"rotate": "90"}}), 90)
        self.assertEqual(_rotation_from_stream({"tags": {"rotate": "270"}}), 270)

    def test_display_matrix_is_counterclockwise_in_ffprobe(self) -> None:
        # A phone portrait clip: ffprobe reports the display matrix as rotation=-90,
        # which is the same picture as the legacy tag rotate=90.
        self.assertEqual(_rotation_from_stream({"side_data_list": [{"rotation": -90}]}), 90)
        self.assertEqual(_rotation_from_stream({"side_data_list": [{"rotation": 90}]}), 270)
        self.assertEqual(_rotation_from_stream({"side_data_list": [{"rotation": -180}]}), 180)

    def test_display_matrix_wins_over_the_legacy_tag(self) -> None:
        stream = {"tags": {"rotate": "0"}, "side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}]}
        self.assertEqual(_rotation_from_stream(stream), 90)

    def test_missing_or_bad_values_mean_no_rotation(self) -> None:
        self.assertEqual(_rotation_from_stream({}), 0)
        self.assertEqual(_rotation_from_stream({"tags": {"rotate": "abc"}}), 0)
        self.assertEqual(_rotation_from_stream({"side_data_list": [{"rotation": "n/a"}]}), 0)


if __name__ == "__main__":
    unittest.main()
