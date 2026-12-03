"""Detection runs off the GUI thread, with a progress panel over the map.

The worker used to run through a blocking subprocess.run, freezing QGIS for
the whole detection. Needs QGIS (skipped otherwise).
"""

import importlib
import os
import sys
import textwrap
import time
import types

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("qgis.core", reason="needs QGIS")

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt import QtCore, QtWidgets  # noqa: E402

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_pkg = types.ModuleType("mlprep_plugin")
_pkg.__path__ = [PLUGIN_DIR]
sys.modules.setdefault("mlprep_plugin", _pkg)

tab_module = importlib.import_module("mlprep_plugin.landslide.tab")
run_module = importlib.import_module("mlprep_plugin.landslide.detection_run")
overlay_module = importlib.import_module("mlprep_plugin.landslide.progress_overlay")
detection = importlib.import_module("mlprep_plugin.landslide.detection")
roi_module = importlib.import_module("mlprep_plugin.common.roi")

WAIT_SECONDS = 15
SUCCESS_JSON = '{"status": "success", "output_mask": "", "warnings": []}'


def worker_script(body):
    """argv running `body` as a stand-in for landslide_worker.py."""
    return [sys.executable, "-c", textwrap.dedent(body)]


SUCCEEDING_WORKER = worker_script(
    f"""
    print("STAGE: Loading the region of interest", flush=True)
    print("STAGE: Running the CNN", flush=True)
    print({SUCCESS_JSON!r}, flush=True)
    """
)
FAILING_WORKER = worker_script(
    """
    import sys
    sys.stderr.write("rasterio exploded")
    sys.exit(3)
    """
)
SLOW_WORKER = worker_script(
    """
    import time
    print("STAGE: Running the CNN", flush=True)
    time.sleep(60)
    """
)


@pytest.fixture(scope="module")
def qgis_app():
    app = QgsApplication.instance() or QgsApplication([], True)
    QgsApplication.initQgis()
    return app


def wait_until(condition, seconds=WAIT_SECONDS):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for the condition")
        QtCore.QCoreApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)


class Recorder:
    """Every signal a DetectionRun emits, in order."""

    def __init__(self, run):
        self.events = []
        run.stage.connect(lambda text: self.events.append(("stage", text)))
        run.succeeded.connect(lambda out: self.events.append(("succeeded", out)))
        run.failed.connect(lambda why: self.events.append(("failed", why)))
        run.cancelled.connect(lambda: self.events.append(("cancelled", None)))

    @property
    def outcome(self):
        done = [e for e in self.events if e[0] != "stage"]
        return done[0] if done else None


def start_run(command):
    run = run_module.DetectionRun(command, dict(os.environ))
    recorder = Recorder(run)
    run.start()
    return run, recorder


