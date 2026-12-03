"""Command line, environment and result parsing for landslide_worker.py."""

import importlib
import json
import os
import sys
import types

import pytest

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_pkg = types.ModuleType("mlprep_plugin")
_pkg.__path__ = [PLUGIN_DIR]
sys.modules.setdefault("mlprep_plugin", _pkg)

detection = importlib.import_module("mlprep_plugin.landslide.detection")
paths = importlib.import_module("mlprep_plugin.common.paths")


COMMON_FLAGS = {
    "--dem": "dem.tif",
    "--after": "post.tif",
    "--lulc": "None",
    "--output": "out.tif",
    "--roi_path": "roi.shp",
    "--filter_col": "ADM3_EN",
    "--filter_val": "Alamada",
}
MODEL_FLAGS = {
    "--model_path": paths.LANDSLIDE_MODEL,
    "--stats_path": paths.LANDSLIDE_NORM_STATS,
}


def make_request(method_key=detection.CNN, before=""):
    return detection.DetectionRequest(
        method=detection.method_by_key(method_key),
        dem="dem.tif",
        before=before,
        after="post.tif",
        lulc="None",
        roi_path="roi.shp",
        filter_col="ADM3_EN",
        filter_val="Alamada",
    )


def command_flags(request):
    cmd = detection.build_detection_command("py", request, "out.tif")
    assert cmd[:2] == ["py", paths.LANDSLIDE_WORKER_SCRIPT]
    return dict(zip(cmd[2::2], cmd[3::2]))


class TestMethods:
    def test_offered_in_v44_order_with_ensemble_first(self):
        assert [m.key for m in detection.METHODS] == ["ensemble", "otsu", "cnn"]

    @pytest.mark.parametrize(
        "key,needs_pre_event,needs_model",
        [("ensemble", True, True), ("otsu", True, False), ("cnn", False, True)],
    )
    def test_inputs_each_method_needs(self, key, needs_pre_event, needs_model):
        method = detection.method_by_key(key)
        assert method.needs_pre_event is needs_pre_event
        assert method.needs_model is needs_model

    def test_unknown_key_raises(self):
        with pytest.raises(ValueError, match="svm"):
            detection.method_by_key("svm")

    def test_only_cnn_methods_require_model_files(self):
        assert detection.required_model_files(detection.method_by_key("otsu")) == ()
        assert detection.required_model_files(detection.method_by_key("cnn")) == (
            paths.LANDSLIDE_MODEL,
            paths.LANDSLIDE_NORM_STATS,
        )


class TestBuildDetectionCommand:
    def test_cnn_passes_the_model_and_no_pre_event(self):
        flags = command_flags(make_request("cnn"))
        assert flags == {"--method": "cnn", **COMMON_FLAGS, **MODEL_FLAGS}

    def test_otsu_passes_the_pre_event_and_no_model(self):
        flags = command_flags(make_request("otsu", before="pre.tif"))
        assert flags == {"--method": "otsu", **COMMON_FLAGS, "--before": "pre.tif"}

    def test_ensemble_passes_both(self):
        flags = command_flags(make_request("ensemble", before="pre.tif"))
        assert flags == {
            "--method": "ensemble",
            **COMMON_FLAGS,
            "--before": "pre.tif",
            **MODEL_FLAGS,
        }

    def test_request_is_immutable(self):
        with pytest.raises(Exception):
            make_request().dem = "other.tif"


class TestNewResultPath:
    def test_each_run_gets_its_own_file(self, tmp_path):
        # Arrange -- project layers from earlier runs keep pointing at theirs.
        method = detection.method_by_key("otsu")

        # Act
        first = detection.new_result_path(method, str(tmp_path))
        second = detection.new_result_path(method, str(tmp_path))

        # Assert
        assert first != second
        assert os.path.dirname(first) == str(tmp_path)

    def test_named_after_the_method(self, tmp_path):
        path = detection.new_result_path(detection.method_by_key("cnn"), str(tmp_path))
        name = os.path.basename(path)
        assert name.startswith("landslide_cnn_") and name.endswith(".tif")


class TestDetectionEnvironment:
    def test_strips_qgis_python_variables(self):
        # Arrange
        environ = {"PYTHONHOME": "x", "PYTHONPATH": "y", "PATH": "/usr/bin"}

        # Act
        env = detection.detection_environment(environ, platform="darwin")

        # Assert
        assert env == {"PATH": "/usr/bin"}
        assert "PYTHONHOME" in environ  # caller's mapping untouched

    def test_windows_prepends_qgis_bin(self, tmp_path):
        # Arrange: sys.prefix is <root>/apps/Python312, bin is <root>/bin.
        prefix = tmp_path / "apps" / "Python312"
        prefix.mkdir(parents=True)
        (tmp_path / "bin").mkdir()

        # Act
        env = detection.detection_environment(
            {"PATH": "C:\\Windows"}, platform="win32", prefix=str(prefix)
        )

        # Assert
        assert env["PATH"].startswith(str(tmp_path / "bin") + os.pathsep)


class TestParseWorkerResult:
    def test_reads_the_last_line(self):
        stdout = "loading\nworking\n" + json.dumps({"status": "success"}) + "\n"
        assert detection.parse_worker_result(stdout) == {"status": "success"}

    def test_non_json_tail_raises(self):
        with pytest.raises(json.JSONDecodeError):
            detection.parse_worker_result("Traceback ...\nBoom")

    def test_stage_lines_before_the_result_are_ignored(self):
        stdout = (
            "STAGE: Reading the post-event image\n"
            + json.dumps({"status": "success"})
            + "\n"
        )
        assert detection.parse_worker_result(stdout) == {"status": "success"}


class TestStageFromLine:
    def test_reads_the_stage_a_worker_reports(self):
        # Act
        stage = detection.stage_from_line("STAGE: Reading the post-event image")

        # Assert
        assert stage == "Reading the post-event image"

    def test_ignores_surrounding_whitespace_and_carriage_returns(self):
        assert detection.stage_from_line("STAGE:   Running the CNN \r") == (
            "Running the CNN"
        )

    @pytest.mark.parametrize(
        "line", ["", '{"status": "success"}', "Traceback ...", "STAGE:", "STAGE:  "]
    )
    def test_other_lines_are_not_stages(self, line):
        assert detection.stage_from_line(line) is None

    def test_prefix_matches_the_one_the_worker_prints(self):
        # The worker runs in its own virtualenv and cannot import the plugin.
        with open(paths.LANDSLIDE_WORKER_SCRIPT, encoding="utf-8") as f:
            source = f.read()
        assert f'STAGE_PREFIX = "{detection.STAGE_PREFIX}"' in source


class TestElapsedText:
    @pytest.mark.parametrize(
        "seconds, text",
        [(0, "0:00"), (9, "0:09"), (75, "1:15"), (3599, "59:59"), (3725, "1:02:05")],
    )
    def test_minutes_and_seconds_then_hours(self, seconds, text):
        assert detection.elapsed_text(seconds) == text

    def test_negative_time_reads_as_zero(self):
        assert detection.elapsed_text(-3) == "0:00"
