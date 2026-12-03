"""Picking an input file or typing in the ROI search never freezes the tab.

File previews used to be opened, rendered (and, for a DEM, turned into a slope
raster) on the GUI thread, and the search box filtered every admin unit on
each keystroke. Needs QGIS (skipped otherwise).
"""

import importlib
import os
import sys
import threading
import time
import types

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("qgis.core", reason="needs QGIS")

from qgis.core import QgsApplication  # noqa: E402
from qgis.PyQt import QtCore, QtWidgets  # noqa: E402
from qgis.PyQt.QtTest import QTest  # noqa: E402

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_pkg = types.ModuleType("mlprep_plugin")
_pkg.__path__ = [PLUGIN_DIR]
sys.modules.setdefault("mlprep_plugin", _pkg)

preview = importlib.import_module("mlprep_plugin.common.preview")
roi_selector = importlib.import_module("mlprep_plugin.common.roi_selector")
tab_module = importlib.import_module("mlprep_plugin.landslide.tab")
roi_module = importlib.import_module("mlprep_plugin.common.roi")

WAIT_SECONDS = 15
DEM_SIZE = 32
UNITS = (
    ("PH001", "Alamada", "Cotabato"),
    ("PH002", "Makilala", "Cotabato"),
    ("PH003", "Banisilan", "Cotabato"),
)


@pytest.fixture(scope="module")
def qgis_app():
    app = QgsApplication.instance() or QgsApplication([], True)
    QgsApplication.initQgis()
    return app


def wait_until(app, condition, seconds=WAIT_SECONDS):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        app.processEvents(QtCore.QEventLoop.AllEvents, 50)


def write_dem(path):
    """A 32 x 32 EPSG:32651 GeoTIFF sloping down to the east."""
    from osgeo import gdal, osr

    gdal.UseExceptions()
    dataset = gdal.GetDriverByName("GTiff").Create(
        str(path), DEM_SIZE, DEM_SIZE, 1, gdal.GDT_Float32
    )
    dataset.SetGeoTransform((500000, 30, 0, 800000, 0, -30))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32651)
    dataset.SetProjection(srs.ExportToWkt())
    band = dataset.GetRasterBand(1)
    data = band.ReadAsArray()
    for column in range(DEM_SIZE):
        data[:, column] = 1000 - column * 10
    band.WriteArray(data)
    dataset = None
    return str(path)


def write_units(path):
    """Municipality boundaries with the columns roi_data/'s adm3 file has."""
    from osgeo import ogr, osr

    ogr.UseExceptions()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    source = ogr.GetDriverByName("ESRI Shapefile").CreateDataSource(str(path))
    layer = source.CreateLayer("units", srs, ogr.wkbPolygon)
    for column in ("ADM3_PCODE", "ADM3_EN", "ADM2_EN"):
        layer.CreateField(ogr.FieldDefn(column, ogr.OFTString))
    for offset, (pcode, name, province) in enumerate(UNITS):
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField("ADM3_PCODE", pcode)
        feature.SetField("ADM3_EN", name)
        feature.SetField("ADM2_EN", province)
        x = 124 + offset
        feature.SetGeometry(
            ogr.CreateGeometryFromWkt(
                f"POLYGON (({x} 7, {x + 1} 7, {x + 1} 8, {x} 8, {x} 7))"
            )
        )
        layer.CreateFeature(feature)
    source = None
    return str(path)


def is_placeholder(view):
    return bool(view.scene() and view.scene().property(preview.PLACEHOLDER_PROPERTY))


def has_picture(view):
    scene = view.scene()
    return bool(
        scene
        and any(isinstance(i, QtWidgets.QGraphicsPixmapItem) for i in scene.items())
    )


def placeholder_text(view):
    texts = [
        item.text()
        for item in view.scene().items()
        if isinstance(item, QtWidgets.QGraphicsSimpleTextItem)
    ]
    return texts[0] if texts else ""


@pytest.fixture
def view(qgis_app):
    view = QtWidgets.QGraphicsView()
    view.resize(200, 160)
    yield view
    view.deleteLater()


class TestPreviewLoader:
    def test_load_returns_before_the_picture_is_drawn(self, qgis_app, view, tmp_path):
        # Arrange
        loader = preview.PreviewLoader(view, is_raster=True)

        # Act
        loader.load(write_dem(tmp_path / "dem.tif"))

        # Assert -- a loading notice now, the picture once the task is done.
        assert is_placeholder(view)
        assert placeholder_text(view) == preview.LOADING_TEXT
        wait_until(qgis_app, lambda: has_picture(view))
        assert not is_placeholder(view)

    def test_unreadable_file_says_so_in_the_preview(self, qgis_app, view, tmp_path):
        # Arrange
        loader = preview.PreviewLoader(view, is_raster=True)
        broken = tmp_path / "broken.tif"
        broken.write_text("not a raster")

        # Act
        loader.load(str(broken))

        # Assert
        wait_until(qgis_app, lambda: placeholder_text(view) == preview.FAILED_TEXT)
        assert "broken.tif" in view.toolTip()

    def test_a_newer_pick_is_never_replaced_by_an_older_one(
        self, qgis_app, view, tmp_path
    ):
        # Arrange
        loader = preview.PreviewLoader(view, is_raster=True)
        broken = tmp_path / "broken.tif"
        broken.write_text("not a raster")

        # Act -- the valid file is picked first, then replaced at once.
        loader.load(write_dem(tmp_path / "dem.tif"))
        loader.load(str(broken))
        wait_until(qgis_app, lambda: not loader.is_loading)
        # Let anything the first task still had queued arrive.
        QTest.qWait(200)

        # Assert
        assert placeholder_text(view) == preview.FAILED_TEXT

    def test_derived_preview_is_computed_off_the_gui_thread(
        self, qgis_app, view, tmp_path
    ):
        # Arrange
        threads = []

        def derive(path):
            threads.append(threading.current_thread())
            return path

        loader = preview.PreviewLoader(view, is_raster=True, derive=derive)

        # Act
        loader.load(write_dem(tmp_path / "dem.tif"))
        wait_until(qgis_app, lambda: has_picture(view))

        # Assert
        assert threads and threads[0] is not threading.main_thread()

    def test_slope_raster_is_written(self, qgis_app, tmp_path):
        # Act
        slope = preview.slope_raster(write_dem(tmp_path / "dem.tif"))

        # Assert
        assert os.path.exists(slope)


