"""Landslide detection (run in ls_detect_env).

Reads the post-event Sentinel-2 image onto one grid -- cropped to the ROI, or
to the DEM's extent without one -- and detects landslides on it with:

    otsu      NDVI drop between the pre- and post-event images, cut at Otsu's
              threshold, on steep high ground only (ported from v4.4)
    cnn       the Keras segmentation model in model_lsi/
    ensemble  the cells both flag

Land cover from the optional LULC shapefile is then cleared. Prints a
"STAGE: ..." line as it reaches each step, and one JSON status object as the
last line.

    python landslide_worker.py --method otsu --dem dem.tif --before pre.tif \\
        --after post.tif --output mask.tif
"""

import argparse
import json
import os
import sys
from dataclasses import dataclass

import geopandas as gpd
import numpy as np
import rasterio
import rasterio.mask
from rasterio import features
from rasterio.transform import array_bounds
from rasterio.warp import Resampling, reproject, transform_bounds
from rasterio.windows import Window, from_bounds
from skimage.filters import threshold_otsu

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import landslide_masks as lm  # noqa: E402

# Suppress TensorFlow logging spam
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "2"

OTSU, CNN, ENSEMBLE = "otsu", "cnn", "ensemble"

# Progress lines the plugin shows while detection runs. Must match
# STAGE_PREFIX in landslide/detection.py.
STAGE_PREFIX = "STAGE:"
METHODS = (OTSU, CNN, ENSEMBLE)

# CNN
CNN_BAND_COUNT = 12
PATCH_SIZE = 128
OVERLAP = 0.5
CNN_CUT_OFF = 0.5
# L4S native units the model was trained on.
SLOPE_DEGREES_PER_UNIT = 10.0
DEM_METRES_PER_UNIT = 1000.0

# LULC
METRIC_CRS = "EPSG:32651"
BUFFER_METERS = 10
LULC_EXCLUDED_CLASSES = (
    "Built-up",
    "Inland Water",
    "Marshland/Swamp",
    "Open/Barren",
    "Annual Crop",
)
LULC_CLASS_COLUMNS = ("Class_Name", "CLASS_NAME", "type", "TYPE", "class_name")


@dataclass(frozen=True)
class Grid:
    """The post-event image as read for detection, and where its cells lie."""

    image: np.ndarray  # (bands, rows, cols)
    transform: object
    crs: object
    meta: dict

    @property
    def shape(self):
        return self.image.shape[1:]


def _stage(label, step, *args):
    """Runs one step, prefixing any error with the stage the user sees."""
    try:
        return step(*args)
    except Exception as e:
        raise RuntimeError(f"{label}: {e}") from e


def report_stage(message):
    """Tells the plugin which step is running; flushed so it shows at once."""
    print(f"{STAGE_PREFIX} {message}", flush=True)


def _given(path):
    return bool(path) and str(path).lower() != "none" and os.path.exists(path)


def _in_crs(geom, geom_crs, crs):
    return gpd.GeoSeries([geom], crs=geom_crs).to_crs(crs).iloc[0]


# ----------------------------------------------------------------------
# Inputs
# ----------------------------------------------------------------------
def load_roi(roi_path, filter_col, filter_val):
    """(geometry, crs) of the chosen admin unit, or (None, None)."""
    if not _given(roi_path):
        return None, None
    gdf = gpd.read_file(roi_path)
    if filter_col and filter_val:
        gdf = gdf[gdf[filter_col] == filter_val]
    if gdf.empty:
        return None, None
    return gdf.geometry.unary_union, gdf.crs


def read_post_event(after_path, dem_path, roi_geom, roi_crs):
    """The post-event image cropped to the ROI, or to the DEM's extent."""
    with rasterio.open(after_path) as src:
        if roi_geom is not None:
            geom = _in_crs(roi_geom, roi_crs, src.crs)
            image, transform = rasterio.mask.mask(
                src, [geom], crop=True, nodata=np.nan, filled=True
            )
        else:
            with rasterio.open(dem_path) as src_dem:
                bbox = transform_bounds(src_dem.crs, src.crs, *src_dem.bounds)
            window = from_bounds(*bbox, transform=src.transform)
            window = window.round_lengths().round_offsets()
            image = src.read(window=window, boundless=True, fill_value=0)
            transform = src.window_transform(window)
        meta = {
            **src.meta,
            "driver": "GTiff",
            "height": image.shape[1],
            "width": image.shape[2],
            "transform": transform,
        }
        return Grid(image=image, transform=transform, crs=src.crs, meta=meta)


# ----------------------------------------------------------------------
# Otsu
# ----------------------------------------------------------------------
def _window_over(src, grid):
    """The window of `src` covering the grid, one cell wider on every side."""
    grid_bounds = array_bounds(*grid.shape, grid.transform)
    bounds = transform_bounds(grid.crs, src.crs, *grid_bounds)
    window = from_bounds(*bounds, transform=src.transform)
    window = window.round_offsets().round_lengths()
    return Window(
        window.col_off - 1, window.row_off - 1, window.width + 2, window.height + 2
    )


