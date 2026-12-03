"""Building and interpreting a landslide_worker.py run. No Qt or QGIS here."""

import json
import os
import sys
import tempfile
from dataclasses import dataclass

from ..common import paths

ENSEMBLE = "ensemble"
OTSU = "otsu"
CNN = "cnn"

# The worker prints "STAGE: <what it is doing>" as it reaches each step. Must
# match STAGE_PREFIX in landslide_worker.py, which cannot import the plugin.
STAGE_PREFIX = "STAGE:"

SECONDS_PER_MINUTE = 60
SECONDS_PER_HOUR = 3600


@dataclass(frozen=True)
class DetectionMethod:
    key: str  # the worker's --method value
    label: str
    needs_pre_event: bool  # Otsu compares pre- and post-event NDVI
    needs_model: bool  # the CNN runs the Keras model


# In the order the tab offers them; the first is the default.
METHODS = (
    DetectionMethod(ENSEMBLE, "Ensemble (Otsu + CNN)", True, True),
    DetectionMethod(OTSU, "Otsu's Method Only", True, False),
    DetectionMethod(CNN, "CNN Deep Learning Only", False, True),
)


def method_by_key(key):
    for method in METHODS:
        if method.key == key:
            return method
    raise ValueError(f"Unknown detection method: {key!r}")


def required_model_files(method):
    """The bundled files the method cannot run without."""
    if not method.needs_model:
        return ()
    return (paths.LANDSLIDE_MODEL, paths.LANDSLIDE_NORM_STATS)


@dataclass(frozen=True)
class DetectionRequest:
    method: DetectionMethod
    dem: str
    before: str  # "" when the method does not use a pre-event image
    after: str
    lulc: str
    roi_path: str
    filter_col: str
    filter_val: str


def build_detection_command(python_exe, request, output_path):
    """argv for landslide_worker.py inside the detection virtualenv."""
    command = [
        python_exe,
        paths.LANDSLIDE_WORKER_SCRIPT,
        "--method",
        request.method.key,
        "--dem",
        request.dem,
        "--after",
        request.after,
        "--lulc",
        request.lulc,
        "--output",
        output_path,
        "--roi_path",
        request.roi_path,
        "--filter_col",
        request.filter_col,
        "--filter_val",
        request.filter_val,
    ]
    pre_event = ["--before", request.before] if request.method.needs_pre_event else []
    model_files = required_model_files(request.method)
    model = (
        ["--model_path", model_files[0], "--stats_path", model_files[1]]
        if model_files
        else []
    )
    return command + pre_event + model


def new_result_path(method, directory=None):
    """A new, empty GeoTIFF path for one run's mask (temp dir by default).

    Every run gets its own file: the project layer an earlier run added keeps
    pointing at, and holding open, the file that run wrote.
    """
    handle, path = tempfile.mkstemp(
        prefix=f"landslide_{method.key}_", suffix=".tif", dir=directory
    )
    os.close(handle)
    return path


def detection_environment(environ=None, platform=sys.platform, prefix=sys.prefix):
    """Environment for the worker: QGIS's Python variables stripped.

    On Windows QGIS's bin/ is put first on PATH so the worker finds the GDAL
    DLLs that live there.
    """
    env = dict(os.environ if environ is None else environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    if platform == "win32":
        qgis_bin = os.path.join(os.path.dirname(os.path.dirname(prefix)), "bin")
        if os.path.exists(qgis_bin):
            env["PATH"] = qgis_bin + os.pathsep + env.get("PATH", "")
    return env


def stage_from_line(line):
    """The step a worker output line reports, or None if it reports none."""
    text = line.strip()
    if not text.startswith(STAGE_PREFIX):
        return None
    return text[len(STAGE_PREFIX) :].strip() or None


def elapsed_text(seconds):
    """`seconds` as m:ss, or h:mm:ss from an hour on."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, SECONDS_PER_HOUR)
    minutes, secs = divmod(rest, SECONDS_PER_MINUTE)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def parse_worker_result(stdout):
    """The worker's final JSON status line. Raises json.JSONDecodeError.

    STAGE lines come before it, so only the last line is read.
    """
    lines = stdout.strip().split("\n")
    return json.loads(lines[-1] if lines else "")
