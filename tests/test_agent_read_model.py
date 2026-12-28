from datetime import datetime
from types import SimpleNamespace
import unittest

from flow_controller.core.agent_read_model import build_snapshot
from flow_controller.core.session import FlowSession
from flow_controller.domain.rql import AutoCalcRequest, FULL_RQL


def sample(flow, sp, *, press=14.7, temp=20.0):
    return {
        'flow': flow, 'sp': sp, 'press': press, 'temp': temp,
        'internal_error': None, 'valve_drives': (),
    }


class SnapshotTests(unittest.TestCase):
    def test_snapshot_copies_role_assignment_telemetry_and_policies(self):
        session = SimpleNamespace(
            _live_samples={'A': sample(1.25, 1.5)},
            assignments={'nh3_rich': 'A', 'h2_rich': None, 'nh3_lean': None,
                         'h2_lean': None, 'nh3_pilot': None,
                         'h2_pilot': None, 'ch4_pilot': None,
                         'rich_air': None, 'lean_air': None},
            custom_assignments={'B': 'custom_B'},
            selection={'A': ('NH3', 'Zone 1'), 'B': ('Air', 'General')},
            unit_prefs={'A': {'full_scale': 5.0, 'ramp': 0.2},
                        'B': {'ramp_off': True, 'max_flow': 3.0}},
            controllers_connected=True, is_connecting=False, is_monitoring=True,
            port='COM7', baudrate=57600, poll_interval_s=0.1,
            _latest_timestamp=datetime(2026, 8, 26, 12, 30),
        )

        snapshot = build_snapshot(session)

        self.assertTrue(snapshot['connection']['connected'])
        self.assertEqual(snapshot['connection']['latest_sample_at'],
                         '2026-08-26T12:30:00')
        self.assertEqual(snapshot['assignments']['nh3_rich'], 'A')
        self.assertEqual(snapshot['roles']['nh3_rich']['assignment'],
                         {'gas': 'NH3', 'zone': 'Zone 1'})
        self.assertEqual(snapshot['telemetry']['A']['pressure'], 14.7)
        self.assertEqual(snapshot['units']['A']['ramp_policy']['effective_rate'], 0.2)
        self.assertTrue(snapshot['units']['B']['ramp_policy']['disabled'])
        self.assertEqual(snapshot['declared_limits'], {'B': 3.0})

        snapshot['units']['A']['telemetry']['flow'] = 999.0
        self.assertEqual(session._live_samples['A']['flow'], 1.25)

    def test_full_scale_is_not_misrepresented_as_a_command_limit(self):
        session = SimpleNamespace(
            _live_samples={}, assignments={}, custom_assignments={},
            selection={'A': ('Air', 'General')},
            unit_prefs={'A': {'full_scale': 50.0}},
            controllers_connected=False, is_connecting=False, is_monitoring=False,
            port=None, baudrate=57600, poll_interval_s=0.0,
            _latest_timestamp=None,
        )
        snapshot = build_snapshot(session)
        self.assertEqual(snapshot['units']['A']['display_full_scale'], 50.0)
        self.assertIsNone(snapshot['units']['A']['command_max_flow'])
        self.assertEqual(snapshot['declared_limits'], {})

    def test_snapshot_preserves_a_current_failed_read_as_missing(self):
        session = SimpleNamespace(
            _live_samples={'A': sample(4.0, 4.0)},
            _latest_samples={'A': sample(None, None)}, assignments={},
            custom_assignments={}, selection={'A': ('Air', 'General')},
            unit_prefs={}, controllers_connected=True, is_connecting=False,
            is_monitoring=True, port='COM1', baudrate=57600,
            poll_interval_s=0.0, _latest_timestamp=None,
        )
        snapshot = build_snapshot(session)
        self.assertIsNone(snapshot['telemetry']['A']['flow'])
        self.assertIsNone(snapshot['telemetry']['A']['setpoint'])

    def test_snapshot_includes_last_combustion_condition_and_targets(self):
        request = AutoCalcRequest(
            power_kw=12.0, h2_fraction=0.4, phi_stage1=0.8,
            phi_global=0.6, split_rich=0.75)
        session = SimpleNamespace(
            _live_samples={}, assignments={}, custom_assignments={},
            selection={}, unit_prefs={}, controllers_connected=True,
            is_connecting=False, is_monitoring=True, port='COM1',
            baudrate=57600, poll_interval_s=0.1, _latest_timestamp=None,
            autocalc_request=request, autocalc_available=True,
            autocalc_config=FULL_RQL,
            target_flows={'rich_air': 4.5}, operating_mode='staged',
            phi_values=lambda: (0.79, 0.41, 0.59),
        )

        combustion = build_snapshot(session)['combustion']

        self.assertEqual(combustion['last_condition']['phi_stage1'], 0.8)
        self.assertEqual(combustion['prepared_targets'], {'rich_air': 4.5})
        self.assertEqual(combustion['live_phi']['stage2'], 0.41)


class FlowSessionReadApiTests(unittest.TestCase):
    def test_session_exposes_a_copied_snapshot(self):
        session = FlowSession(worker=SimpleNamespace(shutdown=lambda: None))
        self.addCleanup(session.shutdown)
        session.assignments['nh3_rich'] = 'A'
        session.selection = {'A': ('NH3', 'Zone 1')}
        session.unit_prefs = {'A': {'ramp': 0.5}}
        session._live_samples = {'A': sample(1.0, 1.0)}

        snapshot = session.read_snapshot()

        self.assertEqual(snapshot['units']['A']['ramp_policy']['effective_rate'], 0.5)


if __name__ == '__main__':
    unittest.main()
