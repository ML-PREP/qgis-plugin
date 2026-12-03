"""The Final Landslide Result map: the detected mask over satellite imagery.

Empty until a run succeeds. Then the satellite imagery shows only inside the
result's boundary -- the chosen region, cut to the area the result covers --
and the rest of the map is covered in the canvas colour.
"""

import os

from qgis.core import (
    QgsBilinearRasterResampler,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsDataSourceUri,
    QgsFeature,
    QgsFillSymbol,
    QgsGeometry,
    QgsInvertedPolygonRenderer,
    QgsMessageLog,
    QgsPalettedRasterRenderer,
    QgsProject,
    QgsRasterLayer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
    QgsWkbTypes,
    Qgis,
)
from qgis.gui import QgsMapToolPan
from qgis.PyQt import QtCore
from qgis.PyQt.QtGui import QColor

from ..common.roi import attribute_filter

# Google Satellite as XYZ tiles: the source the HCMGIS plugin adds as "Google
# Satellite". Over the Philippines it has real imagery down to z20, where Esri
# World Imagery has only "Map data not yet available" tiles from z18-19.
# Google's terms only allow its tiles through the Maps APIs; this direct URL is
# what HCMGIS and similar plugins use.
SATELLITE_URL = "https://{host}.google.com/vt/lyrs=s&x={{x}}&y={{y}}&z={{z}}"
# Past z20 Google only enlarges its z20 tiles; QGIS enlarges them locally
# instead, without downloading anything.
DETAIL_MAX_ZOOM = 20
# A coarse copy of the same imagery under the detailed one. Its few tiles load
# at once and stay cached, so while detailed tiles download -- slow for rarely
# viewed areas -- the map shows blurred imagery rather than the dark canvas.
UNDERLAY_MAX_ZOOM = 15
# Separate tile hosts, so the two layers do not share one host's connections.
DETAIL_HOST = "mt1"
UNDERLAY_HOST = "mt0"
SATELLITE_NAME = "Satellite (Google)"
SATELLITE_ATTRIBUTION = "Imagery © Google"
SATELLITE_UNAVAILABLE = "Satellite basemap unavailable"
NO_RESULT_HINT = "Run DETECT to see the result on satellite imagery."

# XYZ tiles are in Web Mercator; drawing in it keeps them sharp.
CANVAS_CRS = "EPSG:3857"
# Margin around the result so its edges are not flush with the map frame.
ZOOM_MARGIN = 1.1

LANDSLIDE_VALUE = 1
LANDSLIDE_COLOR = "#ff1f1f"
LANDSLIDE_OPACITY = 0.85
LEGEND_TEXT = f'<span style="color:{LANDSLIDE_COLOR}">■</span> Landslide'
CANVAS_BACKGROUND = "#1b1b1b"
BOUNDARY_COLOR = "#ffd400"
BOUNDARY_WIDTH_MM = "0.5"
LOG_TAG = "MLPREP Landslide"


class ResultMap(QtCore.QObject):
    """Drives `canvas`: nothing until a result, then the mask over satellite."""

    def __init__(self, canvas, attribution_label, legend_label, parent=None):
        super().__init__(parent)
        self._canvas = canvas
        self._attribution = attribution_label
        self._legend = legend_label
        # The canvas does not own its layers; this keeps the shown ones alive.
        self._layers = ()
        self._home_extent = None
        self._base_layers = _satellite_layers()
        self._pan_tool = QgsMapToolPan(canvas)

        canvas.setCanvasColor(QColor(CANVAS_BACKGROUND))
        # Redraw only the layer that changed (the imagery, as tiles arrive),
        # draw layers on separate threads, and pre-render the areas around
        # the view so panning shows imagery at once.
        canvas.setCachingEnabled(True)
        canvas.setParallelRenderingEnabled(True)
        canvas.setPreviewJobsEnabled(True)
        canvas.setMapTool(self._pan_tool)
        legend_label.setText(LEGEND_TEXT)
        self.clear()

        # Every QgsMapCanvas takes its CRS and extent from a project as it
        # loads (a C++ connection that cannot be undone); put ours back after.
        QgsProject.instance().readProject.connect(self._restore_view)

    def show_mask(self, path, selection=None):
        """Draw the mask at `path` over satellite imagery and zoom to it.

        The imagery is clipped to `selection`'s unit (a RoiSelection) within
        the mask's extent, or to the mask's extent when the unit cannot be
        read. False, with the map unchanged, if QGIS cannot read the mask.
        """
        result = QgsRasterLayer(path, "Landslide Result")
        if not result.isValid():
            return False
        try:
            boundary = _result_boundary(result, selection, self._canvas_crs())
            cover = _outside_cover(boundary)
        except (QgsCsException, ValueError):
            return False
        result.setRenderer(_mask_renderer(result))
        result.setOpacity(LANDSLIDE_OPACITY)

        extent = boundary.boundingBox()
        extent.scale(ZOOM_MARGIN)
        self._home_extent = extent
        self._show((result, cover, *self._base_layers))
        self._attribution.setText(
            SATELLITE_ATTRIBUTION if self._base_layers else SATELLITE_UNAVAILABLE
        )
        self._legend.show()
        return True

    def clear(self):
        """An empty map, releasing the previous result's file."""
        self._home_extent = None
        self._show(())
        self._attribution.setText(NO_RESULT_HINT)
        self._legend.hide()

    def _show(self, layers):
        # Hand the canvas the new layers before dropping the old ones.
        self._canvas.stopRendering()
        self._canvas.setLayers(list(layers))
        self._layers = layers
        self._restore_view()

    def _restore_view(self, *_project_document):
        """Web Mercator, zoomed to the result if there is one."""
        self._canvas.setDestinationCrs(self._canvas_crs())
        if self._home_extent is not None:
            self._canvas.setExtent(self._home_extent)
        self._canvas.refresh()

    @staticmethod
    def _canvas_crs():
        return QgsCoordinateReferenceSystem(CANVAS_CRS)


