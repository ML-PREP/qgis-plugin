"""Run a function off the GUI thread through QGIS's task manager.

The task shows in QGIS's status-bar task list, and QGIS cancels it on exit.
"""

import traceback

from qgis.core import Qgis, QgsApplication, QgsMessageLog, QgsTask
from qgis.PyQt.QtCore import pyqtSignal

LOG_TAG = "ML-PREP"

# A QgsTask subclass whose Python object is collected mid-run loses its run()
# override and crashes QGIS; hold every task until the manager is done with it.
_RUNNING = set()


class BackgroundTask(QgsTask):
    """Runs `work(task)` on a worker thread.

    Emits `succeeded(result)` or `failed(message)` on the GUI thread, and
    nothing once cancelled. `work` may poll `task.isCanceled()` to stop early;
    it must not touch widgets.
    """

    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, description, work):
        super().__init__(description, QgsTask.CanCancel)
        self._work = work
        self._result = None
        self._error = ""

    def run(self):
        try:
            self._result = self._work(self)
        except Exception as e:
            self._error = str(e) or type(e).__name__
            QgsMessageLog.logMessage(
                f"{self.description()} failed:\n{traceback.format_exc()}",
                LOG_TAG,
                Qgis.Warning,
            )
            return False
        return not self.isCanceled()

    def finished(self, is_successful):
        # The manager calls this for every task it ends, cancelled ones too.
        _RUNNING.discard(self)
        if self.isCanceled():
            return
        if is_successful:
            self.succeeded.emit(self._result)
        else:
            self.failed.emit(self._error)


def start(task):
    """Queue `task` on QGIS's task manager and return it."""
    _RUNNING.add(task)
    QgsApplication.taskManager().addTask(task)
    return task
