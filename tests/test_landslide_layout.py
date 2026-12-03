"""The Landslide tab must fit every common screen size, and its result map
must show nothing until there is a result, then draw the mask over satellite
imagery clipped to the result's boundary.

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
    QgsBilinearRasterResampler,
    QgsDataSourceUri,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsMapRendererSequentialJob,
    QgsMapSettings,
    QgsPalettedRasterRenderer,
    QgsPointXY,
    QgsProject,
    QgsWkbTypes,
)
from qgis.PyQt import QtCore, QtWidgets  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402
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


MASK_ORIGIN = (500000, 800000)  # EPSG:32651, top-left
MASK_CELL = 10
MASK_SIZE = 20
UNIT_PCODE = "PH0000001"
OTHER_PCODE = "PH0000002"
PCODE_COLUMN = "ADM3_PCODE"
RENDER_ZOOM_OUT = 3
RENDER_SIZE_PX = 600


def write_mask(path):
    """A 20 x 20 EPSG:32651 GeoTIFF with landslide cells in one corner."""
    from osgeo import gdal, osr

    gdal.UseExceptions()
    dataset = gdal.GetDriverByName("GTiff").Create(
        str(path), MASK_SIZE, MASK_SIZE, 1, gdal.GDT_Byte
    )
    x0, y0 = MASK_ORIGIN
    dataset.SetGeoTransform((x0, MASK_CELL, 0, y0, 0, -MASK_CELL))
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


def write_boundary(path, wkt, other_wkt):
    """A two-unit boundary GeoPackage in EPSG:4326, like roi_data/'s files."""
    from osgeo import ogr, osr

    ogr.UseExceptions()
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    source = ogr.GetDriverByName("GPKG").CreateDataSource(str(path))
    layer = source.CreateLayer("units", srs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn(PCODE_COLUMN, ogr.OFTString))
    for pcode, unit_wkt in ((UNIT_PCODE, wkt), (OTHER_PCODE, other_wkt)):
        feature = ogr.Feature(layer.GetLayerDefn())
        feature.SetField(PCODE_COLUMN, pcode)
        feature.SetGeometry(ogr.CreateGeometryFromWkt(unit_wkt))
        layer.CreateFeature(feature)
    source = None
    return str(path)


def utm_to_wgs84_wkt(points):
    to_wgs84 = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:32651"),
        QgsCoordinateReferenceSystem("EPSG:4326"),
        QgsProject.instance(),
    )
    corners = [to_wgs84.transform(QgsPointXY(x, y)) for x, y in points]
    ring = ", ".join(f"{p.x()} {p.y()}" for p in [*corners, corners[0]])
    return f"POLYGON(({ring}))"


def unit_selection(boundary_path):
    choice = roi_module.RoiChoice("Municipality", UNIT_PCODE, "Unit", "Unit")
    return roi_module.RoiSelection(choice, boundary_path, PCODE_COLUMN)


def render(layers, canvas):
    """The canvas's current view of `layers`, drawn without the network."""
    settings = QgsMapSettings(canvas.mapSettings())
    # Zoomed out, so points well outside the result are in view too.
    extent = canvas.extent()
    extent.scale(RENDER_ZOOM_OUT)
    settings.setExtent(extent)
    settings.setOutputSize(QtCore.QSize(RENDER_SIZE_PX, RENDER_SIZE_PX))
    settings.setLayers(layers)
    settings.setBackgroundColor(QColor(0, 0, 0, 0))
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    return job.renderedImage(), settings


def pixel_at(image, settings, x, y):
    """Colour of the image at map point (x, y) in EPSG:32651."""
    to_canvas = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:32651"),
        settings.destinationCrs(),
        QgsProject.instance(),
    )
    point = settings.mapToPixel().transform(to_canvas.transform(QgsPointXY(x, y)))
    return image.pixelColor(int(point.x()), int(point.y()))