def satellite_uri(host, max_zoom):
    """XYZ source for the satellite tiles from `host`, down to `max_zoom`.

    Encoded, so the &s and =s in the tile URL stay part of it.
    """
    uri = QgsDataSourceUri()
    uri.setParam("type", "xyz")
    uri.setParam("url", SATELLITE_URL.format(host=host))
    uri.setParam("zmin", "0")
    uri.setParam("zmax", str(max_zoom))
    return bytes(uri.encodedUri()).decode()


def _satellite_layers():
    """(detailed, coarse underlay) imagery layers, top first; () if unusable."""
    layers = tuple(
        QgsRasterLayer(satellite_uri(host, max_zoom), SATELLITE_NAME, "wms")
        for host, max_zoom in (
            (DETAIL_HOST, DETAIL_MAX_ZOOM),
            (UNDERLAY_HOST, UNDERLAY_MAX_ZOOM),
        )
    )
    if not all(layer.isValid() for layer in layers):
        return ()
    for layer in layers:
        _smooth_when_enlarged(layer)
    return layers


def _smooth_when_enlarged(layer):
    """Bilinear, not blocky, where tiles are drawn larger or smaller than made."""
    layer.resampleFilter().setZoomedInResampler(QgsBilinearRasterResampler())
    layer.resampleFilter().setZoomedOutResampler(QgsBilinearRasterResampler())


def _result_boundary(result, selection, crs):
    """The area the result covers, in `crs`: its unit cut to its extent.

    Falls back to the extent, with a logged warning, when the unit cannot be
    read or does not overlap the result. Raises QgsCsException if the result
    cannot be projected to `crs`.
    """
    extent = _projected(QgsGeometry.fromRect(result.extent()), result.crs(), crs)
    if selection is None:
        return extent
    unit = _unit_geometry(selection, crs)
    if unit is None:
        return extent
    covered = polygon_parts(unit.intersection(extent))
    if covered is None:
        _warn(f"{selection.choice.label} does not overlap the result.")
        return extent
    return covered


def polygon_parts(geometry):
    """Only the areas in `geometry` (a polygon layer rejects lines and points).

    A unit sharing an edge with the result's extent intersects it as polygons
    plus lines. None if there is no area at all.
    """
    if geometry.type() == QgsWkbTypes.PolygonGeometry:
        return None if geometry.isEmpty() else geometry
    areas = QgsGeometry(geometry)
    if not areas.convertGeometryCollectionToSubclass(QgsWkbTypes.PolygonGeometry):
        return None
    return None if areas.isEmpty() else areas


def _unit_geometry(selection, crs):
    """The selected unit's outline in `crs`, or None (logged) if unreadable."""
    path = selection.boundary_path
    layer = QgsVectorLayer(path, "result_boundary", "ogr")
    if not os.path.exists(path) or not layer.isValid():
        _warn(f"Cannot read the boundary file {path}.")
        return None
    unit_filter = attribute_filter(selection.pcode_column, selection.choice.pcode)
    if not layer.setSubsetString(unit_filter):
        _warn(f"Cannot filter {path} by {unit_filter}.")
        return None
    parts = [f.geometry() for f in layer.getFeatures() if f.hasGeometry()]
    if not parts:
        _warn(f"{selection.choice.label} is not in {path}.")
        return None
    try:
        return _projected(QgsGeometry.unaryUnion(parts), layer.crs(), crs)
    except QgsCsException as e:
        _warn(f"Cannot project the {selection.choice.label} boundary: {e}")
        return None


def _warn(message):
    """Log why the satellite imagery is cut to the result's extent instead."""
    QgsMessageLog.logMessage(
        f"{message} Clipping the result map to the result's extent.",
        LOG_TAG,
        Qgis.Warning,
    )


def _projected(geometry, source_crs, dest_crs):
    """A copy of `geometry` in `dest_crs`. Raises QgsCsException."""
    projected = QgsGeometry(geometry)
    projected.transform(
        QgsCoordinateTransform(source_crs, dest_crs, QgsProject.instance())
    )
    return projected


def _outside_cover(boundary):
    """A layer painting the canvas colour everywhere outside `boundary`.

    QgsMapCanvas cannot clip a layer, so this hides the satellite imagery
    beyond the boundary instead, and outlines the boundary.
    """
    layer = QgsVectorLayer(f"Polygon?crs={CANVAS_CRS}", "Outside the result", "memory")
    feature = QgsFeature()
    feature.setGeometry(boundary)
    added, _ = layer.dataProvider().addFeatures([feature])
    if not added:
        # Without the feature the cover would hide the whole map.
        raise ValueError(f"Cannot draw the result boundary: {boundary.asWkt(0)}")
    fill = QgsFillSymbol.createSimple(
        {
            "color": CANVAS_BACKGROUND,
            "outline_color": BOUNDARY_COLOR,
            "outline_width": BOUNDARY_WIDTH_MM,
        }
    )
    layer.setRenderer(QgsInvertedPolygonRenderer(QgsSingleSymbolRenderer(fill)))
    return layer


def _mask_renderer(layer):
    """Landslide cells in red; everything else (0 = no data) transparent."""
    landslide = QgsPalettedRasterRenderer.Class(
        LANDSLIDE_VALUE, QColor(LANDSLIDE_COLOR), "Landslide"
    )
    return QgsPalettedRasterRenderer(layer.dataProvider(), 1, [landslide])
