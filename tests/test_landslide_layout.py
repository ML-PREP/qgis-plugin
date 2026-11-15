"""The Landslide tab must fit every common screen size, and its result map
must draw the detected mask over a satellite basemap.

The inputs column used to need 791 px but get at most 699, so it was clipped at
every size; the previews were squeezed to 47 px tall; and on a 1024 px screen
the result map was 236 px wide. Needs QGIS (skipped otherwise).
"""

import importlib
import os
import sys
import types

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("qgis.core", reason="needs QGIS")

from qgis.core import (  # noqa: E402
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsPalettedRasterRenderer,
    QgsProject,
)
from qgis.PyQt import QtCore, QtWidgets  # noqa: E402
from qgis.PyQt.QtXml import QDomDocument  # noqa: E402

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_pkg = types.ModuleType("mlprep_plugin")
_pkg.__path__ = [PLUGIN_DIR]
sys.modules.setdefault("mlprep_plugin", _pkg)

tab_module = importlib.import_module("mlprep_plugin.landslide.tab")
form_module = importlib.import_module("mlprep_plugin.landslide_mainwindow")
result_map_module = importlib.import_module("mlprep_plugin.landslide.result_map")
roi_module = importlib.import_module("mlprep_plugin.common.roi")
columns_module = importlib.import_module("mlprep_plugin.common.responsive_columns")

# Window sizes the plugin opens maximized into, minus the OS chrome.
SCREEN_SIZES = [(800, 600), (1024, 640), (1366, 700), (1920, 1000)]
WIDE_SIZES = [(1024, 640), (1366, 700), (1920, 1000)]
LONG_ROI_NAME = (
    "Municipality of a Very Long Name, Province of an Even Longer Name, "
    "Region XII (SOCCSKSARGEN)"
)
PREVIEWS = ("Pre_Event", "Post_Event", "DEM_2", "Slope", "ROI")


@pytest.fixture(scope="module")
def qgis_app():
    app = QgsApplication.instance() or QgsApplication([], True)
    QgsApplication.initQgis()
    return app


@pytest.fixture
def tab(qgis_app, tmp_path):
    """The tab as the plugin hosts it, with a worst-case region name."""
    tabs = QtWidgets.QTabWidget()
    landslide = tab_module.LandslideTab(
        tabs, roi_module.admin_boundaries(str(tmp_path))
    )
    landslide.ui.ComboBox_ROI_Name.addItem(LONG_ROI_NAME)
    tabs.addTab(landslide.widget, "Landslide Detection")
    yield landslide, tabs
    # Delete the map canvas now, while the QGIS application still exists; left
    # to interpreter shutdown it outlives the application and crashes.
    tabs.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def show_at(app, tabs, size):
    tabs.resize(*size)
    tabs.show()
    app.processEvents()


def top_left(widget, ancestor):
    return widget.mapTo(ancestor, widget.rect().topLeft())


class TestNoHorizontalScroll:
    @pytest.mark.parametrize("size", SCREEN_SIZES)
    def test_inputs_are_never_clipped(self, qgis_app, tab, size):
        # Arrange
        landslide, tabs = tab
        ui = landslide.ui

        # Act
        show_at(qgis_app, tabs, size)

        # Assert
        needed = ui.scrollAreaWidgetContents_5.minimumSizeHint().width()
        assert needed <= ui.scrollArea.viewport().width()
        assert not ui.scrollArea.horizontalScrollBar().isVisible()

    def test_long_region_names_do_not_widen_the_inputs(self, tab):
        # Arrange
        landslide, _ = tab

        # Act
        width = landslide.ui.scrollAreaWidgetContents_5.minimumSizeHint().width()

        # Assert -- fits beside a usable map on a 1024 px screen.
        assert width < 520

    def test_long_region_names_keep_the_unit_and_its_municipality(self, tab):
        # Labels read "Unit, Municipality, Province"; the start tells
        # same-named units apart, so any elision must come off the end.
        view = tab[0].ui.ComboBox_ROI_Name.view()
        assert view.textElideMode() == QtCore.Qt.ElideRight

    def test_full_region_name_is_available_as_a_tooltip(self, tab):
        # Arrange
        combo = tab[0].ui.ComboBox_ROI_Name

        # Act
        combo.setCurrentIndex(combo.findText(LONG_ROI_NAME))

        # Assert
        assert combo.toolTip() == LONG_ROI_NAME


