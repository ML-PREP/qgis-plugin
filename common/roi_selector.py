"""Region-of-interest picker shared by the Landslide and EIL tabs.

Each entry is an admin unit keyed by its PCODE and labelled with its parents
("Poblacion, Makilala, Cotabato"), so same-named units never get confused.
"""

import os
import threading
from functools import lru_cache, partial

from qgis.PyQt import QtCore, QtWidgets
from qgis.core import QgsFeatureRequest, QgsVectorLayer

from .background import BackgroundTask, start
from .qt_helpers import disable_wheel_scroll
from .responsive_columns import compact_combo
from .roi import (
    ADMIN_LEVELS,
    RoiSelection,
    label_choices,
    search_entries,
    search_labels,
)

DEFAULT_LEVEL = "Municipality"
SEARCH_INDEX_DELAY_MS = 100
# Search once the user pauses rather than on every keystroke.
SEARCH_DEBOUNCE_MS = 250
SEARCH_PLACEHOLDER = "Type to search (e.g. Alamada)..."
SEARCH_LOADING_PLACEHOLDER = "Loading locations..."

# The search index is read on a worker thread while the GUI thread may list a
# level's names; one reader at a time, so each file is read once.
_READ_LOCK = threading.Lock()


# Both tabs list the same boundary files; read each one once per session.
@lru_cache(maxsize=None)
def _read_choices(level, path, name_column, pcode_column, parents):
    """RoiChoices for every unit in a boundary shapefile, or () if unreadable."""
    if not os.path.exists(path):
        return ()
    layer = QgsVectorLayer(path, "roi_temp", "ogr")
    if not layer.isValid():
        return ()
    fields = layer.fields()
    columns = (pcode_column, name_column, *parents)
    if any(fields.indexOf(column) == -1 for column in columns):
        return ()

    request = QgsFeatureRequest()
    request.setFlags(QgsFeatureRequest.NoGeometry)
    request.setSubsetOfAttributes(list(columns), fields)
    rows = (
        (
            feature[pcode_column],
            feature[name_column],
            tuple(feature[parent] for parent in parents),
        )
        for feature in layer.getFeatures(request)
    )
    return label_choices(level, rows)


def _choices_for(level, config):
    """RoiChoices of `level`; () when its file is missing or unreadable."""
    if not config:
        return ()
    try:
        with _READ_LOCK:
            return _read_choices(
                level, config["path"], config["col"], config["pcode"], config["parents"]
            )
    except Exception:
        return ()


def read_search_index(admin_config):
    """{label: RoiChoice} over every admin unit, across all levels."""
    index = {}
    for level, config in admin_config.items():
        for choice in _choices_for(level, config):
            index.setdefault(choice.label, choice)
    return index