class TestDetectionRun:
    def test_reports_each_stage_then_the_worker_output(self, qgis_app):
        # Act
        run, recorder = start_run(SUCCEEDING_WORKER)
        wait_until(lambda: recorder.outcome is not None)

        # Assert
        assert recorder.events[:2] == [
            ("stage", "Loading the region of interest"),
            ("stage", "Running the CNN"),
        ]
        kind, stdout = recorder.outcome
        assert kind == "succeeded"
        assert detection.parse_worker_result(stdout)["status"] == "success"
        assert not run.is_running

    def test_start_returns_while_the_worker_is_still_running(self, qgis_app):
        # Act
        started = time.monotonic()
        run, recorder = start_run(SLOW_WORKER)
        returned_after = time.monotonic() - started

        # Assert
        assert returned_after < 5
        wait_until(lambda: ("stage", "Running the CNN") in recorder.events)
        assert run.is_running
        run.cancel()
        wait_until(lambda: recorder.outcome is not None)

    def test_a_crashed_worker_fails_with_its_error_output(self, qgis_app):
        # Act
        _run, recorder = start_run(FAILING_WORKER)
        wait_until(lambda: recorder.outcome is not None)

        # Assert
        kind, why = recorder.outcome
        assert kind == "failed"
        assert "rasterio exploded" in why

    def test_cancel_stops_the_worker_and_is_not_a_failure(self, qgis_app):
        # Arrange
        run, recorder = start_run(SLOW_WORKER)
        wait_until(lambda: ("stage", "Running the CNN") in recorder.events)

        # Act
        run.cancel()
        wait_until(lambda: recorder.outcome is not None)

        # Assert
        assert recorder.outcome == ("cancelled", None)
        assert not run.is_running

    def test_a_missing_python_fails_to_start(self, qgis_app, tmp_path):
        # Act
        _run, recorder = start_run([str(tmp_path / "no-python"), "-c", "pass"])
        wait_until(lambda: recorder.outcome is not None)

        # Assert
        kind, why = recorder.outcome
        assert kind == "failed"
        assert "could not start" in why.lower()

    def test_stop_ends_the_worker_without_signals(self, qgis_app):
        # Arrange
        run, recorder = start_run(SLOW_WORKER)
        wait_until(lambda: ("stage", "Running the CNN") in recorder.events)

        # Act
        run.stop()
        QtCore.QCoreApplication.processEvents()

        # Assert
        assert not run.is_running
        assert recorder.outcome is None


@pytest.fixture
def covered(qgis_app):
    widget = QtWidgets.QWidget()
    widget.resize(600, 400)
    widget.show()
    yield widget
    widget.deleteLater()


class TestProgressOverlay:
    def test_hidden_until_started(self, covered):
        overlay = overlay_module.ProgressOverlay(covered)
        assert not overlay.isVisible()

    def test_covers_the_widget_and_follows_its_size(self, covered):
        # Arrange
        overlay = overlay_module.ProgressOverlay(covered)
        overlay.start("Ensemble (Otsu + CNN)")

        # Act
        covered.resize(800, 500)
        QtCore.QCoreApplication.processEvents()

        # Assert
        assert overlay.isVisible()
        assert overlay.geometry() == covered.rect()

    def test_shows_the_method_stage_and_elapsed_time(self, covered):
        # Arrange
        overlay = overlay_module.ProgressOverlay(covered)

        # Act
        overlay.start("CNN Deep Learning Only")
        overlay.set_stage("Running the CNN")

        # Assert
        assert overlay.method_text() == "CNN Deep Learning Only"
        assert overlay.stage_text() == "Running the CNN"
        assert overlay.elapsed_text() == "Elapsed 0:00"

    def test_cancel_button_requests_cancellation_once(self, covered):
        # Arrange
        overlay = overlay_module.ProgressOverlay(covered)
        requests = []
        overlay.cancelRequested.connect(lambda: requests.append(True))
        overlay.start("Otsu's Method Only")

        # Act
        overlay.cancel_button.click()
        overlay.cancel_button.click()

        # Assert
        assert requests == [True]
        assert not overlay.cancel_button.isEnabled()

    def test_restarting_resets_the_panel(self, covered):
        # Arrange
        overlay = overlay_module.ProgressOverlay(covered)
        overlay.start("Otsu's Method Only")
        overlay.set_stage("Running Otsu change detection")
        overlay.cancel_button.click()
        overlay.stop()

        # Act
        overlay.start("Otsu's Method Only")

        # Assert
        assert overlay.cancel_button.isEnabled()
        assert overlay.stage_text() == overlay_module.STARTING_STAGE

    def test_stop_hides_it(self, covered):
        overlay = overlay_module.ProgressOverlay(covered)
        overlay.start("Otsu's Method Only")
        overlay.stop()
        assert not overlay.isVisible()


class FakeMessageBox:
    """Records dialogs instead of opening modal ones."""

    shown = []

    @classmethod
    def _record(cls, kind):
        def show(_parent, title, text, *args, **kwargs):
            cls.shown.append((kind, title, text))

        return show


