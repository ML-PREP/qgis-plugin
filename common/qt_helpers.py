"""Small widget helpers shared by the Landslide and EIL tabs."""

import os

from qgis.PyQt import QtCore
from qgis.PyQt.QtCore import Qt
from qgis.core import QgsProject, QgsRasterLayer

# Set on a scene holding a notice rather than a picture: it is not refitted.
PLACEHOLDER_PROPERTY = "mlprepPlaceholder"


def disable_wheel_scroll(combobox):
    """Stop a combobox changing value while the user scrolls the panel."""
    combobox.wheelEvent = lambda event: event.ignore()


def add_file_choice(combobox, path, icon=None):
    """Add `path` (shown by basename) to a combobox and select it."""
    if icon is None:
        combobox.addItem(os.path.basename(path), path)
    else:
        combobox.addItem(icon, os.path.basename(path), path)
    combobox.setCurrentIndex(combobox.count() - 1)


def layer_source_path(item_data):
    """File path behind a combobox entry: a browsed file or a project layer id."""
    if not item_data:
        return None
    if os.path.isabs(str(item_data)):
        return str(item_data)
    layer = QgsProject.instance().mapLayer(item_data)
    if layer and layer.source():
        return layer.source().split("|")[0]
    return None


def project_raster_layers():
    return [
        layer
        for layer in QgsProject.instance().mapLayers().values()
        if isinstance(layer, QgsRasterLayer)
    ]


class _FitOnResize(QtCore.QObject):
    def eventFilter(self, view, event):
        scene = view.scene()
        if (
            event.type() == QtCore.QEvent.Resize
            and scene
            and not scene.property(PLACEHOLDER_PROPERTY)
        ):
            view.fitInView(scene.itemsBoundingRect(), Qt.KeepAspectRatio)
        return False


def keep_fitted(graphics_view):
    """Refit `graphics_view`'s picture whenever the view is resized.

    A preview is fitted once, at the size the view had then; when the panels
    reflow, the picture would otherwise stay small or overflow.
    """
    graphics_view.installEventFilter(_FitOnResize(graphics_view))