@pytest.fixture
def tab(qgis_app, tmp_path):
    tabs = QtWidgets.QTabWidget()
    landslide = tab_module.LandslideTab(
        tabs, roi_module.admin_boundaries(str(tmp_path))
    )
    tabs.addTab(landslide.widget, "Landslide Detection")
    tabs.resize(1366, 700)
    tabs.show()
    yield landslide
    landslide.shutdown()
    tabs.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


class TestFileInputs:
    def test_picking_a_dem_previews_it_and_its_slope_in_the_background(
        self, qgis_app, tab, tmp_path, monkeypatch
    ):
        # Arrange
        dem = write_dem(tmp_path / "dem.tif")
        monkeypatch.setattr(tab, "_open_file", lambda *_: dem)
        ui = tab.ui

        # Act
        ui.PushButton_DEM.click()

        # Assert -- the path is in, the pictures still on their way.
        assert ui.PTE_DEM.toPlainText() == dem
        assert is_placeholder(ui.GraphicsView_DEM_2)
        assert is_placeholder(ui.GraphicsView_Slope)
        wait_until(
            qgis_app,
            lambda: has_picture(ui.GraphicsView_DEM_2)
            and has_picture(ui.GraphicsView_Slope),
        )

    def test_picking_a_lulc_file_previews_it_in_the_background(
        self, qgis_app, tab, tmp_path, monkeypatch
    ):
        # Arrange
        lulc = write_units(tmp_path / "lulc.shp")
        monkeypatch.setattr(tab, "_open_file", lambda *_: lulc)
        ui = tab.ui

        # Act
        ui.PushButton_ROI.click()

        # Assert
        assert is_placeholder(ui.GraphicsView_ROI)
        wait_until(qgis_app, lambda: has_picture(ui.GraphicsView_ROI))


@pytest.fixture
def selector(qgis_app, tmp_path):
    host = QtWidgets.QWidget()
    layout = QtWidgets.QVBoxLayout(host)
    config = {
        "Municipality": {
            "path": write_units(tmp_path / "adm3.shp"),
            "col": "ADM3_EN",
            "pcode": "ADM3_PCODE",
            "parents": ("ADM2_EN",),
        }
    }
    ui = types.SimpleNamespace()
    roi = roi_selector.RoiSelector(ui, config, layout, 0)
    host.show()
    wait_until(qgis_app, lambda: roi.is_search_ready)
    yield roi, ui
    host.deleteLater()


def suggestions(roi):
    return roi.completer.model().stringList()


class TestRoiSearch:
    def test_typing_waits_for_a_pause_before_searching(self, qgis_app, selector):
        # Arrange
        roi, ui = selector

        # Act
        QTest.keyClicks(ui.LineEdit_Search, "Maki")

        # Assert -- nothing searched per keystroke; one search after the pause.
        assert suggestions(roi) == []
        wait_until(qgis_app, lambda: suggestions(roi) == ["Makilala, Cotabato"])

    def test_choosing_a_suggestion_selects_that_unit(self, qgis_app, selector):
        # Arrange
        roi, ui = selector
        QTest.keyClicks(ui.LineEdit_Search, "Bani")
        wait_until(qgis_app, lambda: suggestions(roi) != [])

        # Act
        roi.completer.activated[str].emit("Banisilan, Cotabato")

        # Assert
        assert roi.choice.pcode == "PH003"
        assert ui.LineEdit_Search.text() == "Banisilan, Cotabato"

    def test_search_index_is_read_off_the_gui_thread(
        self, qgis_app, tmp_path, monkeypatch
    ):
        # Arrange
        threads = []
        build = roi_selector.read_search_index

        def recording(config):
            threads.append(threading.current_thread())
            return build(config)

        monkeypatch.setattr(roi_selector, "read_search_index", recording)
        host = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(host)
        config = {
            "Municipality": {
                "path": write_units(tmp_path / "adm3_thread.shp"),
                "col": "ADM3_EN",
                "pcode": "ADM3_PCODE",
                "parents": ("ADM2_EN",),
            }
        }

        # Act
        roi = roi_selector.RoiSelector(types.SimpleNamespace(), config, layout, 0)
        wait_until(qgis_app, lambda: roi.is_search_ready)

        # Assert
        assert threads and threads[0] is not threading.main_thread()
        host.deleteLater()
