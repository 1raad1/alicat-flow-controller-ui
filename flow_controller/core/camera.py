"""Direct USB camera control: one STA worker, one replaceable decoded frame.

No desktop process, sockets, polling HTTP, or duplicate image decoders. Driver
calls never run on Qt's UI thread or the flow-acquisition worker.
"""
from __future__ import annotations

import ctypes
import math
import os
from pathlib import Path
import queue
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage


def empty_state():
    return dict(cameras=[], selected='', capabilities=[], properties=[],
                battery=None, workflow='', recording=False,
                bulb_active=False)


def _engine_factory():
    from ..infrastructure.digicam_engine import DccEngine
    return DccEngine()


class _Control:
    def __init__(self):
        self.commands = queue.Queue(maxsize=8)
        self.events = queue.Queue()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.cancel_workflow = threading.Event()
        self.desired_preview = False
        self.generation = 0
        self.fps = 10
        self.output = str(Path.home() / 'Pictures' / 'Flow Controller')
        self.image_lock = threading.Lock()
        self.image = None

    def emit(self, kind, value):
        self.events.put((kind, value))

    def clear_frame(self):
        with self.image_lock:
            self.image = None


class DirectCamera(QObject):
    frame_received = Signal(QImage)
    status_changed = Signal(str)
    error = Signal(str)
    busy_changed = Signal(bool)
    previewing_changed = Signal(bool)
    state_changed = Signal(dict)
    captured = Signal(str)
    action_finished = Signal(str, object)

    def __init__(self, parent=None, *, engine_factory=None):
        super().__init__(parent)
        self.state = empty_state()
        self.busy = False
        self.previewing = False
        self._factory = engine_factory or _engine_factory
        self._control = _Control()
        self._thread = None
        self._closing = False
        self._busy_since = None
        self._slow_reported = False
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._drain)

    def connect_camera(self):
        return self.action('connect')

    def select_camera(self, camera_id):
        self.stop_preview()
        return self.action('select', id=str(camera_id))

    def set_output_directory(self, path):
        value = str(path).strip()
        if not value:
            raise ValueError('Choose a photo output folder.')
        self._control.output = str(Path(value).expanduser().absolute())

    def set_fps(self, fps):
        fps = int(fps)
        if not 1 <= fps <= 30:
            raise ValueError('Preview rate must be between 1 and 30 FPS.')
        self._control.fps = fps

    def action(self, action_name, **params):
        name = action_name
        if self._closing:
            self.error.emit('Camera is closing.')
            return False
        if name == 'workflow_stop':
            self._control.cancel_workflow.set()
            self._control.wake.set()
            return True
        if self.busy or (self.state.get('workflow') and name != 'disconnect'):
            self.error.emit('Wait for the camera action, or stop the capture sequence first.')
            return False
        if name != 'connect' and (self._thread is None or not self._thread.is_alive()):
            self.error.emit('Discover and select a USB camera first.')
            return False
        if self.state.get('recording') and name in (
                'capture', 'capture_no_af', 'timelapse_start', 'bracket_start'):
            # A photo first stops live view and changes where the camera saves,
            # either of which can end or corrupt the recording under way.
            self.error.emit('Stop the video recording before taking a photo.')
            return False
        if name == 'disconnect':
            self.stop_preview()
            self._control.cancel_workflow.set()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=_camera_worker,
                args=(self._control, self._factory), name='USB camera', daemon=True)
            self._thread.start()
            self._timer.start()
        self._control.commands.put_nowait((name, params))
        self._set_busy(True)
        self._control.wake.set()
        return True

    def start_preview(self):
        if self._closing or not self.state.get('selected'):
            self.error.emit('Discover and select a USB camera first.')
            return False
        if 'LiveView' not in self.state.get('capabilities', []):
            self.error.emit('This camera does not support live view.')
            return False
        self._control.desired_preview = True
        self._control.wake.set()
        return True

    def stop_preview(self):
        self._control.desired_preview = False
        self._control.generation += 1
        self._control.clear_frame()
        self._set_previewing(False)
        self.frame_received.emit(QImage())
        self.status_changed.emit('Live view stopped')
        self._control.wake.set()

    def shutdown(self):
        """Request cleanup, without waiting on a USB driver in the Qt thread."""
        self._closing = True
        self.stop_preview()
        self._control.stop.set()
        self._control.wake.set()
        if self._thread is not None and self._thread.is_alive():
            return False
        self._drain()
        self._timer.stop()
        return True

    def _sync_timer_interval(self):
        active = self.previewing or self.busy or bool(self.state.get('workflow'))
        target = 33 if active else 150
        if self._timer.interval() != target:
            self._timer.setInterval(target)

    def _set_busy(self, busy):
        if self.busy != busy:
            self.busy = busy
            self._busy_since = time.monotonic() if busy else None
            self._slow_reported = False
            self._sync_timer_interval()
            self.busy_changed.emit(busy)

    def _set_previewing(self, previewing):
        previewing = bool(previewing)
        if self.previewing != previewing:
            self.previewing = previewing
            self._sync_timer_interval()
            self.previewing_changed.emit(previewing)

    def _drain(self):
        for _ in range(100):
            try:
                kind, value = self._control.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'state':
                self.state = value
                self._sync_timer_interval()
                self.state_changed.emit(value)
            elif kind == 'error':
                self.error.emit(value)
                self.status_changed.emit(value)
            elif kind == 'status':
                self.status_changed.emit(value)
            elif kind == 'captured':
                self.captured.emit(value)
            elif kind == 'finished':
                self._set_busy(False)
                self.action_finished.emit(*value)
            elif kind == 'failed':
                self._set_busy(False)
            elif kind == 'preview':
                generation, active = value
                if generation == self._control.generation:
                    self._set_previewing(active)
                    if not active:
                        self.frame_received.emit(QImage())
            elif kind == 'clear':
                self.frame_received.emit(QImage())
        with self._control.image_lock:
            image, self._control.image = self._control.image, None
        if image is not None and self._control.desired_preview:
            generation, decoded = image
            if generation == self._control.generation:
                self.frame_received.emit(decoded)
        if (self.busy and self._busy_since and not self._slow_reported
                and time.monotonic() - self._busy_since > 35):
            self._slow_reported = True
            self.status_changed.emit('Camera driver is still busy; flow control remains available.')
        if self._thread is not None and not self._thread.is_alive():
            self._timer.stop()


