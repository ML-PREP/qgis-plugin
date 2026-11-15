"""Array maths of the landslide detectors (Otsu and ensemble ported from MLPREP
Plugin v4.4).

Pure numpy, no I/O: landslide_worker.py reads the rasters onto one grid and
calls these, so they can be tested without the detection environment. It sits
beside the worker, not in landslide/, because every module in that package is
imported when QGIS loads the plugin, and QGIS does not always bundle numpy.
"""

import numpy as np

# Sentinel-2 L2A as a 12-band stack (B1..B8, B8A, B9, B11, B12); bands after
# the twelfth (B10 in some exports) are ignored, as the CNN ignores them.
S2_BAND_COUNT = 12
S2_NIR_INDEX = 7  # B8
S2_RED_INDEX = 3  # B4
# Anything else is read as a false-colour composite: NIR, red, green.
COMPOSITE_NIR_INDEX = 0
COMPOSITE_RED_INDEX = 1
MIN_NDVI_BANDS = 3

METRES_PER_DEGREE = 111320

# v4.4 classified the terrain into nine geomorphology classes and kept only
# classes 8 and 9 as landslide-prone. Those two together are exactly the cells
# at or above 50 m elevation on slopes of 20 % or more.
STEEP_MIN_ELEVATION_M = 50
STEEP_MIN_SLOPE_PERCENT = 20


def ndvi(image):
    """NDVI of a (bands, rows, cols) image; NaN where NIR + red is zero."""
    band_count = image.shape[0]
    if band_count >= S2_BAND_COUNT:
        nir_index, red_index = S2_NIR_INDEX, S2_RED_INDEX
    elif band_count >= MIN_NDVI_BANDS:
        nir_index, red_index = COMPOSITE_NIR_INDEX, COMPOSITE_RED_INDEX
    else:
        raise ValueError(
            f"Image has {band_count} bands. NDVI needs at least {MIN_NDVI_BANDS}."
        )

    nir = image[nir_index].astype(np.float64)
    red = image[red_index].astype(np.float64)
    total = nir + red
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(total != 0, (nir - red) / total, np.nan)


def slope_percent(elevation, res_x, res_y, is_geographic):
    """Slope in percent; degree-sized cells are converted to metres first."""
    scale = METRES_PER_DEGREE if is_geographic else 1.0
    dy, dx = np.gradient(elevation, res_y * scale, res_x * scale)
    return np.sqrt(dx**2 + dy**2) * 100


def steep_high_ground(elevation, slope):
    """Cells the Otsu detector may flag: v4.4 geomorphology classes 8 and 9."""
    return (elevation >= STEEP_MIN_ELEVATION_M) & (slope >= STEEP_MIN_SLOPE_PERCENT)


def change_mask(ndvi_diff, candidates, threshold):
    """1 where vegetation dropped below the `threshold` cut-off, else 0.

    `threshold` receives the finite NDVI differences of the candidate cells
    (skimage's threshold_otsu in the worker) and returns the cut-off.
    """
    valid = candidates & np.isfinite(ndvi_diff)
    if not valid.any():
        return np.zeros(ndvi_diff.shape, dtype=np.uint8)
    cut_off = threshold(ndvi_diff[valid])
    return (valid & (ndvi_diff < cut_off)).astype(np.uint8)


def landslide_probability(preds):
    """P(landslide) per cell from the model's (rows, cols, channels) output.

    One channel is already a probability; more are logits, softmaxed with
    class 1 as landslide.
    """
    if preds.shape[-1] == 1:
        return preds[..., 0]
    shifted = np.exp(preds - preds.max(axis=-1, keepdims=True))
    return (shifted / shifted.sum(axis=-1, keepdims=True))[..., 1]


def ensemble(otsu_mask, cnn_mask):
    """Cells both detectors flagged."""
    if otsu_mask.shape != cnn_mask.shape:
        raise ValueError(
            f"Otsu and CNN masks are on different grids: "
            f"{otsu_mask.shape} vs {cnn_mask.shape}"
        )
    return np.logical_and(otsu_mask, cnn_mask).astype(np.uint8)
