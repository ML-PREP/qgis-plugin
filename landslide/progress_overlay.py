"""The busy panel over the Final Landslide Result map while detection runs.

It covers the map, so the empty canvas cannot be panned mid-run, and shows a
spinner, the method, the worker's current step, the elapsed time and Cancel.
The rest of the tab stays usable.
"""

from qgis.PyQt import QtCore, QtGui, QtWidgets
from qgis.PyQt.QtCore import Qt, pyqtSignal

from .detection import elapsed_text

TITLE = "Detecting landslides"
STARTING_STAGE = "Starting the detection worker…"
CANCELLING_STAGE = "Cancelling…"
ELAPSED_PREFIX = "Elapsed"
HINT = "You can keep using QGIS while this runs."

# The result map's canvas colour, nearly opaque.
BACKDROP_COLOR = QtGui.QColor(27, 27, 27, 240)
SPINNER_COLOR = QtGui.QColor("#ff5a4f")
SPINNER_TRACK_COLOR = QtGui.QColor(255, 255, 255, 40)

SPINNER_SIZE_PX = 44
SPINNER_PEN_PX = 4
SPINNER_ARC_DEGREES = 110
SPINNER_TURN_MS = 900
FRAME_INTERVAL_MS = 16
TICK_INTERVAL_MS = 1000
MS_PER_SECOND = 1000
# Qt angles are in sixteenths of a degree.
QT_ANGLE_UNITS = 16
FULL_TURN_DEGREES = 360
CONTENT_MAX_WIDTH_PX = 360
# Far above the side stretches' 1, so the content takes the width first.
CONTENT_STRETCH = 100
CONTENT_SPACING_PX = 8

OVERLAY_NAME = "LandslideProgressOverlay"
STYLESHEET = f"""
    QWidget#ProgressContent {{ background: transparent; }}
    QFrame#{OVERLAY_NAME} QLabel {{ color: #e6e6e6; background: transparent; }}
    QLabel#ProgressTitle {{ font-size: 15px; font-weight: 600; }}
    QLabel#ProgressMethod, QLabel#ProgressElapsed, QLabel#ProgressHint {{
        color: #a8a8a8; font-size: 11px;
    }}
    QLabel#ProgressStage {{ font-size: 12px; }}
    QPushButton#ProgressCancel {{
        color: #f0f0f0; background-color: transparent;
        border: 1px solid #8a8a8a; border-radius: 6px;
        padding: 5px 18px; font-size: 11px; font-weight: 600;
    }}
    QPushButton#ProgressCancel:hover {{ border-color: #d0d0d0; }}
    QPushButton#ProgressCancel:disabled {{ color: #7a7a7a; border-color: #555; }}
"""


class Spinner(QtWidgets.QWidget):
    """A rotating arc. Animates only while visible."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(SPINNER_SIZE_PX, SPINNER_SIZE_PX)
        self._clock = QtCore.QElapsedTimer()
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self.update)

    def showEvent(self, event):
        self._clock.start()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _event):
        turn = (self._clock.elapsed() % SPINNER_TURN_MS) / SPINNER_TURN_MS
        inset = SPINNER_PEN_PX / 2
        area = QtCore.QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)

        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        painter.setPen(_round_pen(SPINNER_TRACK_COLOR))
        painter.drawEllipse(area)
        painter.setPen(_round_pen(SPINNER_COLOR))
        # Negative: clockwise.
        start = -turn * FULL_TURN_DEGREES * QT_ANGLE_UNITS
        painter.drawArc(area, int(start), -SPINNER_ARC_DEGREES * QT_ANGLE_UNITS)
        painter.end()


def _round_pen(color):
    pen = QtGui.QPen(color, SPINNER_PEN_PX)
    pen.setCapStyle(Qt.RoundCap)
    return pen


def _label(name, parent):
    label = QtWidgets.QLabel(parent)
    label.setObjectName(name)
    label.setAlignment(Qt.AlignCenter)
    label.setWordWrap(True)
    return label


class ProgressOverlay(QtWidgets.QFrame):
    """Covers `covered` (the result map) while a detection runs."""

    cancelRequested = pyqtSignal()

    def __init__(self, covered):
        super().__init__(covered)
        self._covered = covered
        self._is_cancelling = False
        self._clock = QtCore.QElapsedTimer()
        self._ticker = QtCore.QTimer(self)
        self._ticker.setInterval(TICK_INTERVAL_MS)
        self._ticker.timeout.connect(self._show_elapsed)

        self.setObjectName(OVERLAY_NAME)
        self.setStyleSheet(STYLESHEET)
        self._build()
        covered.installEventFilter(self)
        self.hide()

    def _build(self):
        self._spinner = Spinner(self)
        self._title = _label("ProgressTitle", self)
        self._title.setText(TITLE)
        self._method = _label("ProgressMethod", self)
        self._stage = _label("ProgressStage", self)
        self._elapsed = _label("ProgressElapsed", self)
        self._hint = _label("ProgressHint", self)
        self._hint.setText(HINT)
        self.cancel_button = QtWidgets.QPushButton("Cancel", self)
        self.cancel_button.setObjectName("ProgressCancel")
        self.cancel_button.setCursor(Qt.PointingHandCursor)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)

        content = QtWidgets.QWidget(self)
        content.setObjectName("ProgressContent")
        content.setMaximumWidth(CONTENT_MAX_WIDTH_PX)
        column = QtWidgets.QVBoxLayout(content)
        column.setSpacing(CONTENT_SPACING_PX)
        column.addWidget(self._spinner, 0, Qt.AlignHCenter)
        for label in (self._title, self._method, self._stage, self._elapsed):
            column.addWidget(label)
        column.addSpacing(CONTENT_SPACING_PX)
        column.addWidget(self.cancel_button, 0, Qt.AlignHCenter)
        column.addWidget(self._hint)

        # Centred, as wide as the map allows up to CONTENT_MAX_WIDTH_PX, so
        # the wrapped labels do not shrink it to a narrow column.
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addWidget(content, CONTENT_STRETCH)
        row.addStretch(1)
        outer = QtWidgets.QVBoxLayout(self)
        outer.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

    # ------------------------------------------------------------------
    def start(self, method_label):
        """Show the panel for a new run of `method_label`."""
        self._method.setText(method_label)
        self._stage.setText(STARTING_STAGE)
        self._is_cancelling = False
        self.cancel_button.setEnabled(True)
        self._clock.start()
        self._show_elapsed()
        self._ticker.start()
        self.setGeometry(self._covered.rect())
        self.show()
        self.raise_()

    def set_stage(self, text):
        # Once Cancel is clicked, the worker's last steps no longer matter.
        if not self._is_cancelling:
            self._stage.setText(text)

    def stop(self):
        self._ticker.stop()
        self.hide()

    def method_text(self):
        return self._method.text()

    def stage_text(self):
        return self._stage.text()

    def elapsed_text(self):
        return self._elapsed.text()

    # ------------------------------------------------------------------
    def _on_cancel_clicked(self):
        self._is_cancelling = True
        self.cancel_button.setEnabled(False)
        self._stage.setText(CANCELLING_STAGE)
        self.cancelRequested.emit()

    def _show_elapsed(self):
        seconds = self._clock.elapsed() // MS_PER_SECOND
        self._elapsed.setText(f"{ELAPSED_PREFIX} {elapsed_text(seconds)}")

    def eventFilter(self, source, event):
        if source is self._covered and event.type() == QtCore.QEvent.Resize:
            self.setGeometry(self._covered.rect())
        return False

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), BACKDROP_COLOR)
        painter.end()
        super().paintEvent(event)
