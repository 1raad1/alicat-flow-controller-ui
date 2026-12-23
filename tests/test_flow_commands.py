"""The last thing asked of a controller is what it gets, and what is shown is current.

Four ways a flow could be other than the operator had last asked for, or a
reading other than the rig's: a ramp writing over a typed setpoint, a new
connection repeating the setpoints of the old one, a restart undoing a setpoint
whose reply was lost, and an old reading left on screen as if it were live.
"""

import asyncio
import os
import threading
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from flow_controller.core.ramps import RampLeg, RampRunner
from flow_controller.core.sequence import HOLD, Keyframe, Sequence, Track
from flow_controller.core.session import (
    MODE_STAGED, STALE_AFTER_PASSES, FlowSession)
from flow_controller.ui.qt_operation_tab import OperationTab


def reading(flow, setpoint=None):
    return {'flow': flow, 'sp': flow if setpoint is None else setpoint,
            'press': 14.7, 'temp': 21.0}


BLANK = {'flow': None, 'sp': None, 'press': None, 'temp': None}


class Gate:
    """A ramp's sleep: each step waits here until the test lets it go."""

    def __init__(self):
        self.reached = threading.Semaphore(0)
        self.go = threading.Semaphore(0)

    def __call__(self, _interval):
        self.reached.release()
        self.go.acquire(timeout=5.0)

    def wait(self, test):
        test.assertTrue(self.reached.acquire(timeout=5.0), 'no step was taken')

    def open(self):
        self.go.release(1000)


class SessionCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(self.session.shutdown)
        # The operator's own per-unit settings must not reach these tests.
        self.session.unit_prefs = {}
        self.session.selection = {
            'A': ('NH3', 'Zone 1'), 'B': ('H2', 'Zone 1'), 'C': ('Air', 'Zone 1')}
        self.session.assignments.update(
            nh3_rich='A', h2_rich='B', rich_air='C')
        self.session.controllers_connected = True
        self.session.is_monitoring = True

    def queued(self):
        items = []
        while not self.session.setpoint_queue.empty():
            items.append(self.session.setpoint_queue.get_nowait())
        return items


class TypedSetpointDuringARampTests(SessionCase):
    def setUp(self):
        super().setUp()
        self.gate = Gate()
        self.addCleanup(self.gate.open)
        self.session._ramps = RampRunner(
            self.session._emit_ramp_setpoint, log=lambda _message: None,
            sleep=self.gate)

    def finish(self):
        self.gate.open()
        for thread in threading.enumerate():
            if thread.name.startswith('ramp-'):
                thread.join(5.0)
                self.assertFalse(thread.is_alive())

    def test_a_typed_zero_is_the_last_word_on_a_line_that_was_ramping(self):
        self.session.unit_prefs = {'A': {'ramp_off': True}}
        self.assertTrue(self.session.start_ramp('nh3_rich', 10.0, 4, 0.5))
        self.gate.wait(self)
        self.assertTrue(self.session.set_role_setpoint('nh3_rich', 0.0))
        self.finish()
        self.assertEqual(self.queued(), [('A', 2.5), ('A', 0.0)])
        self.assertFalse(self.session.ramp_active('nh3_rich'))

    def test_a_setpoint_typed_in_pre_ignition_takes_only_its_own_line(self):
        self.session.operating_mode = MODE_STAGED
        self.session.unit_prefs = {unit: {'ramp_off': True} for unit in 'ABC'}
        self.session.set_targets(
            {'nh3_rich': 10.0, 'h2_rich': 20.0, 'rich_air': 40.0})
        self.assertTrue(self.session.ready_ignition(0.5, 0.5, 2, 0.5))
        self.gate.wait(self)
        self.assertTrue(self.session.set_role_setpoint('h2_rich', 0.0))
        self.finish()
        sent = {'A': [], 'B': [], 'C': []}
        for unit, value in self.queued():
            sent[unit].append(value)
        self.assertEqual(sent, {'A': [2.5, 5.0, 5.0], 'B': [5.0, 0.0],
                                'C': [10.0, 20.0, 20.0]})

    def test_a_ramped_setpoint_also_takes_the_line_from_pre_ignition(self):
        self.session.operating_mode = MODE_STAGED
        self.session.set_targets({'nh3_rich': 10.0, 'h2_rich': 20.0})
        self.assertTrue(self.session.ready_ignition(0.5, 0.5, 2, 0.5))
        self.gate.wait(self)
        self.queued()
        self.assertTrue(
            self.session.set_role_setpoint('h2_rich', 1.0, seconds=1.0))
        self.finish()
        self.assertEqual([value for unit, value in self.queued() if unit == 'B'],
                         [0.5, 1.0, 1.0])

    def test_a_replay_takes_its_lines_from_a_ramp(self):
        self.assertTrue(self.session.start_ramp('nh3_rich', 10.0, 4, 0.5))
        self.assertTrue(self.session.start_ramp('h2_rich', 10.0, 4, 0.5))
        self.gate.wait(self)
        self.gate.wait(self)
        self.assertTrue(self.session.start_replay(Sequence(tracks=[Track(
            key='nh3_rich', label='NH3', keyframes=[
                Keyframe(0.0, 1.0, HOLD), Keyframe(60.0, 1.0, HOLD)])])))
        self.session._replay_timer.stop()
        self.assertEqual(self.session._ramps.active, {'h2_rich'})
        self.queued()
        self.finish()
        self.assertEqual({unit for unit, _value in self.queued()}, {'B'})


class RampRunnerReleaseTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.gate = Gate()
        self.addCleanup(self.gate.open)
        self.runner = RampRunner(
            lambda unit, value: self.sent.append((unit, value)), sleep=self.gate)

    def test_the_last_line_released_ends_the_ramp(self):
        done = []
        finished = threading.Event()
        self.runner.start(
            'ignition', [RampLeg('A', 0.0, 4.0), RampLeg('B', 0.0, 8.0)], 2, 0.5,
            on_done=lambda completed: (done.append(completed), finished.set()))
        self.gate.wait(self)
        self.assertEqual(self.runner.release('A'), ['ignition'])
        self.assertTrue(self.runner.is_active('ignition'))
        self.assertEqual(self.runner.release('A'), [])
        self.assertEqual(self.runner.release('B'), ['ignition'])
        self.assertFalse(self.runner.is_active('ignition'))
        self.gate.open()
        self.assertTrue(finished.wait(5.0))
        self.assertEqual(done, [False])
        self.assertEqual(self.sent, [('A', 2.0), ('B', 4.0)])

    def test_a_ramp_takes_its_lines_from_a_ramp_of_another_name(self):
        self.runner.start('ch4_pilot', [RampLeg('A', 0.0, 4.0)], 2, 0.5)
        self.gate.wait(self)
        self.runner.start('ignition', [RampLeg('A', 2.0, 8.0)], 2, 0.5)
        self.assertEqual(self.runner.active, {'ignition'})

    def test_no_step_can_follow_a_release_that_has_returned(self):
        """The step is decided on and sent as one act, not two."""
        inside = threading.Event()
        carry_on = threading.Event()

        def emit(unit, value):
            inside.set()
            carry_on.wait(5.0)
            self.sent.append((unit, value))

        runner = RampRunner(emit, sleep=self.gate)
        runner.start('ch4_pilot', [RampLeg('A', 0.0, 4.0)], 1, 0.5)
        self.assertTrue(inside.wait(5.0))

        def typed_zero():
            runner.release('A')
            self.sent.append(('A', 0.0))

        typing = threading.Thread(target=typed_zero, daemon=True)
        typing.start()
        typing.join(0.1)
        self.assertTrue(typing.is_alive())
        carry_on.set()
        typing.join(5.0)
        self.gate.open()
        self.assertEqual(self.sent, [('A', 4.0), ('A', 0.0)])


class Controller:
    """Takes a setpoint, then answers, stays silent or refuses."""

    def __init__(self, error=None):
        self.error = error
        self.writes = []

    async def set_flow_rate(self, value):
        self.writes.append(value)
        if self.error is not None:
            raise self.error

    async def get(self):
        return {'setpoint': self.writes[-1]}


