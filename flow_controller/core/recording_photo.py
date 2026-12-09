"""Optional, asynchronous burner photos: one as a data log starts, and one as
each Bayesian measurement window starts.

Both are extras.  A photo that cannot be taken is reported and skipped; it
never stops the log or the window it was for.
"""

import time

from PySide6.QtCore import QObject, QSettings, QTimer


class RecordingPhoto(QObject):
    #: A log and a window that start together (a LabVIEW trigger starts both)
    #: share one photo.  Requests further apart than this, in seconds, are
    #: two photos, and the second waits for the first to finish transferring.
    JOIN_S = 2.0

    def __init__(self, session, camera, *, clock=time.monotonic):
        super().__init__(session)
        self.session = session
        self.camera = camera
        self.preferences = QSettings('FlowController', 'Camera')
        self.enabled = self.preferences.value('photo_on_recording', False, type=bool)
        self.window_enabled = self.preferences.value('photo_on_window', False, type=bool)
        self._pending_log = None
        self._pending_window = None     # (label, saved, failed)
        self._requested = 0.0
        self._clock = clock
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(60000)
        self._timeout.timeout.connect(
            lambda: self._failed('No photo transfer was confirmed within 60 seconds.'))
        session.logging_changed.connect(self._logging_changed)
        camera.captured.connect(self._captured)
        camera.error.connect(self._failed)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.preferences.setValue('photo_on_recording', self.enabled)

    def set_window_enabled(self, enabled):
        self.window_enabled = bool(enabled)
        self.preferences.setValue('photo_on_window', self.window_enabled)

    # -- asking the camera ----------------------------------------------
    def _joining(self, other_pending):
        """Whether a request made now shares the photo already under way."""
        return other_pending and self._clock() - self._requested <= self.JOIN_S

    def _reason(self, mine_pending, other_pending, mine):
        """Why no photo can be taken now, or '' when one can."""
        state = self.camera.state
        if mine_pending:
            return f'the previous {mine} photo is still transferring'
        if other_pending:
            return ('' if self._joining(True)
                    else 'the previous photo is still transferring')
        if not state.get('selected'):
            return 'connect and select a camera in the Camera tab first'
        if (self.camera.busy or state.get('workflow')
                or state.get('recording') or state.get('bulb_active')):
            return 'the camera is busy'
        return ''

    def _capture(self):
        """Ask the camera for one photo.  Returns whether it accepted."""
        state = self.camera.state
        self._requested = self._clock()
        self._timeout.start()
        params = {}
        if 'CaptureInRam' in state.get('capabilities', []) and 'capture_in_ram' in state:
            params['capture_in_ram'] = bool(state['capture_in_ram'])
        return bool(self.camera.action('capture', **params))

    # -- a data log -----------------------------------------------------
    def _logging_changed(self, active, path):
        if not active or not self.enabled:
            return
        window_pending = self._pending_window is not None
        reason = self._reason(self._pending_log is not None, window_pending,
                              'recording')
        if reason:
            self.session._log(f'Burner photo skipped for {path}: {reason}. Data logging continues.')
            return
        self._pending_log = str(path)
        if not window_pending and not self._capture():
            self._failed('The camera did not accept the capture request.')
        elif self._pending_log is not None:
            self.session._log(f'Burner photo requested for {path}.')

    # -- a measurement window -------------------------------------------
    def request_window(self, label, saved, failed):
        """Ask for the photo of one measurement window.

        Returns '' when a photo is on its way, and otherwise the reason there
        will be none.  Later exactly one of ``saved(path)`` and
        ``failed(message)`` is called.
        """
        log_pending = self._pending_log is not None
        reason = self._reason(self._pending_window is not None, log_pending,
                              'test')
        if reason:
            return reason
        if not log_pending and not self._capture():
            self._timeout.stop()
            return 'the camera did not accept the capture request'
        self._pending_window = (str(label), saved, failed)
        return ''

    # -- the camera's answer --------------------------------------------
    def _captured(self, path):
        log, window = self._clear()
        if log is not None:
            self.session._log(f'Burner photo for {log} saved: {path}')
        if window is not None:
            window[1](str(path))

    def _failed(self, message):
        log, window = self._clear()
        if log is not None:
            self.session._log(
                f'Burner photo failed for {log}: {message} Data logging continues.')
        if window is not None:
            window[2](str(message))

    def _clear(self):
        """Forget what was being waited for, and return it."""
        self._timeout.stop()
        waiting = self._pending_log, self._pending_window
        self._pending_log = self._pending_window = None
        return waiting