for _kind in ("information", "warning", "critical"):
    setattr(FakeMessageBox, _kind, staticmethod(FakeMessageBox._record(_kind)))


@pytest.fixture
def tab(qgis_app, tmp_path, monkeypatch):
    """The tab with a stand-in worker, a valid request and no modal dialogs."""
    FakeMessageBox.shown = []
    monkeypatch.setattr(tab_module, "QMessageBox", FakeMessageBox)
    monkeypatch.setattr(tab_module, "detection_environment", lambda: dict(os.environ))
    tabs = QtWidgets.QTabWidget()
    landslide = tab_module.LandslideTab(
        tabs, roi_module.admin_boundaries(str(tmp_path))
    )
    request = detection.DetectionRequest(
        method=detection.method_by_key(detection.OTSU),
        dem="dem.tif",
        before="pre.tif",
        after="post.tif",
        lulc="None",
        roi_path="roi.shp",
        filter_col="ADM3_PCODE",
        filter_val="PH0000",
    )
    monkeypatch.setattr(landslide, "_build_request", lambda: request)
    tabs.addTab(landslide.widget, "Landslide Detection")
    tabs.resize(1366, 700)
    tabs.show()
    yield landslide
    landslide.shutdown()
    tabs.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def use_worker(monkeypatch, command):
    monkeypatch.setattr(
        tab_module, "build_detection_command", lambda *_args: list(command)
    )


class TestTabWhileDetecting:
    def test_detect_returns_at_once_and_shows_progress(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, SLOW_WORKER)

        # Act
        started = time.monotonic()
        tab.run_detection()
        returned_after = time.monotonic() - started

        # Assert
        assert returned_after < 5
        assert tab.is_detecting
        assert tab.progress.isVisible()
        assert tab.progress.method_text() == "Otsu's Method Only"
        assert not tab.ui.Button_Detect.isEnabled()
        assert not tab.ui.Button_Save.isEnabled()
        wait_until(lambda: tab.progress.stage_text() == "Running the CNN")

    def test_the_rest_of_the_tab_stays_usable(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, SLOW_WORKER)

        # Act
        tab.run_detection()

        # Assert
        assert tab.ui.ComboBox_Method.isEnabled()
        assert tab.ui.PushButton_DEM.isEnabled()

    def test_success_hides_progress_and_reports_completion(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, SUCCEEDING_WORKER)

        # Act
        tab.run_detection()
        wait_until(lambda: not tab.is_detecting)

        # Assert
        assert not tab.progress.isVisible()
        assert tab.ui.Button_Detect.isEnabled()
        assert tab.ui.Button_Save.isEnabled()
        assert FakeMessageBox.shown[0][:2] == ("information", "Success")

    def test_failure_hides_progress_and_shows_the_error(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, FAILING_WORKER)

        # Act
        tab.run_detection()
        wait_until(lambda: not tab.is_detecting)

        # Assert
        assert not tab.progress.isVisible()
        kind, _title, text = FakeMessageBox.shown[0]
        assert kind == "critical"
        assert "rasterio exploded" in text

    def test_cancel_stops_quietly(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, SLOW_WORKER)
        tab.run_detection()
        wait_until(lambda: tab.progress.stage_text() == "Running the CNN")

        # Act
        tab.progress.cancel_button.click()
        wait_until(lambda: not tab.is_detecting)

        # Assert
        assert not tab.progress.isVisible()
        assert tab.ui.Button_Detect.isEnabled()
        assert FakeMessageBox.shown == []

    def test_a_second_detect_while_running_is_ignored(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, SLOW_WORKER)
        tab.run_detection()
        first_run = tab._run

        # Act
        tab.run_detection()

        # Assert
        assert tab._run is first_run

    def test_shutdown_stops_a_running_detection(self, tab, monkeypatch):
        # Arrange
        use_worker(monkeypatch, SLOW_WORKER)
        tab.run_detection()

        # Act
        tab.shutdown()

        # Assert
        assert not tab.is_detecting
        assert not tab.progress.isVisible()
