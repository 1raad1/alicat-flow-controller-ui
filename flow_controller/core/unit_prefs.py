"""Per-controller settings the operator declares, remembered between runs.

Three declarations, all properties of the device or the line rather than of a
session:

* ``full_scale`` -- the meter's full scale in SLPM, which sets the span of the
  tracking bar.  The instruments do not report it over the wire.
* ``ramp`` -- how fast that line is allowed to move, in SLPM per second, applied
  to every setpoint the application writes to it.
* ``max_flow`` -- the largest setpoint the application may command, in SLPM.
  Unlike ``full_scale`` this is a control limit, not a presentation setting.
* ``ramp_off`` -- whether ramping is disabled outright. New controllers default
  to ``True`` (step changes); an explicit ``False`` is retained when an operator
  enables application pacing for that meter.

Unit ``C`` is the same 50 SLPM meter tomorrow morning as it was last night, and
the line it feeds takes the same time to settle, so both are declared once and
kept here: a small JSON file next to the install, so it travels with the
application and is findable by whoever is standing at the rig.

Everything here degrades rather than raises.  A missing, unreadable or
half-written file must never be the reason a rig control surface fails to start.
Neither figure is something the hardware is driven *from*: the full scale is a
bar's span, and a missing ramp rate means a setpoint is written as it always
was, so losing this file costs presentation and pacing, not control.
"""

from __future__ import annotations

from .prefs_io import (
    clean_positive_float, load_json_pref, pref_path, save_json_pref,
)

ENV_VAR = 'FLOW_CONTROLLER_UNIT_PREFS'
FILENAME = 'unit_prefs.json'

#: Nothing on this rig is a 10,000 SLPM device; a value past this is a typo or
#: a units mix-up, and a bar scaled by it would read empty at every setpoint.
MAX_FULL_SCALE = 10000.0

#: A rate this high is not a ramp -- at 1000 SLPM/s every line on the rig
#: arrives inside one polling interval, which is what "no limit" already means.
MAX_RAMP_RATE = 1000.0

#: The widest command ceiling the application will retain.  This is an input
#: sanity bound, not a substitute for the declared per-unit ``max_flow``.
MAX_COMMAND_FLOW = 10000.0

#: The figures a unit's record may hold, and the ceiling each is held to.
CEILINGS = {'full_scale': MAX_FULL_SCALE, 'ramp': MAX_RAMP_RATE,
            'max_flow': MAX_COMMAND_FLOW}

#: The fields that are a state rather than a figure. Both booleans are stored:
#: absence means the new default (ramping off), while ``False`` records the
#: operator explicitly enabling ramping for that controller.
FLAGS = ('ramp_off',)

#: Obvious boolean spellings accepted when the file is edited by hand. Typos
#: read as absent, which means the default no-ramp state.
TRUTHS = frozenset({'1', 'true', 'yes', 'on'})
FALSES = frozenset({'0', 'false', 'no', 'off'})


def path():
    """Where the file lives; ``FLOW_CONTROLLER_UNIT_PREFS`` overrides it."""
    return pref_path(ENV_VAR, FILENAME)


def clean(value, ceiling=MAX_FULL_SCALE):
    """One declared figure, or ``None`` for "no declaration".

    Zero and negatives clear the declaration rather than being clamped to
    something tiny.  A bar spanning nothing would read full at any reading at
    all, and a ramp rate of nothing would never arrive -- in both cases the
    absent declaration is the safe reading of the number.
    """
    return clean_positive_float(value, ceiling)


def clean_flag(value):
    """One explicit boolean state, or ``None`` when it is unreadable."""
    if isinstance(value, str):
        word = value.strip().lower()
        if word in TRUTHS:
            return True
        if word in FALSES:
            return False
        return None
    if isinstance(value, bool):
        return value
    if value == 1:
        return True
    if value == 0:
        return False
    return None


def clean_field(field, value):
    """Clean ``value`` against whatever rule belongs to ``field``."""
    if field in FLAGS:
        return clean_flag(value)
    if field not in CEILINGS:
        return None
    return clean(value, CEILINGS[field])


def clean_record(raw):
    """One unit's record, keeping only fields that mean something.

    A bare number is the older single-purpose form of this file, when it held
    nothing but full scales; it is read as one so an existing rig does not lose
    figures that were already typed in.
    """
    if not isinstance(raw, dict):
        number = clean(raw, MAX_FULL_SCALE)
        return {} if number is None else {'full_scale': number}
    record = {}
    for field in CEILINGS:
        number = clean_field(field, raw.get(field))
        if number is not None:
            record[field] = number
    for field in FLAGS:
        if field in raw:
            flag = clean_flag(raw.get(field))
            if flag is not None:
                record[field] = flag
    return record


def load(store_path=None):
    """``{unit: {field: value}}`` for whatever the file holds that makes sense."""
    raw = load_json_pref(store_path, path)
    if not isinstance(raw, dict):
        return {}
    return {str(unit): record for unit, value in raw.items()
            if (record := clean_record(value))}


def save(prefs, store_path=None):
    """Write the map back out.  Returns an error string, or ``None``."""
    payload = {
        str(unit): {
            field: (value if field in FLAGS else round(value, 4))
            for field, value in cleaned.items()
        }
        for unit, record in prefs.items()
        if (cleaned := clean_record(record))
    }
    return save_json_pref(payload, store_path, path)