class TestReflow:
    @pytest.mark.parametrize("size", WIDE_SIZES)
    def test_map_beside_inputs_when_both_fit(self, qgis_app, tab, size):
        # Arrange
        landslide, tabs = tab
        ui = landslide.ui

        # Act
        show_at(qgis_app, tabs, size)

        # Assert
        assert ui.Split_Main.mode == columns_module.MODE_WIDE
        assert top_left(ui.Widget_Map_Area, tabs).x() < top_left(ui.scrollArea, tabs).x()
        assert ui.MapCanvas_Result.width() >= form_module.MAP_MIN_WIDTH - 40

    def test_map_above_inputs_on_a_narrow_screen(self, qgis_app, tab):
        # Arrange
        landslide, tabs = tab
        ui = landslide.ui

        # Act
        show_at(qgis_app, tabs, (800, 600))

        # Assert
        assert ui.Split_Main.mode == columns_module.MODE_STACKED
        assert top_left(ui.Widget_Map_Area, tabs).y() < top_left(ui.scrollArea, tabs).y()
        assert ui.Widget_Map_Area.width() == ui.scrollArea.width()

    def test_stacks_again_when_the_window_narrows(self, qgis_app, tab):
        # Arrange -- side by side must not pin the window's minimum width.
        landslide, tabs = tab
        show_at(qgis_app, tabs, (1920, 1000))

        # Act
        show_at(qgis_app, tabs, (800, 600))

        # Assert
        assert landslide.ui.Split_Main.mode == columns_module.MODE_STACKED

    def test_side_by_side_again_when_the_window_widens(self, qgis_app, tab):
        # Arrange
        landslide, tabs = tab
        show_at(qgis_app, tabs, (800, 600))

        # Act
        show_at(qgis_app, tabs, (1366, 700))

        # Assert
        assert landslide.ui.Split_Main.mode == columns_module.MODE_WIDE


class TestPreviews:
    @pytest.mark.parametrize("size", SCREEN_SIZES)
    def test_previews_are_never_squashed(self, qgis_app, tab, size):
        # Arrange
        landslide, tabs = tab
        ui = landslide.ui

        # Act
        show_at(qgis_app, tabs, size)

        # Assert
        heights = {
            name: getattr(ui, f"GraphicsView_{name}").height()
            for name in PREVIEWS
            if getattr(ui, f"GraphicsView_{name}").isVisible()
        }
        assert heights
        assert min(heights.values()) >= form_module.PREVIEW_MIN_HEIGHT


    @pytest.mark.parametrize("size", SCREEN_SIZES)
    def test_preview_frames_hold_their_pictures(self, qgis_app, tab, size):
        # Arrange -- a fixed group height once squeezed each frame to 109 px
        # around a 160 px picture, which then overlapped the frame.
        landslide, tabs = tab
        ui = landslide.ui

        # Act
        show_at(qgis_app, tabs, size)

        # Assert
        squeezed = [
            name
            for name in PREVIEWS
            if getattr(ui, f"GroupBox_{name}").isVisible()
            and getattr(ui, f"GroupBox_{name}").height()
            < getattr(ui, f"GroupBox_{name}").minimumSizeHint().height()
        ]
        assert squeezed == []

    def test_previews_refit_when_the_panels_resize(self, qgis_app, tab):
        # Arrange -- a picked file is fitted once, at the size it had then.
        landslide, tabs = tab
        view = landslide.ui.GraphicsView_DEM_2
        show_at(qgis_app, tabs, (800, 600))
        scene = QtWidgets.QGraphicsScene()
        item = scene.addRect(0, 0, 100, 100)
        view.setScene(scene)
        view.fitInView(item, 1)  # Qt.KeepAspectRatio

        # Act
        show_at(qgis_app, tabs, (1920, 1000))

        # Assert -- drawn exactly as a fresh fit at the new size would be.
        def drawn():
            return view.mapFromScene(item.sceneBoundingRect()).boundingRect()

        after_resize = drawn()
        view.fitInView(item, 1)
        assert after_resize == drawn()


