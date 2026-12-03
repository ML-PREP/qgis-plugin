"""landslide_masks.py: the array maths of the Otsu and ensemble detectors.

Pure numpy, so these run in CI; the rasterio I/O around them is in
landslide_worker.py.
"""

import importlib.util
import os

import pytest

np = pytest.importorskip("numpy")

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "landslide_masks", os.path.join(PLUGIN_DIR, "landslide_masks.py")
)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


def stack(nir, red, bands):
    """A (bands, 1, n) image with NIR and red at the given band indices."""
    nir_index, red_index = (7, 3) if bands == 12 else (0, 1)
    image = np.zeros((bands, 1, len(nir)), dtype=np.float32)
    image[nir_index, 0] = nir
    image[red_index, 0] = red
    return image


class TestNdvi:
    def test_twelve_band_stack_reads_b8_and_b4(self):
        # Arrange
        image = stack(nir=[0.6, 0.5], red=[0.2, 0.5], bands=12)

        # Act
        result = m.ndvi(image)

        # Assert
        np.testing.assert_allclose(result, [[0.5, 0.0]])

    def test_thirteen_band_stack_still_reads_b8_and_b4(self):
        # Arrange: B10 appended after the 12 bands the CNN reads.
        image = np.concatenate([stack(nir=[0.6], red=[0.2], bands=12),
                                np.full((1, 1, 1), 0.9, np.float32)])

        # Act / Assert
        np.testing.assert_allclose(m.ndvi(image), [[0.5]])

    def test_composite_reads_first_two_bands(self):
        image = stack(nir=[0.3], red=[0.1], bands=3)
        np.testing.assert_allclose(m.ndvi(image), [[0.5]])

    def test_zero_denominator_is_nan(self):
        image = stack(nir=[0.0], red=[0.0], bands=12)
        assert np.isnan(m.ndvi(image)).all()

    def test_too_few_bands_raises(self):
        with pytest.raises(ValueError, match="2 bands"):
            m.ndvi(np.zeros((2, 1, 1)))


class TestSlopePercent:
    def test_projected_ramp(self):
        # Arrange: rises 10 m per 100 m cell eastwards -> 10 % slope.
        elevation = np.tile(np.arange(4, dtype=np.float64) * 10, (3, 1))

        # Act
        slope = m.slope_percent(elevation, res_x=100, res_y=100, is_geographic=False)

        # Assert
        np.testing.assert_allclose(slope, 10.0)

    def test_geographic_cells_are_scaled_to_metres(self):
        elevation = np.tile(np.arange(3, dtype=np.float64) * 1113.2, (3, 1))
        slope = m.slope_percent(elevation, res_x=0.1, res_y=0.1, is_geographic=True)
        np.testing.assert_allclose(slope, 10.0)


class TestSteepHighGround:
    def test_matches_v44_classes_eight_and_nine(self):
        # Arrange: (elevation m, slope %) pairs around both thresholds.
        elevation = np.array([[49.0, 50.0, 500.0, 600.0, 600.0, np.nan]])
        slope = np.array([[30.0, 20.0, 25.0, 19.9, 20.0, 40.0]])

        # Act
        result = m.steep_high_ground(elevation, slope)

        # Assert
        assert result.tolist() == [[False, True, True, False, True, False]]


class TestChangeMask:
    def test_flags_vegetation_loss_below_threshold(self):
        # Arrange
        ndvi_diff = np.array([[-0.5, -0.1, 0.2]])
        candidates = np.array([[True, True, True]])

        # Act
        mask = m.change_mask(ndvi_diff, candidates, threshold=lambda v: -0.2)

        # Assert
        assert mask.dtype == np.uint8
        assert mask.tolist() == [[1, 0, 0]]

    def test_threshold_sees_only_valid_candidates(self):
        # Arrange
        ndvi_diff = np.array([[-0.5, np.nan, -0.4, -0.9]])
        candidates = np.array([[True, True, True, False]])
        seen = []

        # Act
        m.change_mask(ndvi_diff, candidates, threshold=lambda v: seen.append(v) or 0.0)

        # Assert
        np.testing.assert_allclose(sorted(seen[0]), [-0.5, -0.4])

    def test_pixels_outside_candidates_are_never_flagged(self):
        ndvi_diff = np.array([[-0.9, -0.9]])
        candidates = np.array([[True, False]])
        mask = m.change_mask(ndvi_diff, candidates, threshold=lambda v: 0.0)
        assert mask.tolist() == [[1, 0]]

    def test_no_valid_pixels_gives_empty_mask(self):
        # Arrange
        ndvi_diff = np.full((2, 2), np.nan)

        # Act
        mask = m.change_mask(ndvi_diff, np.ones((2, 2), bool), threshold=pytest.fail)

        # Assert
        assert mask.tolist() == [[0, 0], [0, 0]]

    def test_inputs_are_not_modified(self):
        # Arrange
        ndvi_diff = np.array([[-0.5, 0.3]])
        before = ndvi_diff.copy()

        # Act
        m.change_mask(ndvi_diff, np.array([[False, True]]), threshold=lambda v: 0.0)

        # Assert
        np.testing.assert_array_equal(ndvi_diff, before)


class TestLandslideProbability:
    def test_single_channel_output_is_already_a_probability(self):
        preds = np.array([[[0.2], [0.9]]], dtype=np.float32)
        np.testing.assert_allclose(m.landslide_probability(preds), [[0.2, 0.9]])

    def test_two_class_logits_take_the_softmax_of_class_one(self):
        # Arrange: logits (0, ln 3) -> p(class 1) = 3 / (1 + 3).
        preds = np.array([[[0.0, np.log(3.0)], [5.0, 5.0]]], dtype=np.float32)

        # Act
        result = m.landslide_probability(preds)

        # Assert
        np.testing.assert_allclose(result, [[0.75, 0.5]], rtol=1e-6)

    def test_large_logits_do_not_overflow(self):
        preds = np.array([[[1000.0, 1001.0]]], dtype=np.float32)
        assert np.isfinite(m.landslide_probability(preds)).all()


class TestEnsemble:
    def test_keeps_pixels_both_detectors_agree_on(self):
        # Arrange
        otsu = np.array([[1, 1, 0, 0]], dtype=np.uint8)
        cnn = np.array([[1, 0, 1, 0]], dtype=np.uint8)

        # Act
        result = m.ensemble(otsu, cnn)

        # Assert
        assert result.dtype == np.uint8
        assert result.tolist() == [[1, 0, 0, 0]]

    def test_different_grids_raise(self):
        with pytest.raises(ValueError, match="grid"):
            m.ensemble(np.zeros((2, 3), np.uint8), np.zeros((3, 2), np.uint8))
