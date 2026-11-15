"""The Landslide Detection tab: input pickers, previews, detection and save."""

import os
import shutil
import subprocess

from qgis.PyQt import QtCore, QtWidgets
from qgis.PyQt.QtWidgets import QFileDialog, QMainWindow, QMessageBox

from .. import platform_utils as pu
from ..common import paths
from ..common.qgis_layers import add_raster_layer
from ..common.qt_helpers import disable_wheel_scroll, keep_fitted, render_preview
from ..common.roi_selector import RoiSelector
from ..landslide_mainwindow import Ui_MainWindow as Ui_Landslide
from .detection import (
    METHODS,
    DetectionRequest,
    build_detection_command,
    detection_environment,
    method_by_key,
    new_result_path,
    parse_worker_result,
    required_model_files,
)
from .result_map import LANDSLIDE_COLOR, ResultMap

# Below the title, the Detection Algorithm box and the File Inputs box.
ROI_PANEL_POSITION = 3

POST_EVENT_LABEL = "Post-Event (S2):"
# The CNN reads all 12 Sentinel-2 bands; Otsu needs only NIR and red.
POST_EVENT_LABEL_CNN = "Post-Event (S2 12-Band):"

# (row, column, row span, column span) of each preview box.
PREVIEW_CELLS_WITH_PRE_EVENT = (
    ("GroupBox_Pre_Event", (0, 0, 1, 1)),
    ("GroupBox_Post_Event", (0, 1, 1, 1)),
    ("GroupBox_DEM_2", (1, 0, 1, 1)),
    ("GroupBox_Slope", (1, 1, 1, 1)),
    ("GroupBox_ROI", (2, 0, 1, 2)),
)
PREVIEW_CELLS_WITHOUT_PRE_EVENT = (
    ("GroupBox_Post_Event", (0, 0, 1, 1)),
    ("GroupBox_DEM_2", (0, 1, 1, 1)),
    ("GroupBox_Slope", (1, 0, 1, 1)),
    ("GroupBox_ROI", (1, 1, 1, 1)),
)
PREVIEW_VIEWS = (
    "GraphicsView_Pre_Event",
    "GraphicsView_Post_Event",
    "GraphicsView_DEM_2",
    "GraphicsView_Slope",
    "GraphicsView_ROI",
)