class RememberedSetpointTests(SessionCase):
    def write(self, value, error):
        self.assertTrue(self.session.queue_setpoint('A', value))
        asyncio.run(self.session._write_pending_setpoints(
            {'A': Controller(error)}, {'A': 0}))

    def restored(self):
        controller = Controller()
        asyncio.run(self.session._restore_setpoints({'A': controller}))
        return controller.writes

    def test_a_restart_keeps_a_zero_whose_reply_was_lost(self):
        for error in (asyncio.TimeoutError(), OSError('Could not set setpoint.')):
            with self.subTest(error=type(error).__name__):
                self.session._last_sp['A'] = 7.0
                self.write(0.0, error)
                self.assertEqual(self.restored(), [0.0])

    def test_a_restart_keeps_a_rise_that_timed_out_but_not_a_refused_one(self):
        self.session._last_sp['A'] = 3.0
        self.write(5.0, OSError('Could not set setpoint.'))
        self.assertEqual(self.restored(), [3.0])
        self.write(5.0, asyncio.TimeoutError())
        self.assertEqual(self.restored(), [5.0])

    def test_a_lost_reply_does_not_undo_a_zero_in_progress(self):
        self.session._last_sp['A'] = 0.0
        self.assertTrue(self.session.queue_setpoint('A', 5.0))
        session = self.session

        class ZeroedMeanwhile(Controller):
            async def set_flow_rate(self, value):
                session._zero_locked_units.add('A')
                raise asyncio.TimeoutError()

        asyncio.run(session._write_pending_setpoints(
            {'A': ZeroedMeanwhile()}, {'A': 0}))
        self.assertEqual(session._last_sp['A'], 0.0)

    def test_a_new_connection_does_not_repeat_the_old_setpoints(self):
        self.session._last_sp.update(A=7.0, B=2.0)
        self.session.is_monitoring = False
        self.session.disconnect_all()
        with patch.object(self.session, 'start_monitoring') as start:
            self.session._finish_connect(SimpleNamespace(result=lambda: (
                {unit: {'gas': 'N2'} for unit in 'ABC'}, {})))
        start.assert_called_once_with()
        self.assertEqual(self.restored(), [0.0])

    def test_a_connection_that_failed_changes_nothing_that_is_remembered(self):
        self.session._last_sp['A'] = 7.0
        self.session._finish_connect(SimpleNamespace(result=lambda: (
            {'A': {'gas': 'NH3'}}, {'B': 'no reply'})))
        self.assertEqual(self.session._last_sp, {'A': 7.0})

    def test_reconnect_and_stopping_the_monitor_still_restore(self):
        self.session._last_sp['A'] = 7.0
        with patch.object(self.session, '_start_monitor_task', return_value=True), \
                patch.object(self.session, '_begin_serial_restart'):
            self.session.restart_connection()
            self.session._resume_after_restart(
                SimpleNamespace(result=lambda: None))
            self.assertEqual(self.restored(), [7.0])
            self.session.stop_monitoring()
            self.assertTrue(self.session.start_monitoring('COM_TEST'))
            self.assertEqual(self.restored(), [7.0])


class CurrentReadingTests(SessionCase):
    def publish(self, **samples):
        good = {unit for unit, sample in samples.items() if sample is not BLANK}
        self.session._publish_pass(datetime.now(), samples, good)

    def test_one_missed_pass_keeps_a_reading_and_the_next_takes_it_away(self):
        self.publish(A=reading(5.0), B=reading(2.0))
        for missed in range(1, STALE_AFTER_PASSES + 1):
            self.publish(A=BLANK, B=reading(2.0))
            self.assertEqual('A' in self.session.displayed_samples(),
                             missed < STALE_AFTER_PASSES)
        self.assertIn('B', self.session.displayed_samples())
        # Control code still has the last real flow to start a ramp from.
        self.assertEqual(self.session.flow_for_role('nh3_rich'), 5.0)
        self.publish(A=reading(4.0), B=reading(2.0))
        self.assertEqual(self.session.displayed_samples()['A']['flow'], 4.0)

    def test_nothing_is_current_once_the_monitor_stops(self):
        self.publish(A=reading(5.0))
        self.session.stop_monitoring()
        self.assertEqual(self.session.displayed_samples(), {})
        # Nor when it runs again, until a controller has answered.
        self.session.is_monitoring = True
        self.assertEqual(self.session.displayed_samples(), {})

    def test_the_operation_page_dashes_what_is_no_longer_known(self):
        self.session.combustion_prefs = {
            **self.session.combustion_prefs, 'live': True}
        self.session.operating_mode = MODE_STAGED
        tab = OperationTab(self.session)
        self.addCleanup(tab.close)
        tab.show()
        everything = dict(A=reading(5.0), B=reading(2.0), C=reading(40.0))
        self.publish(**everything)
        shown = tab._cards['A']._flow.text()
        phi = tab._combustion['phi1']
        self.assertIn('5.000', shown)
        self.assertNotEqual(phi.value.text(), '--')
        total = next(iter(tab._stage_headers.values()))._summary
        self.assertRegex(total.text(), r'fuel +7\.00 +air +40\.00')

        for _ in range(STALE_AFTER_PASSES):
            self.publish(**{**everything, 'A': BLANK})
        self.assertNotIn('5.000', tab._cards['A']._flow.text())
        self.assertIn('2.000', tab._cards['B']._flow.text())
        self.assertEqual(phi.value.text(), '--')
        self.assertRegex(total.text(), r'fuel +-- +air +40\.00')

        self.publish(**everything)
        self.assertIn('5.000', tab._cards['A']._flow.text())
        self.session.stop_monitoring()
        for unit in 'ABC':
            self.assertNotRegex(tab._cards[unit]._flow.text(), r'\d')
        self.assertEqual(phi.value.text(), '--')


if __name__ == '__main__':
    unittest.main()