class _CameraWorker:
    """State machine owning the camera engine on its dedicated COM thread."""

    #: How long after a shot completes to wait for the file a camera set to
    #: save to this PC should send, in seconds.
    FILE_WAIT_S = 20.0

    def __init__(self, control, factory):
        self.control = control
        self.factory = factory
        self.engine = None
        self.live = False
        self.last_output = None
        self.workflow = None
        self.capture_waiting = False
        # Whether the shot under way has sent a file to this PC, and when to
        # stop waiting for one the camera said it would send.
        self.capture_file_seen = False
        self.file_deadline = None
        self.next_frame = 0.0
        self.last_good = 0.0
        self.last_error = 0.0

    def _snapshot(self):
        state = self.engine.snapshot() if self.engine is not None else empty_state()
        state['workflow'] = self.workflow['kind'] if self.workflow else ''
        self.control.emit('state', state)
        return state

    def _sync_output(self):
        if self.last_output != self.control.output:
            self.engine.execute('set_output', {'path': self.control.output})
            self.last_output = self.control.output

    def _end_workflow(self):
        old, self.workflow = self.workflow, None
        if old and old.get('restore') is not None and self.engine is not None:
            try:
                self.engine.execute('set_property', {'name': old['property'], 'value': old['restore']})
            except Exception as exc:
                self.control.emit('error', f'Could not restore bracket setting: {exc}')
        self.control.cancel_workflow.clear()
        self._snapshot()

    def _stop_live(self):
        try:
            if self.live and self.engine is not None:
                self.engine.execute('live_stop', {})
        finally:
            self.live = False
            self.control.clear_frame()
            self.control.emit('preview', (self.control.generation, False))
            self.control.emit('status', 'Live view stopped')

    def _trigger_capture(self, name, params):
        # Canon has a dedicated live-view shutter path. Suspend frame reads,
        # but leave that mode active when the selected image format supports it.
        if self.live:
            keep_live = (self.engine.capture_preserves_live_view()
                         if hasattr(self.engine, 'capture_preserves_live_view')
                         else self.engine.snapshot().get('capture_preserves_live_view', False))
        else:
            keep_live = False
        params = dict(params)
        if keep_live:
            params['live_view_capture'] = True
        elif self.live:
            self.engine.execute('live_stop', {})
            self.live = False
            self.control.emit('preview', (self.control.generation, False))
        self.capture_waiting = True
        # A photo still owed by the shot before stays owed: in a timelapse the
        # next shot would otherwise forgive every file that never came.
        self.capture_file_seen = False
        self.control.emit('status', 'Capturing photo…')
        try:
            return self.engine.execute(name, params)
        except Exception:
            self.capture_waiting = False
            self.control.desired_preview = False
            raise

    def _handle_command(self, name, params):
        c = self.control
        result = None
        succeeded = False
        try:
            if name == 'connect':
                if self.engine is None:
                    self.engine = self.factory()
                    self.engine.open()
                    self.last_output = None
                else:
                    self.engine.scan()
                result = self._snapshot()
                c.emit('status', f"{len(result['cameras'])} USB camera(s) found")
            elif name == 'disconnect':
                self._end_workflow()
                self._stop_live()
                self.engine.close()
                self.engine = None
                self.capture_waiting = False
                self.file_deadline = None
                result = self._snapshot()
                c.emit('status', 'USB camera disconnected')
            elif self.engine is None:
                raise RuntimeError('Discover a USB camera first.')
            elif name == 'select':
                self._stop_live()
                self.engine.select(params['id'])
                result = self._snapshot()
            elif name == 'refresh':
                result = self._snapshot()
            elif name in ('timelapse_start', 'bracket_start'):
                state = self.engine.snapshot()
                if not state.get('selected'):
                    raise ValueError('Select a camera before starting a capture sequence.')
                self.workflow = _new_workflow(name, params, state)
                result = self._snapshot()
            else:
                self._sync_output()
                result = (self._trigger_capture(name, params)
                          if name in ('capture', 'capture_no_af')
                          else self.engine.execute(name, params))
                if isinstance(result, dict) and isinstance(result.get('snapshot'), dict):
                    state = dict(result['snapshot'])
                    state['workflow'] = self.workflow['kind'] if self.workflow else ''
                    c.emit('state', state)
                else:
                    self._snapshot()
            succeeded = True
        except Exception as exc:
            c.emit('error', str(exc))
            if name == 'connect' and self.engine is not None:
                try:
                    self.engine.close()
                except Exception:
                    pass
                self.engine = None
                self._snapshot()
        finally:
            c.emit('finished' if succeeded else 'failed', (name, result))
        return self.engine is None and name in ('connect', 'disconnect')

    def _poll_events(self):
        c = self.control
        capture_changed = False
        completed_without_file = False
        for event in self.engine.poll_events():
            etype = event['type']
            if etype == 'captured':
                c.emit('captured', event['path'])
                c.emit('status', f"Photo saved: {event['path']}" + _late_note(event))
                capture_changed = True
                self.capture_file_seen = True
                self.file_deadline = None
                completed_without_file = False
                if self.workflow and self.workflow.get('waiting'):
                    self.workflow['received'] = True
            elif etype == 'capture_completed':
                capture_changed = True
                completed_without_file = not self.capture_file_seen
                self.capture_file_seen = False
                if self.workflow and self.workflow.get('waiting'):
                    self.workflow['received'] = True
            elif etype == 'keepalive_error':
                c.emit('error', event['message'])
            elif etype == 'error':
                c.emit('error', event['message'])
                capture_changed = True
                # The failure is reported, so this shot is accounted for: its
                # completion must not be read as a file that never came.
                self.capture_file_seen = True
                self.file_deadline = None
                completed_without_file = False
                if self.capture_waiting:
                    self.capture_waiting = False
                    c.desired_preview = False
                if self.workflow:
                    self._end_workflow()
            elif etype == 'connection':
                state = self._snapshot()
                if not state.get('selected'):
                    self.capture_waiting = False
                    self.file_deadline = None
                    c.desired_preview = False
                    c.generation += 1
                    self.live = False
                    c.clear_frame()
                    c.emit('preview', (c.generation, False))
                    if self.workflow:
                        self._end_workflow()
        if capture_changed:
            state = self._snapshot()
            if not state.get('busy', False):
                if self.capture_waiting:
                    self.last_good = time.monotonic()
                self.capture_waiting = False
            if completed_without_file:
                # The shot is done and no file came with it. A camera saving
                # to its own card sends none, so say where the photo is
                # instead of leaving the operator waiting for a transfer.
                if state.get('capture_in_ram'):
                    if self.file_deadline is None:
                        self.file_deadline = time.monotonic() + self.FILE_WAIT_S
                else:
                    c.emit('status', 'Photo taken. No file was sent to this PC, '
                                     'so it is on the camera card.')
        if self.file_deadline is not None and time.monotonic() > self.file_deadline:
            self.file_deadline = None
            c.emit('error', 'The camera finished the shot but sent no photo to this PC. '
                            'Check the camera, then capture again.')

    def _step_workflow(self, now):
        wf = self.workflow
        if not wf:
            return
        if wf.get('waiting'):
            busy_now = (self.engine.is_busy() if hasattr(self.engine, 'is_busy')
                        else self.engine.snapshot().get('busy', False))
            if wf.get('received') and not busy_now:
                wf['waiting'] = False
                if wf['done'] >= wf['count']:
                    self._end_workflow()
                    return
                wf['next'] = now + wf['interval']
            elif now - wf['triggered_at'] > 60:
                raise RuntimeError('Capture sequence stopped: camera did not complete the shot within 60 seconds.')
        if self.workflow and not self.workflow.get('waiting') and now >= self.workflow['next']:
            wf = self.workflow
            self._sync_output()
            if wf['kind'] == 'bracket':
                self.engine.execute('set_property', {
                    'name': wf['property'], 'value': wf['values'][wf['done']]})
            self._trigger_capture('capture' if wf['autofocus'] else 'capture_no_af',
                                  {'autofocus_before_capture': wf['autofocus']})
            wf['done'] += 1
            wf['waiting'] = True
            wf['received'] = False
            wf['triggered_at'] = time.monotonic()
            self.control.emit('status', f"Capture sequence: {wf['done']}/{wf['count']} shots triggered")

    def _sync_live_view(self):
        c = self.control
        if c.desired_preview and not self.live and not self.capture_waiting:
            generation = c.generation
            self.engine.execute('live_start', {})
            self.live = True
            self.last_good = time.monotonic()
            c.emit('preview', (generation, True))
            if c.desired_preview and generation == c.generation:
                c.emit('status', 'Live view started')
        if not c.desired_preview and self.live:
            self._stop_live()

    def _read_preview_frame(self, now):
        c = self.control
        if not (self.live and c.desired_preview and not self.capture_waiting and now >= self.next_frame):
            return
        generation = c.generation
        data = self.engine.frame()
        if data:
            if len(data) > 12 * 1024 * 1024:
                raise ValueError('Camera preview exceeded the 12 MB frame limit.')
            image = QImage.fromData(data)
            if image.isNull():
                raise ValueError('Camera returned an invalid preview image.')
            with c.image_lock:
                c.image = (generation, image)
            self.last_good = time.monotonic()
        elif now - self.last_good > 3:
            c.clear_frame()
            c.emit('clear', None)
            if now - self.last_error > 3:
                self.last_error = now
                c.emit('status', 'No live frame received for 3 seconds')
        self.next_frame = time.monotonic() + 1.0 / c.fps

    def _tick_engine(self):
        c = self.control
        try:
            # Keep camera timers serviced even if the output folder remains
            # unavailable and its setup fails on every retry.
            self.engine.pump()
            # Physical shutter presses also produce transfer events, so apply
            # the destination before draining those events.
            self._sync_output()
            self._poll_events()
            self._sync_live_view()
            now = time.monotonic()
            self._step_workflow(now)
            self._read_preview_frame(now)
        except Exception as exc:
            if self.workflow:
                self._end_workflow()
            c.clear_frame()
            c.emit('clear', None)
            now = time.monotonic()
            if now - self.last_error > 2:
                self.last_error = now
                c.emit('error', str(exc))
            if c.desired_preview and not self.live:
                c.desired_preview = False
            self.next_frame = now + 1

    def run(self):
        c = self.control
        initialised_com = False
        try:
            if os.name == 'nt':
                result = ctypes.windll.ole32.CoInitializeEx(None, 2)
                if result not in (0, 1):
                    raise RuntimeError(f'Could not initialise the USB camera thread (COM {result}).')
                initialised_com = True
            while not c.stop.is_set():
                if c.cancel_workflow.is_set():
                    self._end_workflow()
                    c.emit('status', 'Capture sequence stopped')
                try:
                    name, params = c.commands.get_nowait()
                except queue.Empty:
                    name = None
                if name is not None and self._handle_command(name, params):
                    break
                if self.engine is not None:
                    self._tick_engine()
                wait_s = (0.2 if self.engine is None else
                          0.02 if (self.live or self.capture_waiting or self.workflow or not c.commands.empty())
                          else 0.1)
                c.wake.wait(wait_s)
                c.wake.clear()
        except Exception as exc:
            c.emit('error', str(exc))
            c.emit('failed', ('connect', None))
        finally:
            if self.engine is not None:
                for cleanup in (self._end_workflow, self._stop_live, self.engine.close):
                    try:
                        cleanup()
                    except Exception as exc:
                        c.emit('error', f'Camera cleanup failed: {exc}')
            c.emit('state', empty_state())
            if initialised_com:
                ctypes.windll.ole32.CoUninitialize()


