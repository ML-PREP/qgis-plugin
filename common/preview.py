"""File-input previews, opened and rendered off the GUI thread.

Opening a raster (GDAL reads band statistics for the colour stretch),
rendering it and deriving a slope raster from a DEM all used to run on the GUI
thread, freezing the tab until the picture was ready. Each happens in a
BackgroundTask now; the view shows a notice meanwhile.
"""

import os
from functools import partial

from qgis.analysis import QgsNineCellFilter, QgsSlopeFilter
from qgis.core import (
    QgsMapRendererCustomPainterJob,
    QgsMapSettings,
    QgsProcessingUtils,
    QgsRasterLayer,
    QgsVectorLayer,
)
from qgis.PyQt import QtCore, QtWidgets
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor, QImage, QPainter, QPalette, QPixmap

from .background import BackgroundTask, start
from .qt_helpers import PLACEHOLDER_PROPERTY

LOADING_TEXT = "Loading preview…"
FAILED_TEXT = "Preview unavailable"
FALLBACK_PREVIEW_SIZE = QtCore.QSize(200, 200)
SLOPE_FORMAT = "GTiff"
# processRaster returns an enum from QGIS 3.40, a plain 0 before it.
_SLOPE_SUCCESS = getattr(getattr(QgsNineCellFilter, "Result", None), "Success", 0)


# ----------------------------------------------------------------------
# Worker-thread side: no widgets here
# ----------------------------------------------------------------------
def _open_layer(path, is_raster):
    if is_raster:
        layer = QgsRasterLayer(path, "preview")
    else:
        layer = QgsVectorLayer(path, "preview", "ogr")
    if not layer.isValid():
        raise ValueError(f"QGIS could not read {os.path.basename(path)}")
    return layer


def render_image(path, is_raster, size):
    """A transparent QImage of `size` showing the whole layer at `path`."""
    layer = _open_layer(path, is_raster)
    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setBackgroundColor(QColor(255, 255, 255, 0))
    settings.setExtent(layer.extent())
    settings.setOutputSize(size)

    image = QImage(size, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    try:
        QgsMapRendererCustomPainterJob(settings, painter).renderSynchronously()
    finally:
        painter.end()
    return image


def slope_raster(dem_path):
    """Path of a temporary slope raster (degrees) derived from `dem_path`.

    QgsSlopeFilter is what QGIS's native:slope algorithm runs, without the
    Processing framework, whose context belongs to the GUI thread.
    """
    output = QgsProcessingUtils.generateTempFilename("slope_preview.tif")
    result = QgsSlopeFilter(dem_path, output, SLOPE_FORMAT).processRaster()
    if result != _SLOPE_SUCCESS:
        raise RuntimeError(f"Could not derive slope from {os.path.basename(dem_path)}")
    return output


def _preview_work(path, is_raster, size, derive, task):
    source = derive(path) if derive else path
    if task.isCanceled():
        return None
    return render_image(source, is_raster, size)


# ----------------------------------------------------------------------
# GUI-thread side
# ----------------------------------------------------------------------
def _replace_scene(view, scene):
    old = view.scene()
    view.setScene(scene)
    if old is not None and old.parent() is view:
        old.deleteLater()


def show_message(view, text, tooltip=""):
    """Replace `view`'s picture with a centred line of text."""
    scene = QtWidgets.QGraphicsScene(view)
    scene.setProperty(PLACEHOLDER_PROPERTY, True)
    item = scene.addSimpleText(text)
    item.setBrush(view.palette().color(QPalette.PlaceholderText))
    _replace_scene(view, scene)
    # Undo the last picture's fit, so the text is drawn at its own size.
    view.resetTransform()
    view.setToolTip(tooltip)


def show_image(view, image):
    """Show `image` fitted in `view`."""
    scene = QtWidgets.QGraphicsScene(view)
    item = scene.addPixmap(QPixmap.fromImage(image))
    _replace_scene(view, scene)
    view.setToolTip("")
    view.fitInView(item, Qt.KeepAspectRatio)


def _render_size(view):
    size = view.size()
    return size if size.width() > 0 and size.height() > 0 else FALLBACK_PREVIEW_SIZE


class PreviewLoader(QtCore.QObject):
    """Previews files in one QGraphicsView without blocking the GUI thread.

    `derive(path) -> path`, if given, runs on the worker thread first (e.g. to
    turn a DEM into a slope raster). Picking another file while one is still
    loading drops the older one.
    """

    def __init__(self, view, is_raster, derive=None, parent=None):
        super().__init__(parent)
        self._view = view
        self._is_raster = is_raster
        self._derive = derive
        self._task = None

    @property
    def is_loading(self):
        return self._task is not None

    def load(self, path):
        self.cancel()
        show_message(self._view, LOADING_TEXT)
        work = partial(
            _preview_work, path, self._is_raster, _render_size(self._view), self._derive
        )
        task = BackgroundTask(f"Preview {os.path.basename(path)}", work)
        task.succeeded.connect(partial(self._on_rendered, task))
        task.failed.connect(partial(self._on_failed, task))
        self._task = start(task)

    def cancel(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def _on_rendered(self, task, image):
        if task is not self._task:
            return
        self._task = None
        show_image(self._view, image)

    def _on_failed(self, task, message):
        if task is not self._task:
            return
        self._task = None
        show_message(self._view, FAILED_TEXT, tooltip=message)
