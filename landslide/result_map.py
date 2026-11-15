"""The Final Landslide Result map: the detected mask over satellite imagery."""

from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsPalettedRasterRenderer,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
)
from qgis.gui import QgsMapToolPan
from qgis.PyQt import QtCore
from qgis.PyQt.QtGui import QColor

# Esri World Imagery as XYZ tiles: no API key, and it covers the Philippines
# down to about 0.5 m. Its terms require the attribution below on the map.
SATELLITE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)
SATELLITE_MAX_ZOOM = 19
SATELLITE_URI = f"type=xyz&url={SATELLITE_URL}&zmin=0&zmax={SATELLITE_MAX_ZOOM}"
SATELLITE_NAME = "Satellite (Esri World Imagery)"
SATELLITE_ATTRIBUTION = "Imagery © Esri, Maxar, Earthstar Geographics"
SATELLITE_UNAVAILABLE = "Satellite basemap unavailable"

# XYZ tiles are in Web Mercator; drawing in it keeps them sharp.
CANVAS_CRS = "EPSG:3857"
WGS84 = "EPSG:4326"
# Shown until there is a result: the Philippines, which roi_data/ covers.
DEFAULT_EXTENT_WGS84 = (116.9, 4.5, 126.7, 21.2)
# Margin around the result so its edges are not flush with the map frame.
ZOOM_MARGIN = 1.1

LANDSLIDE_VALUE = 1
LANDSLIDE_COLOR = "#ff1f1f"
LANDSLIDE_OPACITY = 0.85
CANVAS_BACKGROUND = "#1b1b1b"


class ResultMap(QtCore.QObject):
    """Drives `canvas`: basemap always, the latest mask on top of it."""

    def __init__(self, canvas, attribution_label, parent=None):
        super().__init__(parent)
        self._canvas = canvas
        self._result = None
        # The canvas does not own its layers; these references keep them alive.
        basemap = QgsRasterLayer(SATELLITE_URI, SATELLITE_NAME, "wms")
        self._base_layers = [basemap] if basemap.isValid() else []
        self._pan_tool = QgsMapToolPan(canvas)

        canvas.setCanvasColor(QColor(CANVAS_BACKGROUND))
        canvas.setMapTool(self._pan_tool)
        attribution_label.setText(
            SATELLITE_ATTRIBUTION if self._base_layers else SATELLITE_UNAVAILABLE
        )

        canvas.setDestinationCrs(QgsCoordinateReferenceSystem(CANVAS_CRS))
        default_extent = QgsRectangle(*DEFAULT_EXTENT_WGS84)
        self._home_extent = self._to_canvas(default_extent, WGS84)
        self.clear()
        self._restore_view()

        # Every QgsMapCanvas takes its CRS and extent from a project as it
        # loads (a C++ connection that cannot be undone); put ours back after.
        QgsProject.instance().readProject.connect(self._restore_view)

    def show_mask(self, path):
        """Draw the mask at `path` over the basemap and zoom to it.

        False, with the map unchanged, if QGIS cannot read the file.
        """
        layer = QgsRasterLayer(path, "Landslide Result")
        if not layer.isValid():
            return False
        try:
            extent = self._to_canvas(layer.extent(), layer.crs())
        except QgsCsException:
            return False
        extent.scale(ZOOM_MARGIN)
        layer.setRenderer(_mask_renderer(layer))
        layer.setOpacity(LANDSLIDE_OPACITY)

        self._result = layer
        self._home_extent = extent
        self._canvas.setLayers([layer, *self._base_layers])
        self._restore_view()
        return True

    def clear(self):
        """Back to the basemap alone, releasing the previous result's file."""
        # A render still in progress holds its own handle on the file.
        self._canvas.stopRendering()
        self._result = None
        self._canvas.setLayers(list(self._base_layers))
        self._canvas.refresh()

    def _restore_view(self, *_project_document):
        """Web Mercator, zoomed to the result (or the default extent)."""
        self._canvas.setDestinationCrs(QgsCoordinateReferenceSystem(CANVAS_CRS))
        self._canvas.setExtent(self._home_extent)
        self._canvas.refresh()

    def _to_canvas(self, rectangle, crs):
        if not isinstance(crs, QgsCoordinateReferenceSystem):
            crs = QgsCoordinateReferenceSystem(crs)
        transform = QgsCoordinateTransform(
            crs, self._canvas.mapSettings().destinationCrs(), QgsProject.instance()
        )
        return transform.transformBoundingBox(rectangle)


def _mask_renderer(layer):
    """Landslide cells in red; everything else (0 = no data) transparent."""
    landslide = QgsPalettedRasterRenderer.Class(
        LANDSLIDE_VALUE, QColor(LANDSLIDE_COLOR), "Landslide"
    )
    return QgsPalettedRasterRenderer(layer.dataProvider(), 1, [landslide])