class LandslideTab(QtCore.QObject):
    def __init__(self, window, admin_config):
        super().__init__(window)
        self._window = window
        self._venv_python = pu.venv_python("ls_detect_env")
        self._result_path = None
        self._result_method = None

        # The Designer form is laid out on a throwaway main window; its central
        # widget becomes the tab page.
        self.ui = Ui_Landslide()
        self._form_host = QMainWindow()
        self.ui.setupUi(self._form_host)
        self.widget = self.ui.centralwidget
        self.result_map = ResultMap(
            self.ui.MapCanvas_Result, self.ui.Label_Basemap_Attribution, parent=self
        )
        self.ui.Label_Result_Legend.setText(
            f'<span style="color:{LANDSLIDE_COLOR}">■</span> Landslide'
        )
        for name in PREVIEW_VIEWS:
            keep_fitted(getattr(self.ui, name))

        self.ui.Label_ROI.setText("LULC Shapefile:")
        self.ui.GroupBox_ROI.setTitle("LULC Preview")
        self.roi = RoiSelector(
            self.ui,
            admin_config,
            self.ui.verticalLayout_4,
            ROI_PANEL_POSITION,
            parent=self,
        )

        self._populate_methods()
        self._connect_signals()
        self._on_method_changed()

    def _populate_methods(self):
        for method in METHODS:
            self.ui.ComboBox_Method.addItem(method.label, method.key)
        disable_wheel_scroll(self.ui.ComboBox_Method)

    def _connect_signals(self):
        self.ui.ComboBox_Method.currentIndexChanged.connect(self._on_method_changed)
        self.ui.PushButton_ROI.clicked.connect(self._select_lulc_file)
        self.ui.PushButton_DEM.clicked.connect(self._select_dem_file)
        self.ui.PushButton_Sentinel_2_Pre_Event.clicked.connect(
            self._select_pre_event_file
        )
        self.ui.PushButton_Sentinel_2_Post_Event.clicked.connect(
            self._select_post_event_file
        )
        self.ui.Button_Detect.clicked.connect(self.run_detection)
        self.ui.Button_Save.clicked.connect(self.save_result)

    # ------------------------------------------------------------------
    # Detection method
    # ------------------------------------------------------------------
    def _method(self):
        return method_by_key(self.ui.ComboBox_Method.currentData())

    def _on_method_changed(self, _index=None):
        """Shows the Pre-Event input and preview only when the method reads it."""
        method = self._method()
        self.ui.Label_Sentinel_2_Pre_Event.setVisible(method.needs_pre_event)
        self.ui.Widget_Sentinel_2_Pre_Event.setVisible(method.needs_pre_event)
        self.ui.Label_Sentinel_2_Post_Event.setText(
            POST_EVENT_LABEL_CNN if method.needs_model else POST_EVENT_LABEL
        )
        self._place_previews(method.needs_pre_event)

    def _place_previews(self, with_pre_event):
        layout = self.ui.gridLayout_Preview
        for name, _cell in PREVIEW_CELLS_WITH_PRE_EVENT:
            layout.removeWidget(getattr(self.ui, name))
        cells = (
            PREVIEW_CELLS_WITH_PRE_EVENT
            if with_pre_event
            else PREVIEW_CELLS_WITHOUT_PRE_EVENT
        )
        for name, cell in cells:
            layout.addWidget(getattr(self.ui, name), *cell)
        self.ui.GroupBox_Pre_Event.setVisible(with_pre_event)

    # ------------------------------------------------------------------
    # Inputs and previews
    # ------------------------------------------------------------------
    def _open_file(self, title, file_filter):
        filename, _ = QFileDialog.getOpenFileName(self._window, title, "", file_filter)
        return filename

    def _select_lulc_file(self):
        filename = self._open_file("Select LULC Shapefile", "Shapefiles (*.shp)")
        if filename:
            self.ui.PTE_ROI.setPlainText(filename)
            render_preview(filename, self.ui.GraphicsView_ROI, is_raster=False)

    def _select_dem_file(self):
        filename = self._open_file("Select DEM", "Tiff (*.tif)")
        if filename:
            self.ui.PTE_DEM.setPlainText(filename)
            render_preview(filename, self.ui.GraphicsView_DEM_2, is_raster=True)
            self._preview_slope(filename)

    def _select_pre_event_file(self):
        filename = self._open_file("Select Pre-Event", "Tiff (*.tif)")
        if filename:
            self.ui.PTE_Sentinel_2_Pre_Event.setPlainText(filename)
            render_preview(filename, self.ui.GraphicsView_Pre_Event, is_raster=True)

    def _select_post_event_file(self):
        filename = self._open_file("Select Post-Event", "Tiff (*.tif)")
        if filename:
            self.ui.PTE_Sentinel_2_Post_Event.setPlainText(filename)
            render_preview(filename, self.ui.GraphicsView_Post_Event, is_raster=True)

    def _preview_slope(self, dem_path):
        """Derive a temporary slope raster with QGIS's native algorithm and show it."""
        import processing

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            result = processing.run(
                "native:slope",
                {"INPUT": dem_path, "Z_FACTOR": 1.0, "OUTPUT": "TEMPORARY_OUTPUT"},
            )
            render_preview(result["OUTPUT"], self.ui.GraphicsView_Slope, is_raster=True)
        except Exception as e:
            QMessageBox.warning(
                self._window,
                "Preview Error",
                f"Could not generate Slope preview:\n{str(e)}",
            )
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    # ------------------------------------------------------------------
    # Detection
    # ------------------------------------------------------------------
    def _build_request(self):
        """The detection inputs, or None after telling the user what is missing."""
        boundary = self.roi.boundary()
        if not boundary:
            return None

        method = self._method()
        dem = self.ui.PTE_DEM.toPlainText()
        after = self.ui.PTE_Sentinel_2_Post_Event.toPlainText()
        before = (
            self.ui.PTE_Sentinel_2_Pre_Event.toPlainText()
            if method.needs_pre_event
            else ""
        )
        if not self._inputs_given(method, dem, before, after):
            return None
        if not self._can_run(method):
            return None

        return DetectionRequest(
            method=method,
            dem=dem,
            before=before,
            after=after,
            lulc=self.ui.PTE_ROI.toPlainText() or "None",
            roi_path=boundary["path"],
            # By PCODE: names repeat across the country.
            filter_col=boundary["pcode"],
            filter_val=self.roi.choice.pcode if self.roi.choice else "",
        )

    def _inputs_given(self, method, dem, before, after):
        if not all([dem, after]):
            QMessageBox.warning(
                self._window,
                "Missing Inputs",
                "Please select DEM and Sentinel-2 Post-Event files. LULC is optional.",
            )
            return False
        if method.needs_pre_event and not before:
            QMessageBox.warning(
                self._window,
                "Missing Inputs",
                f"{method.label} needs a Sentinel-2 Pre-Event file.",
            )
            return False
        return True

    def _can_run(self, method):
        """Whether the detection environment and the method's model are in place."""
        if not os.path.exists(self._venv_python):
            QMessageBox.critical(
                self._window,
                "Config Error",
                f"Virtual Environment Python not found at:\n{self._venv_python}",
            )
            return False

        missing = [p for p in required_model_files(method) if not os.path.exists(p)]
        if missing:
            QMessageBox.critical(
                self._window,
                "Model Missing",
                f"{method.label} needs these model files, which are missing:\n"
                + "\n".join(missing)
                + "\n\nOtsu's Method Only runs without them.",
            )
            return False
        return True

    def run_detection(self):
        request = self._build_request()
        if request is None:
            return

        output_path = new_result_path(request.method)
        command = build_detection_command(self._venv_python, request, output_path)
        # The basemap alone until the new result is in.
        self.result_map.clear()

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                env=detection_environment(),
                **pu.subprocess_kwargs(),
            )
            if process.returncode != 0:
                QMessageBox.critical(
                    self._window, "Error", f"Process failed.\n{process.stderr}"
                )
                return
            self._show_result(process.stdout, request.method)
        except Exception as e:
            QMessageBox.critical(self._window, "System Error", str(e))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    def _show_result(self, stdout, method):
        try:
            result = parse_worker_result(stdout)
        except ValueError:
            QMessageBox.warning(
                self._window,
                "Error",
                f"Could not parse script output.\n\nTerminal Output:\n{stdout}",
            )
            return

        if result.get("status") != "success":
            QMessageBox.critical(
                self._window, "Worker Error", f"Script failed: {result.get('message')}"
            )
            return

        notes = "".join(f"\n\n{w}" for w in result.get("warnings", []))
        QMessageBox.information(
            self._window,
            "Success",
            f"Detection Complete ({method.label})! You can now click SAVE.{notes}",
        )
        mask_path = result.get("output_mask")
        self._result_path = mask_path
        self._result_method = method

        if mask_path and os.path.exists(mask_path):
            if not self.result_map.show_mask(mask_path):
                QMessageBox.warning(
                    self._window,
                    "Result Map",
                    f"QGIS could not read the result to display it:\n{mask_path}",
                )
            add_raster_layer(mask_path, f"Landslide Result ({method.label})")

    def save_result(self):
        if not self._result_path or not os.path.exists(self._result_path):
            QMessageBox.warning(
                self._window,
                "Save",
                "No detection result exists yet.\nPlease run 'DETECT' first.",
            )
            return

        safe_name = (self.roi.name or "Landslide_Result").replace(" ", "_")
        default_path = os.path.join(
            QtCore.QStandardPaths.writableLocation(
                QtCore.QStandardPaths.DocumentsLocation
            ),
            f"{safe_name}_{self._result_method.key}_Landslide.tif",
        )
        filename, _ = QFileDialog.getSaveFileName(
            self._window, "Save Landslide Mask", default_path, "Tiff Files (*.tif)"
        )
        if not filename:
            return
        try:
            shutil.copy2(self._result_path, filename)
            QMessageBox.information(
                self._window, "Saved", f"File successfully saved to:\n{filename}"
            )
        except Exception as e:
            QMessageBox.critical(
                self._window, "Save Error", f"Could not save file:\n{str(e)}"
            )
