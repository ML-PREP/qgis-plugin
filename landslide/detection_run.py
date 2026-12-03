"""One landslide_worker.py run in a QProcess, so QGIS stays responsive.

The worker used to run through subprocess.run on the GUI thread, which froze
the whole QGIS window until detection finished. QProcess reports through the
Qt event loop instead, so no thread is needed.
"""

from qgis.PyQt.QtCore import QObject, QProcess, QProcessEnvironment, pyqtSignal

from .detection import stage_from_line

OUTPUT_ENCODING = "utf-8"
# How long stop() waits for a killed worker to exit.
STOP_WAIT_MS = 3000


def _process_environment(environment):
    result = QProcessEnvironment()
    for key, value in environment.items():
        result.insert(key, value)
    return result


def _decoded(data):
    return bytes(data).decode(OUTPUT_ENCODING, errors="replace")


class DetectionRun(QObject):
    """Runs the worker `command` without blocking the GUI thread.

    Emits `stage` for each STAGE line the worker prints, then exactly one of
    `succeeded` (the worker's whole stdout), `failed` (why, for the user) or
    `cancelled`.
    """

    stage = pyqtSignal(str)
    succeeded = pyqtSignal(str)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, command, environment, parent=None):
        super().__init__(parent)
        self._command = tuple(command)
        self._stdout = ""
        self._partial_line = ""  # stdout after the last newline
        self._stderr = ""
        self._is_cancelled = False
        self._is_stopped = False

        process = QProcess(self)
        process.setProcessEnvironment(_process_environment(environment))
        process.readyReadStandardOutput.connect(self._read_stdout)
        process.readyReadStandardError.connect(self._read_stderr)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_error)
        self._process = process

    @property
    def is_running(self):
        return self._process.state() != QProcess.NotRunning

    def start(self):
        self._process.start(self._command[0], list(self._command[1:]))

    def cancel(self):
        """Kill the worker; `cancelled` follows once it has exited."""
        if not self.is_running:
            return
        self._is_cancelled = True
        self._process.kill()

    def stop(self):
        """Kill the worker and wait for it, emitting nothing.

        For when the tab is going away and nothing is left to report to.
        """
        if self._is_stopped:
            return
        self._is_stopped = True
        for signal in (
            self._process.readyReadStandardOutput,
            self._process.readyReadStandardError,
            self._process.finished,
            self._process.errorOccurred,
        ):
            signal.disconnect()
        if self.is_running:
            self._process.kill()
            self._process.waitForFinished(STOP_WAIT_MS)

    def _read_stdout(self):
        text = _decoded(self._process.readAllStandardOutput())
        self._stdout += text
        *lines, self._partial_line = (self._partial_line + text).split("\n")
        for line in lines:
            stage = stage_from_line(line)
            if stage:
                self.stage.emit(stage)

    def _read_stderr(self):
        self._stderr += _decoded(self._process.readAllStandardError())

    def _on_finished(self, exit_code, exit_status):
        self._read_stdout()
        self._read_stderr()
        if self._is_cancelled:
            self.cancelled.emit()
        elif exit_status == QProcess.CrashExit:
            self.failed.emit(
                f"The detection worker stopped unexpectedly.\n{self._stderr}"
            )
        elif exit_code != 0:
            self.failed.emit(f"Process failed (exit code {exit_code}).\n{self._stderr}")
        else:
            self.succeeded.emit(self._stdout)

    def _on_error(self, error):
        # FailedToStart is never followed by finished(); every other error is,
        # and finished() reports it.
        if error != QProcess.FailedToStart:
            return
        self.failed.emit(
            f"Could not start the detection worker {self._command[0]}:\n"
            f"{self._process.errorString()}"
        )
