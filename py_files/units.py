"""Unit convention for raw input rasters vs. the columns the models consume.

Rule (established 2026-11-16): every SOURCE raster that feeds the models must be in

    precipitation    mm/hr   (e.g. IMERG precipitationCal, a long-term mean rate)
    soil thickness   cm      (e.g. Soil_Thickness_cm.tif)

The trained models are unchanged and still consume the model-ready columns in

    Prc_mean         mm/month   (30-day month = 720 h, as GallenModel_v3's
                                 RECHARGE_UNIT_TO_M_PER_HR["mm/month"])
    SoilThc_mean     m

so the conversion happens exactly once, where raw rasters become model-ready columns
(scripts/finalize_grid_dataset.py, scripts/replace_grid_column.py,
scripts/infer_grid_v2_9.py). Never convert these two columns anywhere else, and never
hand-roll the factors: import them from here.

Plugin copy of mlprep/py_files/units.py; keep the two identical. In the plugin the grid
route converts once: pinn_grid/align.check_source_units range-checks the whole gridded
Prc / SoilThc rasters, then pinn_grid/features.model_frame converts each strip.

Each source column is also range-checked so a raster still in the legacy unit
(precipitation in mm/month, thickness in m) fails loudly instead of being converted
twice. The checks are coarse guards, not proofs: precipitation in mm/day is not caught.
"""

from dataclasses import dataclass
from typing import Callable, Mapping

import numpy as np

HOURS_PER_MONTH = 720.0
CM_PER_M = 100.0

# A long-term mean rainfall rate above this is not plausible anywhere (10,000 mm/yr is
# ~1.1 mm/hr), while a mm/month raster has medians in the 100s.
MAX_PLAUSIBLE_MEDIAN_PRECIP_MM_HR = 50.0
# A thickness raster in cm whose deepest cell is under 1 m is implausible for a region,
# while a metres raster (NC: max ~49 m, ADN: max ~92 m) stays under 100.
MIN_PLAUSIBLE_MAX_THICKNESS_CM = 100.0
# Reverse guards for model-ready data (already mm/month and m): a monthly precipitation
# median under 5 mm is a raw mm/hr column, and a median soil thickness over 100 m is a
# raw cm column (NC median ~12 m; even the ADN cm placeholder has median ~150).
MIN_PLAUSIBLE_MEDIAN_PRECIP_MM_MONTH = 5.0
MAX_PLAUSIBLE_MEDIAN_THICKNESS_M = 100.0


@dataclass(frozen=True)
class UnitRule:
    """How one model column's source raster is stored and converted."""

    column: str
    quantity: str
    source_unit: str
    model_unit: str
    factor: float  # model value = source value * factor
    check: Callable[[np.ndarray], str | None]  # error message, or None if plausible


def _check_precipitation(values: np.ndarray) -> str | None:
    median = float(np.median(values))
    if median > MAX_PLAUSIBLE_MEDIAN_PRECIP_MM_HR:
        return (f"median {median:.4g} is not a plausible mean rate in mm/hr "
                f"(> {MAX_PLAUSIBLE_MEDIAN_PRECIP_MM_HR:g}); it looks like mm/month")
    return None


def _check_thickness(values: np.ndarray) -> str | None:
    maximum = float(np.max(values))
    if maximum < MIN_PLAUSIBLE_MAX_THICKNESS_CM:
        return (f"max {maximum:.4g} is under {MIN_PLAUSIBLE_MAX_THICKNESS_CM:g} cm "
                f"everywhere; it looks like metres")
    return None


UNIT_RULES: Mapping[str, UnitRule] = {
    rule.column: rule for rule in (
        UnitRule("Prc_mean", "precipitation", "mm/hr", "mm/month", HOURS_PER_MONTH,
                 _check_precipitation),
        UnitRule("SoilThc_mean", "soil thickness", "cm", "m", 1.0 / CM_PER_M,
                 _check_thickness),
    )
}


def _rule(column: str) -> UnitRule:
    if column not in UNIT_RULES:
        raise KeyError(f"No unit rule for {column!r}; known: {sorted(UNIT_RULES)}")
    return UNIT_RULES[column]


def check_source_values(column: str, values, source: str = "") -> None:
    """Raise ValueError unless `values` look like `column`'s source unit.

    NaNs are ignored. Negative values are always an error. `source` names the raster
    or column in the message.
    """
    rule = _rule(column)
    finite = np.asarray(values, dtype="float64")
    finite = finite[np.isfinite(finite)]
    where = f" ({source})" if source else ""
    if finite.size == 0:
        raise ValueError(f"{column}{where}: no finite {rule.quantity} values to check")
    if finite.min() < 0:
        raise ValueError(f"{column}{where}: negative {rule.quantity} ({finite.min():.4g})")
    problem = rule.check(finite)
    if problem:
        raise ValueError(
            f"{column}{where}: {problem}. Source {rule.quantity} rasters must be in "
            f"{rule.source_unit} (see py_files/units.py)."
        )


def check_model_values(column: str, values, source: str = "") -> None:
    """Raise ValueError if model-ready `values` still look like the raw source unit.

    For datasets that should ALREADY be in model units (e.g. a finalize_grid_dataset
    GeoPackage): Prc_mean in mm/month, SoilThc_mean in m. NaNs are ignored.
    """
    rule = _rule(column)
    finite = np.asarray(values, dtype="float64")
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return
    median = float(np.median(finite))
    looks_raw = (median < MIN_PLAUSIBLE_MEDIAN_PRECIP_MM_MONTH if column == "Prc_mean"
                 else median > MAX_PLAUSIBLE_MEDIAN_THICKNESS_M)
    if looks_raw:
        where = f" ({source})" if source else ""
        raise ValueError(
            f"{column}{where}: median {median:.4g} looks like the raw {rule.source_unit}, "
            f"not the model unit {rule.model_unit}. Build model-ready data with "
            f"scripts/finalize_grid_dataset.py (it converts via py_files/units.py)."
        )


def to_model_unit(column: str, values) -> np.ndarray:
    """Source-unit values of `column` -> the model's unit (no range check)."""
    return np.asarray(values, dtype="float64") * _rule(column).factor


def convert_frame(frame, check: bool = True):
    """New DataFrame with every UNIT_RULES column present converted to model units.

    Use check=False only when the whole source was already checked with
    check_source_values (e.g. a chunk of a larger raster, where a per-chunk check could
    misfire on a thin-soil or dry chunk).
    """
    present = [column for column in UNIT_RULES if column in frame.columns]
    if check:
        for column in present:
            check_source_values(column, frame[column].to_numpy())
    return frame.assign(**{column: to_model_unit(column, frame[column].to_numpy())
                           for column in present})


def describe_rules() -> str:
    """One line per rule, for logs."""
    return "; ".join(f"{r.column}: {r.source_unit} -> {r.model_unit} (x{r.factor:g})"
                     for r in UNIT_RULES.values())