def _pre_event_on_grid(before_path, grid):
    """The pre-event image resampled onto the post-event grid; NaN off it.

    Only the part under the grid is read, so a full Sentinel-2 tile costs no
    more memory than the ROI it covers.
    """
    with rasterio.open(before_path) as src:
        window = _window_over(src, grid)
        fill = src.nodata if src.nodata is not None else 0
        source = src.read(window=window, boundless=True, fill_value=fill)
        image = np.full((src.count, *grid.shape), np.nan, dtype=np.float32)
        reproject(
            source=source.astype(np.float32),
            destination=image,
            src_transform=src.window_transform(window),
            src_crs=src.crs,
            src_nodata=src.nodata,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            dst_nodata=np.nan,
            resampling=Resampling.nearest,
        )
    return image


def _steep_ground_on_grid(dem_path, grid, roi_geom, roi_crs):
    """v4.4's landslide-prone terrain, derived at the DEM's own resolution.

    Cells off the ROI or without data are NaN, not 0, so the ROI's rim does
    not read as a cliff.
    """
    with rasterio.open(dem_path) as src:
        if roi_geom is not None:
            geom = _in_crs(roi_geom, roi_crs, src.crs)
            dem, transform = rasterio.mask.mask(src, [geom], crop=True, filled=False)
        else:
            dem, transform = src.read(masked=True), src.transform
        elevation = np.ma.filled(dem[0].astype(np.float64), np.nan)
        res_x, res_y = src.res
        slope = lm.slope_percent(elevation, res_x, res_y, src.crs.is_geographic)
        steep = lm.steep_high_ground(elevation, slope).astype(np.uint8)

        on_grid = np.zeros(grid.shape, dtype=np.uint8)
        reproject(
            source=steep,
            destination=on_grid,
            src_transform=transform,
            src_crs=src.crs,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            resampling=Resampling.nearest,
        )
    return on_grid.astype(bool)


def otsu_mask(grid, before_path, dem_path, roi_geom, roi_crs):
    ndvi_diff = lm.ndvi(grid.image) - lm.ndvi(_pre_event_on_grid(before_path, grid))
    candidates = _steep_ground_on_grid(dem_path, grid, roi_geom, roi_crs)
    return lm.change_mask(ndvi_diff, candidates, threshold=threshold_otsu)


# ----------------------------------------------------------------------
# CNN
# ----------------------------------------------------------------------
def _dem_on_grid(dem_path, grid):
    dem = np.zeros(grid.shape, dtype=np.float32)
    with rasterio.open(dem_path) as src:
        reproject(
            source=src.read(1),
            destination=dem,
            src_transform=src.transform,
            src_crs=src.crs,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            resampling=Resampling.bilinear,
        )
    return dem


def _scaled_by_band_mean(band):
    valid = band[np.isfinite(band) & (band > 0)]
    mean = valid.mean() if valid.size > 0 else 1.0
    return np.nan_to_num(band) / mean


def cnn_inputs(grid, dem_path, stats_path):
    """The model's (rows, cols, 14) input: 12 S2 bands, slope and DEM."""
    band_count = grid.image.shape[0]
    if band_count < CNN_BAND_COUNT:
        raise ValueError(
            f"Expected {CNN_BAND_COUNT} bands in Sentinel-2 image, got {band_count}"
        )

    dem = _dem_on_grid(dem_path, grid)
    res_x, res_y = abs(grid.transform[0]), abs(grid.transform[4])
    scale = lm.METRES_PER_DEGREE if grid.crs.to_epsg() == 4326 else 1
    dy, dx = np.gradient(dem, res_y * scale, res_x * scale)
    slope_deg = np.degrees(np.arctan(np.sqrt(dx**2 + dy**2)))

    bands = np.stack(
        [_scaled_by_band_mean(band) for band in grid.image[:CNN_BAND_COUNT]]
    ).astype(np.float32)
    stacked = np.vstack(
        [
            bands,
            (slope_deg / SLOPE_DEGREES_PER_UNIT)[np.newaxis],
            (dem / DEM_METRES_PER_UNIT)[np.newaxis],
        ]
    )
    stacked = np.nan_to_num(np.transpose(stacked, (1, 2, 0)), nan=0.0)

    with open(stats_path, "r", encoding="utf-8") as f:
        stats = json.load(f)
    mean = np.array(stats["mean"], dtype=np.float32)
    std = np.array(stats["std"], dtype=np.float32)
    return (stacked - mean) / std


def _tile_starts(length):
    stride = max(1, int(PATCH_SIZE * (1.0 - OVERLAP)))
    starts = range(0, max(1, length - PATCH_SIZE + 1), stride)
    return sorted(set(starts) | {max(0, length - PATCH_SIZE)})


