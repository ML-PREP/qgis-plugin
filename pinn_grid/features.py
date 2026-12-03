"""Model-ready rows from gridded inputs, as the grid PINN was trained and run.

Mirrors the notebook's inference (cotabato_grid_v2-9, section 5): cells with
a missing input, a slope under 10 degrees or no bulk density are not
predicted, the soil-map codes are renamed to the names the model's
StringLookup knows, and both soil indices are derived. Bulk density stays in
cg/cm3: the v2-9 physics converts it itself (bulk_density_unit="cg/cm3").
Precipitation (mm/hr) and soil thickness (cm) are converted to the model's
mm/month and m (py_files/units.py), as mlprep's finalize_grid_dataset.py does.

Soil-map codes differ between areas, so the code -> name table is looked up per
run (soil_recode_path): an explicit file, else `<soil raster stem>.recode.json`
beside the soil-type raster, else the model folder's soil_type_recode.json.
"""

import json
import os

import numpy as np
import pandas as pd

from py_files.soil_texture import (
    UNDIFFERENTIATED_NAME,
    soil_texture_idx,
    soil_type_idx,
)
from py_files.units import UNIT_RULES, to_model_unit

from .inputs import BULK_DENSITY_INPUT, MODEL_COLUMNS, SLOPE_INPUT, SOIL_TYPE_INPUT

# preprocessing() drops gentler cells, in training and in the notebook.
MIN_SLOPE_DEG = 10.0
# The model folder's code -> soil-map name table, and the per-area sidecar suffix.
SOIL_RECODE_FILE = "soil_type_recode.json"
SOIL_RECODE_SIDECAR_SUFFIX = ".recode.json"


def soil_recode_path(model_dir, soil_raster, explicit=None):
    """The soil recode table to use: `explicit`, the soil raster's sidecar, or the model's."""
    if explicit:
        if not os.path.isfile(explicit):
            raise FileNotFoundError(f"Soil recode file not found: {explicit}")
        return explicit
    sidecar = os.path.splitext(soil_raster)[0] + SOIL_RECODE_SIDECAR_SUFFIX
    if os.path.isfile(sidecar):
        return sidecar
    model_recode = os.path.join(model_dir, SOIL_RECODE_FILE)
    if not os.path.isfile(model_recode):
        raise FileNotFoundError(
            f"No soil recode table: pass --soil-recode, put {os.path.basename(sidecar)} "
            f"beside the soil-type raster, or add {model_recode}"
        )
    return model_recode


def load_soil_recode(path):
    """{soil code: soil-map name} from a soil_type_recode.json-style file."""
    with open(path, encoding="utf-8") as handle:
        codes = json.load(handle)["codes"]
    return {int(float(code)): name for code, name in codes.items()}


def valid_cells(columns):
    """Cells that can be predicted: every input present, steep, with soil."""
    valid = np.logical_and.reduce([np.isfinite(values) for values in columns.values()])
    with np.errstate(invalid="ignore"):
        valid &= columns[SLOPE_INPUT] >= MIN_SLOPE_DEG
        valid &= columns[BULK_DENSITY_INPUT] > 0
    return valid


def recode_soil_types(codes, recode):
    """(soil-map names, codes not in `recode`); unknown codes are Undifferentiated."""
    rounded = np.rint(np.asarray(codes, dtype=float)).astype(np.int64)
    names = np.array([recode.get(code, UNDIFFERENTIATED_NAME) for code in rounded], dtype=object)
    unknown = set(np.unique(rounded).tolist()) - set(recode)
    return names, unknown


def _to_model_unit(name, values):
    """Source -> model unit for the py_files/units.py inputs; others unchanged."""
    column = MODEL_COLUMNS[name]
    return to_model_unit(column, values) if column in UNIT_RULES else values


def model_frame(columns, recode):
    """(DataFrame in the model's column names, unknown soil codes).

    `columns` holds one array per input name, for the valid cells only, in the
    source units; the whole gridded rasters were range-checked beforehand
    (pinn_grid/align.check_source_units).
    """
    names, unknown = recode_soil_types(columns[SOIL_TYPE_INPUT], recode)
    frame = pd.DataFrame({
        MODEL_COLUMNS[name]: np.asarray(_to_model_unit(name, values), dtype=np.float32)
        for name, values in columns.items()
        if name != SOIL_TYPE_INPUT
    })
    frame["type"] = names
    frame["soil_texture_idx"] = soil_texture_idx(
        frame["Clay_mean"], frame["Silt_mean"], frame["Sand_mean"]
    ).astype(np.float32)
    frame["soil_type_idx"] = soil_type_idx(names).astype(np.float32)
    return frame, unknown