def write_mask(path):
    """A 20 x 20 EPSG:32651 GeoTIFF with landslide cells in one corner."""
    from osgeo import gdal, osr

    gdal.UseExceptions()
    dataset = gdal.GetDriverByName("GTiff").Create(str(path), 20, 20, 1, gdal.GDT_Byte)
    dataset.SetGeoTransform((500000, 10, 0, 800000, 0, -10))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32651)
    dataset.SetProjection(srs.ExportToWkt())
    band = dataset.GetRasterBand(1)
    band.SetNoDataValue(0)
    data = band.ReadAsArray()
    data[:5, :5] = 1
    band.WriteArray(data)
    dataset = None
    return str(path)


class TestResultMap:
    def test_satellite_basemap_before_any_result(self, tab):
        # Arrange
        canvas = tab[0].ui.MapCanvas_Result

        # Act
        layers = canvas.layers()

        # Assert
        assert len(layers) == 1
        basemap = layers[0]
        assert basemap.isValid()
        assert basemap.providerType() == "wms"
        assert "type=xyz" in basemap.source()
        assert "World_Imagery" in basemap.source()

    def test_basemap_attribution_is_shown(self, tab):
        label = tab[0].ui.Label_Basemap_Attribution
        assert "Esri" in label.text()

    def test_mask_is_drawn_over_the_basemap_and_zoomed_to(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result
        mask = write_mask(tmp_path / "mask.tif")

        # Act
        shown = landslide.result_map.show_mask(mask)

        # Assert
        assert shown
        result, basemap = canvas.layers()
        assert result.source() == mask
        assert "World_Imagery" in basemap.source()
        to_canvas = QgsCoordinateTransform(
            result.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance()
        )
        assert canvas.extent().contains(to_canvas.transformBoundingBox(result.extent()))

    def test_only_landslide_cells_are_coloured(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab

        # Act
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))

        # Assert
        renderer = landslide.ui.MapCanvas_Result.layers()[0].renderer()
        assert isinstance(renderer, QgsPalettedRasterRenderer)
        assert [c.value for c in renderer.classes()] == [1]
        assert renderer.classes()[0].color.name() == result_map_module.LANDSLIDE_COLOR

    def test_unreadable_result_leaves_the_basemap(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab

        # Act
        shown = landslide.result_map.show_mask(str(tmp_path / "missing.tif"))

        # Assert
        assert not shown
        assert len(landslide.ui.MapCanvas_Result.layers()) == 1

    def test_opening_a_project_does_not_move_the_map(self, tab, tmp_path):
        # Arrange -- every QgsMapCanvas reads its CRS and extent from a project
        # as it loads; a UTM project would blur the tiles and lose the mask.
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))
        extent = canvas.extent()
        canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32651"))

        # Act
        QgsProject.instance().readProject.emit(QDomDocument())

        # Assert
        assert canvas.mapSettings().destinationCrs().authid() == "EPSG:3857"
        assert canvas.extent() == extent

    def test_clear_releases_the_result_file(self, tab, tmp_path):
        # Arrange -- the next DETECT overwrites the same temporary file.
        landslide, _ = tab
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))

        # Act
        landslide.result_map.clear()

        # Assert
        assert len(landslide.ui.MapCanvas_Result.layers()) == 1
