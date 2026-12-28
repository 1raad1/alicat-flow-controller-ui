"""A copied, read-only snapshot of the rig for the optimiser to record.

This module deliberately has no Qt, serial, or controller dependency.  It turns
the state already owned by :class:`FlowSession` into JSON-compatible data, so
a caller can read the rig without a route to the session's command queues.
"""

from __future__ import annotations

from datetime import datetime
import math

from ..domain import roles


TELEMETRY_FIELDS = {
    'flow': 'flow',
    'setpoint': 'sp',
    'pressure': 'press',
    'temperature': 'temp',
}


def _finite_or_none(value):
    """Return a JSON-safe finite float, preserving a missing reading."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _timestamp(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return None


def _command_limit(session, unit):
    """Read a future command ceiling without creating one in Step 1.

    The application currently has no command ceiling.  Supporting the optional
    accessor and a pre-existing ``max_flow`` record makes the read model
    forwards-compatible while keeping this step entirely non-mutating.
    """
    getter = getattr(session, 'max_flow_for', None)
    if callable(getter):
        return _finite_or_none(getter(unit))
    record = getattr(session, 'unit_prefs', {}).get(unit, {})
    return _finite_or_none(record.get('max_flow'))


def build_snapshot(session):
    """Return a copied, JSON-compatible description of the current rig.

    ``session`` is duck-typed so tests and a future headless runner can supply
    a small fake.  ``full_scale`` is exposed as display metadata, never as a
    command ceiling; the separately named ``command_max_flow`` remains ``None``
    until the command-ceiling feature is deliberately introduced.
    """
    # ``_latest_samples`` represents this polling pass, including intentional
    # blanks after a failed read.  Falling back to the display cache preserves
    # a useful snapshot before the first complete pass, but never turns a
    # current failed read into a falsely fresh value once monitoring is live.
    live_samples = (getattr(session, '_latest_samples', {}) or
                    getattr(session, '_live_samples', {}) or {})
    assignments = dict(getattr(session, 'assignments', {}) or {})
    custom = dict(getattr(session, 'custom_assignments', {}) or {})
    selection = dict(getattr(session, 'selection', {}) or {})
    prefs = getattr(session, 'unit_prefs', {}) or {}

    units = set(live_samples) | set(selection) | set(prefs) | set(custom)
    units.update(unit for unit in assignments.values() if unit)
    role_for_unit = {unit: role for role, unit in assignments.items() if unit}
    role_for_unit.update({unit: role for unit, role in custom.items()})

    telemetry = {}
    unit_records = {}
    for unit in sorted(units):
        sample = live_samples.get(unit, {}) or {}
        readings = {
            public: _finite_or_none(sample.get(sample_key))
            for public, sample_key in TELEMETRY_FIELDS.items()
        }
        telemetry[unit] = readings
        gas, zone = selection.get(unit, (None, None))
        record = prefs.get(unit, {}) or {}
        ramp_off = bool(record.get('ramp_off'))
        ramp = _finite_or_none(record.get('ramp'))
        limit = _command_limit(session, unit)
        unit_records[unit] = {
            'role': role_for_unit.get(unit),
            'assignment': {'gas': gas, 'zone': zone},
            'telemetry': dict(readings),
            'ramp_policy': {
                'declared_rate': ramp,
                'disabled': ramp_off,
                'effective_rate': None if ramp_off else ramp,
                'role_requires_minimum_ramp': role_for_unit.get(unit) in roles.RAMP_KEYS,
            },
            'display_full_scale': _finite_or_none(record.get('full_scale')),
            'command_max_flow': limit,
        }

    role_records = {}
    for role, label in roles.ROLES:
        unit = assignments.get(role)
        gas, zone = selection.get(unit, (None, None)) if unit else (None, None)
        role_records[role] = {
            'label': label,
            'unit': unit,
            'assignment': {'gas': gas, 'zone': zone},
        }

    connection = {
        'connected': bool(getattr(session, 'controllers_connected', False)),
        'connecting': bool(getattr(session, 'is_connecting', False)),
        'monitoring': bool(getattr(session, 'is_monitoring', False)),
        'port': getattr(session, 'port', None),
        'baudrate': getattr(session, 'baudrate', None),
        'poll_interval_s': _finite_or_none(getattr(session, 'poll_interval_s', None)),
        'latest_sample_at': _timestamp(getattr(session, '_latest_timestamp', None)),
    }
    request = getattr(session, 'autocalc_request', None)
    condition = None
    if request is not None:
        condition = {
            'power_kw': _finite_or_none(getattr(request, 'power_kw', None)),
            'h2_fraction': _finite_or_none(
                getattr(request, 'h2_fraction', None)),
            'phi_stage1': _finite_or_none(
                getattr(request, 'phi_stage1', None)),
            'phi_global': _finite_or_none(
                getattr(request, 'phi_global', None)),
            'stage1_split': _finite_or_none(
                getattr(request, 'split_rich', None)),
        }
    try:
        phi_stage1, phi_stage2, phi_global = session.phi_values()
        live_phi = {
            'stage1': _finite_or_none(phi_stage1),
            'stage2': _finite_or_none(phi_stage2),
            'global': _finite_or_none(phi_global),
        }
    except (AttributeError, TypeError, ValueError):
        live_phi = {'stage1': None, 'stage2': None, 'global': None}
    return {
        'captured_at': connection['latest_sample_at'],
        'connection': connection,
        'assignments': assignments,
        'roles': role_records,
        'telemetry': telemetry,
        'units': unit_records,
        # Sparse by design: absent means no command limit has been declared.
        'declared_limits': {
            unit: record['command_max_flow'] for unit, record in unit_records.items()
            if record['command_max_flow'] is not None
        },
        'combustion': {
            'operating_mode': getattr(session, 'operating_mode', None),
            'autocalc_available': bool(
                getattr(session, 'autocalc_available', False)),
            'autocalc_config': getattr(session, 'autocalc_config', None),
            'last_condition': condition,
            'prepared_targets': {
                str(role): _finite_or_none(value)
                for role, value in dict(
                    getattr(session, 'target_flows', {}) or {}).items()
            },
            'live_phi': live_phi,
        },
    }