# The mask covers x 500000-500200, y 799800-800000; the unit is its west half.
UNIT_CORNERS = [(499900, 799700), (500100, 799700), (500100, 800100), (499900, 800100)]
OTHER_UNIT_CORNERS = [
    (500100, 799700),
    (500300, 799700),
    (500300, 800100),
    (500100, 800100),
]
INSIDE_BOTH = (500050, 799900)
IN_RESULT_OUTSIDE_UNIT = (500150, 799900)
IN_UNIT_OUTSIDE_RESULT = (499950, 799900)


def xyz_param(layer, name):
    uri = QgsDataSourceUri()
    uri.setEncodedUri(layer.source())
    return uri.param(name)


class TestResultMap:
    def test_no_map_before_any_result(self, tab):
        # Arrange
        landslide, _ = tab

        # Act
        layers = landslide.ui.MapCanvas_Result.layers()

        # Assert
        assert layers == []
        assert landslide.ui.Label_Result_Legend.isHidden()
        assert "Google" not in landslide.ui.Label_Basemap_Attribution.text()
        assert "DETECT" in landslide.ui.Label_Basemap_Attribution.text()

    def test_mask_is_drawn_over_the_satellite_and_zoomed_to(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result
        mask = write_mask(tmp_path / "mask.tif")

        # Act
        shown = landslide.result_map.show_mask(mask)

        # Assert
        assert shown
        result, _cover, detail, underlay = canvas.layers()
        assert result.source() == mask
        for basemap in (detail, underlay):
            assert basemap.providerType() == "wms"
            assert "type=xyz" in basemap.source()
            assert "lyrs=s" in xyz_param(basemap, "url")
        to_canvas = QgsCoordinateTransform(
            result.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance()
        )
        assert canvas.extent().contains(to_canvas.transformBoundingBox(result.extent()))

    def test_attribution_and_legend_once_there_is_a_result(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab

        # Act
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))

        # Assert
        assert "Google" in landslide.ui.Label_Basemap_Attribution.text()
        assert not landslide.ui.Label_Result_Legend.isHidden()
        assert "Landslide" in landslide.ui.Label_Result_Legend.text()

    def test_satellite_is_hidden_outside_the_result(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))
        _result, cover, *_basemaps = canvas.layers()
        background = QColor(result_map_module.CANVAS_BACKGROUND)

        # Act
        image, settings = render([cover], canvas)

        # Assert
        assert pixel_at(image, settings, 500100, 799900).alpha() == 0
        assert pixel_at(image, settings, 499950, 799900) == background
        assert pixel_at(image, settings, 500100, 800050) == background

    def test_satellite_is_clipped_to_the_region_within_the_result(
        self, tab, tmp_path
    ):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result
        boundary = write_boundary(
            tmp_path / "units.gpkg",
            utm_to_wgs84_wkt(UNIT_CORNERS),
            utm_to_wgs84_wkt(OTHER_UNIT_CORNERS),
        )
        mask = write_mask(tmp_path / "mask.tif")
        landslide.result_map.show_mask(mask, unit_selection(boundary))
        _result, cover, *_basemaps = canvas.layers()
        background = QColor(result_map_module.CANVAS_BACKGROUND)

        # Act
        image, settings = render([cover], canvas)

        # Assert
        assert pixel_at(image, settings, *INSIDE_BOTH).alpha() == 0
        assert pixel_at(image, settings, *IN_RESULT_OUTSIDE_UNIT) == background
        assert pixel_at(image, settings, *IN_UNIT_OUTSIDE_RESULT) == background

    def test_unknown_region_falls_back_to_the_result_extent(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result
        missing = unit_selection(str(tmp_path / "missing.gpkg"))
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"), missing)
        _result, cover, *_basemaps = canvas.layers()

        # Act
        image, settings = render([cover], canvas)

        # Assert
        assert pixel_at(image, settings, *IN_RESULT_OUTSIDE_UNIT).alpha() == 0

    def test_a_unit_touching_the_result_edge_keeps_its_area(self):
        # Arrange -- a multipart unit with one part inside the extent and one
        # sharing its edge intersects it as a polygon plus a line.
        mixed = QgsGeometry.fromWkt(
            "GEOMETRYCOLLECTION(POLYGON((0 0, 1 0, 1 1, 0 1, 0 0)),"
            " LINESTRING(2 0, 2 1))"
        )

        # Act
        area = result_map_module.polygon_parts(mixed)

        # Assert
        assert area.type() == QgsWkbTypes.PolygonGeometry
        assert area.area() == pytest.approx(1)

    def test_a_unit_with_no_area_in_the_result_has_no_parts(self):
        line = QgsGeometry.fromWkt("LINESTRING(2 0, 2 1)")
        assert result_map_module.polygon_parts(line) is None

    def test_opening_a_project_before_any_result_keeps_the_map_empty(self, tab):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result

        # Act
        QgsProject.instance().readProject.emit(QDomDocument())

        # Assert
        assert canvas.layers() == []
        assert canvas.mapSettings().destinationCrs().authid() == "EPSG:3857"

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

    def test_unreadable_result_shows_no_map(self, tab, tmp_path):
        # Arrange
        landslide, _ = tab

        # Act
        shown = landslide.result_map.show_mask(str(tmp_path / "missing.tif"))

        # Assert
        assert not shown
        assert landslide.ui.MapCanvas_Result.layers() == []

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

    def test_clear_removes_the_map(self, tab, tmp_path):
        # Arrange -- clearing also releases the previous result's file.
        landslide, _ = tab
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))

        # Act
        landslide.result_map.clear()

        # Assert
        assert landslide.ui.MapCanvas_Result.layers() == []
        assert landslide.ui.Label_Result_Legend.isHidden()
        assert "DETECT" in landslide.ui.Label_Basemap_Attribution.text()