def cnn_probability(model, inputs):
    """P(landslide) per cell; overlapping tiles blended with a Hann window."""
    rows, cols = inputs.shape[:2]
    win_1d = np.hanning(PATCH_SIZE + 2)[1:-1]
    window = np.outer(win_1d, win_1d).astype(np.float32)
    prob_acc = np.zeros((rows, cols), np.float32)
    weight_acc = np.zeros((rows, cols), np.float32)

    for r in _tile_starts(rows):
        for c in _tile_starts(cols):
            h, w = min(PATCH_SIZE, rows - r), min(PATCH_SIZE, cols - c)
            tile = inputs[r : r + h, c : c + w, :]
            if (h, w) != (PATCH_SIZE, PATCH_SIZE):
                pad = ((0, PATCH_SIZE - h), (0, PATCH_SIZE - w), (0, 0))
                tile = np.pad(tile, pad, mode="reflect")
            preds = model.predict(tile[np.newaxis].astype(np.float32), verbose=0)[0]
            prob = lm.landslide_probability(preds)
            prob_acc[r : r + h, c : c + w] += (prob * window)[:h, :w]
            weight_acc[r : r + h, c : c + w] += window[:h, :w]

    return prob_acc / np.maximum(weight_acc, 1e-6)


def cnn_mask(grid, dem_path, model_path, stats_path):
    # Slow to import, and only the CNN needs it.
    import tensorflow as tf

    inputs = cnn_inputs(grid, dem_path, stats_path)
    model = tf.keras.models.load_model(model_path, compile=False)
    return (cnn_probability(model, inputs) > CNN_CUT_OFF).astype(np.uint8)


# ----------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------
def apply_lulc_mask(mask, lulc_path, grid):
    """`mask` with built-up, water and similar land cover (buffered) cleared."""
    if not _given(lulc_path):
        return mask
    landcover = gpd.read_file(lulc_path).to_crs(grid.crs)
    column = next((c for c in LULC_CLASS_COLUMNS if c in landcover.columns), None)
    if column is None:
        return mask
    excluded = landcover[landcover[column].isin(LULC_EXCLUDED_CLASSES)]
    if excluded.empty:
        return mask
    buffered = excluded.to_crs(METRIC_CRS).buffer(BUFFER_METERS).to_crs(grid.crs)
    covered = features.geometry_mask(
        buffered, out_shape=grid.shape, transform=grid.transform, invert=True
    )
    return np.where(covered, 0, mask).astype(np.uint8)


def write_mask(path, mask, grid):
    meta = {**grid.meta, "count": 1, "dtype": "uint8", "nodata": 0}
    with rasterio.open(path, "w", **meta) as dst:
        dst.write(mask, 1)


# ----------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------
def detection_mask(args, grid, roi_geom, roi_crs):
    def otsu():
        report_stage("Running Otsu change detection")
        return _stage(
            "Otsu Detection Error",
            otsu_mask, grid, args.before, args.dem, roi_geom, roi_crs,
        )

    def cnn():
        report_stage("Running the CNN model")
        return _stage(
            "AI Inference Error",
            cnn_mask, grid, args.dem, args.model_path, args.stats_path,
        )

    if args.method == OTSU:
        return otsu()
    if args.method == CNN:
        return cnn()
    return lm.ensemble(otsu(), cnn())


def run(args):
    report_stage("Loading the region of interest")
    roi_geom, roi_crs = _stage(
        "ROI Loading Error", load_roi, args.roi_path, args.filter_col, args.filter_val
    )
    report_stage("Reading the post-event image")
    grid = _stage(
        "Post-Event Reading Error",
        read_post_event, args.after, args.dem, roi_geom, roi_crs,
    )
    mask = detection_mask(args, grid, roi_geom, roi_crs)

    # LULC only refines the result; a bad shapefile should not discard it.
    warnings = []
    report_stage("Clearing excluded land cover")
    try:
        mask = apply_lulc_mask(mask, args.lulc, grid)
    except Exception as e:
        warnings.append(f"LULC masking skipped: {e}")

    report_stage("Writing the result")
    write_mask(args.output, mask, grid)
    return {
        "status": "success",
        "output_mask": args.output,
        "method_used": args.method,
        "warnings": warnings,
    }


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Landslide detection worker.")
    parser.add_argument("--method", required=True, choices=METHODS)
    parser.add_argument("--dem", required=True)
    parser.add_argument("--before", required=False, default=None)
    parser.add_argument("--after", required=True)
    parser.add_argument("--lulc", required=False, default=None)
    parser.add_argument("--output", required=True)
    parser.add_argument("--roi_path", required=False, default=None)
    parser.add_argument("--filter_col", required=False, default=None)
    parser.add_argument("--filter_val", required=False, default=None)
    parser.add_argument("--model_path", required=False, default=None)
    parser.add_argument("--stats_path", required=False, default=None)
    args = parser.parse_args(argv)

    if args.method in (OTSU, ENSEMBLE) and not args.before:
        parser.error(f"--method {args.method} needs --before (the pre-event image)")
    if args.method in (CNN, ENSEMBLE) and not (args.model_path and args.stats_path):
        parser.error(f"--method {args.method} needs --model_path and --stats_path")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        result = run(args)
    except Exception as e:
        result = {"status": "error", "message": str(e)}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