class RoiSelector(QtCore.QObject):
    """Builds the ROI group box into a host layout and tracks the choice.

    The widgets are stored on `ui` under the names the Landslide stylesheet
    uses. A `checkable` box doubles as an on/off switch for the ROI.
    """

    def __init__(
        self,
        ui,
        admin_config,
        host_layout,
        position,
        title="Region of Interest",
        checkable=False,
        parent=None,
    ):
        super().__init__(parent)
        self._ui = ui
        self._admin_config = admin_config
        self._search_index = {}
        self._search_entries = ()
        self._is_search_ready = False

        self._build_widgets(host_layout, position, title, checkable)
        self.completer = self._build_completer()
        self._search_timer = QtCore.QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._run_search)
        ui.LineEdit_Search.textEdited.connect(self._on_search_edited)

        ui.ComboBox_ROI_Level.currentTextChanged.connect(self.populate_names)
        self.populate_names()
        # Let the window paint before the worker starts reading.
        QtCore.QTimer.singleShot(SEARCH_INDEX_DELAY_MS, self.build_search_index)

    def _build_widgets(self, host_layout, position, title, checkable):
        ui = self._ui
        box = QtWidgets.QGroupBox(title, host_layout.parentWidget())
        box.setObjectName("GroupBox_ROI_Selection")
        box.setCheckable(checkable)
        if checkable:
            box.setChecked(False)
        ui.GroupBox_ROI_Selection = box

        layout = QtWidgets.QGridLayout(box)
        layout.setContentsMargins(10, 15, 10, 15)
        layout.setVerticalSpacing(15)
        layout.setHorizontalSpacing(10)
        layout.setColumnStretch(1, 1)
        ui.layout_roi_select = layout

        ui.Label_Search = QtWidgets.QLabel("Search Location:", box)
        ui.LineEdit_Search = QtWidgets.QLineEdit(box)
        ui.LineEdit_Search.setPlaceholderText(SEARCH_LOADING_PLACEHOLDER)

        ui.Label_Level = QtWidgets.QLabel("Select Level:", box)
        ui.ComboBox_ROI_Level = QtWidgets.QComboBox(box)
        ui.ComboBox_ROI_Level.addItems(list(ADMIN_LEVELS))
        ui.ComboBox_ROI_Level.setCurrentText(DEFAULT_LEVEL)

        ui.Label_Name = QtWidgets.QLabel("Select Name:", box)
        # Labels carry their parents ("Poblacion, Makilala, Cotabato"); without
        # compacting, the longest one set the width of the whole input column.
        ui.ComboBox_ROI_Name = compact_combo(QtWidgets.QComboBox(box))
        # The unit and its municipality come first and tell same-named units
        # apart, so a long label loses its end, not its middle.
        ui.ComboBox_ROI_Name.view().setTextElideMode(QtCore.Qt.ElideRight)
        ui.ComboBox_ROI_Name.setEditable(False)

        disable_wheel_scroll(ui.ComboBox_ROI_Level)
        disable_wheel_scroll(ui.ComboBox_ROI_Name)

        rows = (
            (ui.Label_Search, ui.LineEdit_Search),
            (ui.Label_Level, ui.ComboBox_ROI_Level),
            (ui.Label_Name, ui.ComboBox_ROI_Name),
        )
        for row, (label, field) in enumerate(rows):
            layout.addWidget(label, row, 0)
            layout.addWidget(field, row, 1)

        host_layout.insertWidget(position, box)

    # ------------------------------------------------------------------
    # The current choice
    # ------------------------------------------------------------------
    @property
    def is_enabled(self):
        """False only when the box is checkable and unchecked."""
        box = self._ui.GroupBox_ROI_Selection
        return not box.isCheckable() or box.isChecked()

    @property
    def level(self):
        return self._ui.ComboBox_ROI_Level.currentText()

    @property
    def choice(self):
        """The selected RoiChoice, or None."""
        return self._ui.ComboBox_ROI_Name.currentData()

    @property
    def name(self):
        """The bare name of the selected unit ("" if none)."""
        return self.choice.name if self.choice else ""

    def boundary(self):
        """{"path", "col", "pcode", "parents"} of the selected level, or None."""
        return self._admin_config.get(self.level)

    def selection(self):
        """RoiSelection for the chosen unit, or None if nothing is chosen."""
        config = self.boundary()
        if not self.choice or not config:
            return None
        return RoiSelection(self.choice, config["path"], config["pcode"])

    # ------------------------------------------------------------------
    # Populating
    # ------------------------------------------------------------------
    def populate_names(self):
        combo = self._ui.ComboBox_ROI_Name
        combo.clear()
        config = self.boundary()
        if not config:
            return
        if not os.path.exists(config["path"]):
            combo.addItem("Error: missing file", None)
            return
        for choice in _choices_for(self.level, config):
            combo.addItem(choice.label, choice)

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------
    @property
    def is_search_ready(self):
        return self._is_search_ready

    def _build_completer(self):
        """A popup listing the matches _run_search finds.

        Attached with setWidget, not QLineEdit.setCompleter: the line edit
        would otherwise have the completer filter its model on every keystroke.
        """
        line_edit = self._ui.LineEdit_Search
        completer = QtWidgets.QCompleter(QtCore.QStringListModel(self), line_edit)
        completer.setCompletionMode(QtWidgets.QCompleter.UnfilteredPopupCompletion)
        completer.setWidget(line_edit)
        completer.activated[str].connect(self._on_search_selected)
        return completer

    def build_search_index(self):
        """Read every admin unit's label on a worker thread."""
        task = BackgroundTask(
            "Indexing ROI locations",
            lambda _task: read_search_index(self._admin_config),
        )
        task.succeeded.connect(self._on_search_index)
        task.failed.connect(partial(self._on_search_index, {}))
        start(task)

    def _on_search_index(self, index, _error=None):
        self._search_index = index
        self._search_entries = search_entries(index)
        self._is_search_ready = True
        self._ui.LineEdit_Search.setPlaceholderText(SEARCH_PLACEHOLDER)
        # Text typed while the index loaded is searched now.
        if self._ui.LineEdit_Search.text():
            self._run_search()

    def _on_search_edited(self, _text):
        self._search_timer.start()

    def _run_search(self):
        if not self._is_search_ready:
            return
        matches = search_labels(self._search_entries, self._ui.LineEdit_Search.text())
        self.completer.model().setStringList(list(matches))
        if matches:
            self.completer.complete()
        else:
            self.completer.popup().hide()

    def _on_search_selected(self, text):
        choice = self._search_index.get(text)
        if not choice:
            return
        self._search_timer.stop()
        self._ui.LineEdit_Search.setText(text)
        self._ui.ComboBox_ROI_Level.setCurrentText(choice.level)
        combo = self._ui.ComboBox_ROI_Name
        index = combo.findText(choice.label)
        if index != -1:
            combo.setCurrentIndex(index)