class TestSatelliteRendering:
    """Zooming in must never leave the map black while tiles download."""

    def shown(self, tab, tmp_path):
        landslide, _ = tab
        landslide.result_map.show_mask(write_mask(tmp_path / "mask.tif"))
        return landslide.ui.MapCanvas_Result.layers()

    def test_detail_reaches_googles_deepest_real_imagery(self, tab, tmp_path):
        # Act
        _result, _cover, detail, _underlay = self.shown(tab, tmp_path)

        # Assert -- deeper, Google only enlarges z20; QGIS does that locally.
        assert xyz_param(detail, "zmax") == str(result_map_module.DETAIL_MAX_ZOOM)
        assert result_map_module.DETAIL_MAX_ZOOM == 20

    def test_coarse_imagery_lies_under_the_detail(self, tab, tmp_path):
        # Act
        _result, _cover, detail, underlay = self.shown(tab, tmp_path)

        # Assert -- few, quickly cached tiles that show while detail loads.
        assert int(xyz_param(underlay, "zmax")) < int(xyz_param(detail, "zmax"))
        assert xyz_param(underlay, "url") != xyz_param(detail, "url")

    def test_tile_url_survives_the_layer_source(self, tab, tmp_path):
        # Act
        _result, _cover, detail, _underlay = self.shown(tab, tmp_path)

        # Assert -- its & and = must not be read as more source parameters.
        url = xyz_param(detail, "url")
        assert url.endswith("&x={x}&y={y}&z={z}")

    def test_enlarged_imagery_is_smoothed_and_the_mask_is_not(self, tab, tmp_path):
        # Act
        result, _cover, detail, underlay = self.shown(tab, tmp_path)

        # Assert
        for basemap in (detail, underlay):
            resampler = basemap.resampleFilter().zoomedInResampler()
            assert isinstance(resampler, QgsBilinearRasterResampler)
        assert result.resampleFilter().zoomedInResampler() is None

    def test_canvas_caches_renders_in_parallel_and_prerenders_neighbours(
        self, tab
    ):
        # Arrange
        landslide, _ = tab
        canvas = landslide.ui.MapCanvas_Result

        # Assert
        assert canvas.isCachingEnabled()
        assert canvas.isParallelRenderingEnabled()
        assert canvas.previewJobsEnabled()