def _late_note(event):
    """Where a photo that took over five seconds was held up, or ''."""
    announced, transfer = event.get('announced_s'), event.get('transfer_s')
    if announced is None or transfer is None or announced + transfer < 5:
        return ''
    return (f' (the camera offered it {announced:.0f} s after the shot; '
            f'copying took {transfer:.0f} s)')


def _camera_worker(control, factory):
    _CameraWorker(control, factory).run()


def _new_workflow(name, params, state):
    autofocus = bool(params.get('autofocus', True))
    if not autofocus and 'CaptureNoAf' not in state.get('capabilities', []):
        raise ValueError('This camera does not support capture without autofocus.')
    if name == 'timelapse_start':
        interval = float(params.get('interval', 5))
        count = int(params.get('count', 10))
        if not math.isfinite(interval) or interval < 0.5 or not 1 <= count <= 10000:
            raise ValueError('Use at least 0.5 seconds between shots and 1–10000 shots.')
        return dict(kind='timelapse', count=count, interval=interval, done=0,
                    next=time.monotonic(), autofocus=autofocus)
    prop = next((p for p in state['properties'] if p['name'] == params.get('property')), None)
    values = list(params.get('values', []))
    if (not prop or prop.get('readonly') or not 1 <= len(values) <= 100
            or any(v not in prop['values'] for v in values)):
        raise ValueError('Choose a writable camera setting and supported bracket values.')
    return dict(kind='bracket', count=len(values), values=values,
                property=prop['name'], restore=prop['value'], interval=1,
                done=0, next=time.monotonic(), autofocus=autofocus)
