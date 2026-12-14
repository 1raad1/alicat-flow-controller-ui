"""The analyser link's remembered choices. Never a key, a URL or a sign-in token.

Only the fixed Wormhole tunnel name is kept, so the relay comes back at the
same address in the next session. Like the other preference stores, a missing,
corrupt or unreadable file is an empty set of preferences.
"""

from __future__ import annotations

from mexa_bridge.wormhole import fixed_name

from .prefs_io import load_json_pref, pref_path, save_json_pref


ENV_VAR = 'FLOW_CONTROLLER_MEXA_PREFS'
FILENAME = 'mexa_prefs.json'


def path():
    """Where the file lives; ``FLOW_CONTROLLER_MEXA_PREFS`` overrides it."""
    return pref_path(ENV_VAR, FILENAME)


def clean(raw):
    """Return the meaningful, validated subset of a preference document."""
    if not isinstance(raw, dict):
        return {}
    try:
        name = fixed_name(raw.get('wormhole_fixed_name'))
    except ValueError:
        return {}
    return {'wormhole_fixed_name': name} if name else {}


def load(store_path=None):
    """Load valid preferences; missing, corrupt, and unreadable files are empty."""
    raw = load_json_pref(store_path, path)
    return {} if raw is None else clean(raw)


def save(prefs, store_path=None):
    """Atomically write valid preferences.  Returns an error string or ``None``."""
    return save_json_pref(clean(prefs), store_path, path)
