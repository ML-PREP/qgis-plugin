"""Source-raster unit rule: precipitation mm/hr, soil thickness cm (py_files/units.py).

Port of mlprep/tests/test_units.py: the grid route converts the gridded Prc and
SoilThc rasters to the model's units (mm/month, m) with these rules.
"""

import os
import sys
import unittest

import pytest

np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PLUGIN_DIR)

from py_files.units import (  # noqa: E402
    HOURS_PER_MONTH, check_model_values, check_source_values, convert_frame, to_model_unit,
)


class ToModelUnitTest(unittest.TestCase):
    def test_precipitation_mm_hr_becomes_mm_month_with_720_hour_month(self):
        self.assertEqual(HOURS_PER_MONTH, 720.0)
        np.testing.assert_allclose(to_model_unit("Prc_mean", [0.25, 0.3]), [180.0, 216.0])

    def test_thickness_cm_becomes_m(self):
        np.testing.assert_allclose(to_model_unit("SoilThc_mean", [150.0, 1200.0]), [1.5, 12.0])

    def test_unknown_column_is_rejected(self):
        with self.assertRaises(KeyError):
            to_model_unit("Slope_mean", [10.0])


class CheckSourceValuesTest(unittest.TestCase):
    def test_accepts_imerg_like_mm_hr(self):
        check_source_values("Prc_mean", [0.25, 0.3, np.nan, 0.33])

    def test_rejects_legacy_mm_month_precipitation(self):
        with self.assertRaisesRegex(ValueError, "mm/month"):
            check_source_values("Prc_mean", [150.0, 200.0, 230.0])

    def test_accepts_cm_thickness(self):
        check_source_values("SoilThc_mean", [50.0, 1200.0, 4900.0])

    def test_rejects_metres_thickness(self):
        with self.assertRaisesRegex(ValueError, "metres"):
            check_source_values("SoilThc_mean", [0.5, 12.0, 49.0])

    def test_rejects_negative_values(self):
        with self.assertRaisesRegex(ValueError, "negative"):
            check_source_values("Prc_mean", [-1.0, 0.3])

    def test_rejects_all_nan(self):
        with self.assertRaisesRegex(ValueError, "no finite"):
            check_source_values("SoilThc_mean", [np.nan])


class CheckModelValuesTest(unittest.TestCase):
    def test_accepts_model_unit_columns(self):
        check_model_values("Prc_mean", [180.0, 216.0])
        check_model_values("SoilThc_mean", [1.5, 12.0])

    def test_rejects_unconverted_mm_hr_precipitation(self):
        with self.assertRaises(ValueError):
            check_model_values("Prc_mean", [0.25, 0.3])

    def test_rejects_unconverted_cm_thickness(self):
        with self.assertRaises(ValueError):
            check_model_values("SoilThc_mean", [150.0, 1200.0])

    def test_all_nan_passes(self):
        check_model_values("SoilThc_mean", [np.nan])


class ConvertFrameTest(unittest.TestCase):
    def test_converts_rule_columns_and_leaves_others_and_input_untouched(self):
        frame = pd.DataFrame({"Prc_mean": [0.3], "SoilThc_mean": [1200.0], "Slope_mean": [25.0]})
        out = convert_frame(frame)
        self.assertAlmostEqual(out["Prc_mean"].iloc[0], 216.0)
        self.assertAlmostEqual(out["SoilThc_mean"].iloc[0], 12.0)
        self.assertEqual(out["Slope_mean"].iloc[0], 25.0)
        self.assertEqual(frame["Prc_mean"].iloc[0], 0.3)  # no mutation

    def test_frame_without_rule_columns_passes_through(self):
        frame = pd.DataFrame({"Slope_mean": [25.0]})
        pd.testing.assert_frame_equal(convert_frame(frame), frame)

    def test_check_false_skips_range_check(self):
        frame = pd.DataFrame({"SoilThc_mean": [40.0, 60.0]})  # a thin-soil chunk
        np.testing.assert_allclose(convert_frame(frame, check=False)["SoilThc_mean"], [0.4, 0.6])
        with self.assertRaises(ValueError):
            convert_frame(frame)
