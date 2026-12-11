"""Shared path resolution, numeric sanitising, and atomic JSON I/O for pref stores."""

from __future__ import annotations

import json
import os
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def pref_path(env_var, filename):
    """Resolve a preference file path, honouring an environment override."""
    override = os.environ.get(env_var)
    return Path(override) if override else _PROJECT_ROOT / filename


def clean_positive_float(value, ceiling):
    """Return a positive finite float capped at ``ceiling``, or ``None``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not number > 0.0 or number != number or number == float('inf'):
        return None
    return min(number, float(ceiling))


def load_json_pref(store_path, default_path):
    """Read a JSON preference file; return ``None`` if missing or unreadable."""
    target = Path(store_path) if store_path else default_path()
    try:
        with target.open('r', encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def save_json_pref(payload, store_path, default_path, *, sort_keys=True):
    """Atomically write JSON preferences. Returns an error string or ``None``."""
    target = Path(store_path) if store_path else default_path()
    temporary = target.with_name(target.name + '.tmp')
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open('w', encoding='utf-8') as handle:
            json.dump(payload, handle, indent=2, sort_keys=sort_keys)
            handle.write('\n')
        os.replace(temporary, target)
    except OSError as exc:
        try:
            temporary.unlink()
        except OSError:
            pass
        return f'{target}: {exc}'
    return None
