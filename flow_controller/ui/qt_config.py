"""User-editable UI configuration.

Everything the look of the app is built from — colours, corner radii, fonts,
spacing and the glass alphas — lives in one JSON file so it can be changed
without touching code.  The in-app Settings dialog reads and writes that same
file, so a hand-edit and a dialog edit cannot drift apart.

The file is optional and partial: anything missing falls back to ``DEFAULTS``,
so a config holding a single overridden colour is valid.  That matters for a
rig instrument — a malformed or half-written config must never be the reason
the control surface fails to start, so ``load`` degrades to defaults rather
than raising.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

# --------------------------------------------------------------------- #
#  Defaults                                                             #
#                                                                       #
#  This dict is the schema.  ``load`` merges the user's file over it key #
#  by key, and anything the file does not mention keeps the value here.  #
# --------------------------------------------------------------------- #
DEFAULTS = {
    'font': {
        # Split family from fallback so the settings dialog can drive the
        # family with an installed-font dropdown while the fallback chain --
        # which is CSS syntax, not a font name -- stays hand-edited.
        # Two faces, chosen for two jobs.  The interface uses the Windows 11
        # system face, so the app sits with the rest of the desktop and needs
        # no font installed.  The readings keep a monospace face, because a
        # column of setpoints that does not line up digit-under-digit is a
        # column you have to read rather than scan.  The families after the
        # first are tried in order.
        'ui_family': 'Segoe UI Variable Text',
        'ui_fallback': ("'Segoe UI Variable', 'Segoe UI', 'DM Sans', "
                        "'Avenir Next', 'Nunito Sans', sans-serif"),
        'mono_family': 'Cascadia Mono',
        'mono_fallback': ("'Cascadia Code', 'JetBrains Mono', 'Consolas', "
                          "'DejaVu Sans Mono', monospace"),
        # Base UI point size.  Everything else scales from it, so this one
        # number moves the whole interface.
        'size': 10,
    },
    'radius': {
        'card': 12,
        'panel': 10,
        'tile': 8,
        'control': 8,     # buttons
        'input': 7,       # line edits, combos
    },
    'spacing': {
        'xs': 4, 'sm': 8, 'md': 12, 'lg': 16, 'xl': 22,
        'card_pad': 16,   # inside a card, all four edges
        'card_gap': 14,   # between stacked cards
        'field_gap': 10,  # between rows of controls inside a card
    },
    'colors': {
        # The window when it is opaque, and the solid surfaces (dialogs,
        # menus, plots) in either look.
        'bg': '#171b21',
        'bg_panel': '#12161b',
        'bg_card': '#1b2027',
        'bg_card_alt': '#222831',
        'border': '#3a404a',
        'border_soft': '#2b3038',

        'text': '#e4e6e9',
        'text_bright': '#f5f5f5',
        'text_muted': '#b1b5bb',
        'text_dim': '#8c9199',

        'accent': '#3f6ff2',
        'accent_hover': '#5a85f5',
        'accent_pressed': '#3359c9',
        'on_accent': '#ffffff',      # text drawn on top of an accent fill

        'ok': '#3ddc97',
        'info': '#9db8ff',
        'warn': '#f2b84b',
        'amber': '#e08a2b',
        'danger': '#d9432f',
        'danger_hover': '#e85c48',
        'teal': '#4ecdc4',
        'phi_stage': '#fb923c',
        'phi_global': '#34d399',

        'gas': {
            'NH3': '#a78bfa',
            'H2': '#22d3ee',
            'Air': '#f2a93b',
            'CH4': '#f472b6',
        },
    },
    'glass': {
        # One look for the whole window.  'frosted' lets Windows blur what is
        # behind the window and every surface is a smoked sheet over it;
        # 'opaque' paints the window in the plain ``bg`` colour.  Frosted
        # needs Windows 11 with transparency effects on; anywhere else the
        # window is opaque whatever this says.
        'mode': 'frosted',

        # Sheet tints when frosted.  The colour is the sheet, the alpha is
        # how much of the blur comes through it.  Alphas are 0-255.
        'tint': '#090b0f',        'tint_alpha': 104,   # top-level cards
        'tint_soft': '#090b0f',   'tint_soft_alpha': 104,  # controller cards
        'tint_bar': '#090b0f',    'tint_bar_alpha': 0,     # top row, status
        # Sheets when opaque: a lift of white over the window colour.
        'opaque_alpha': 13,
        'inset_alpha': 10,        # tiles: a sheet sitting on a sheet

        # One flat hairline round every sheet.  Raise ``rim_high`` above
        # ``rim_low`` for an edge that is lit from the top-left.
        'rim': 24,
        'rim_high': 24,
        'rim_low': 24,
        'sheen': 0,               # light falling down the front face
    },
}

ENV_VAR = 'FLOW_CONTROLLER_UI_CONFIG'
FILENAME = 'ui_theme.json'


def path():
    """Where the config lives.

    Next to the application by default, so it travels with the install and is
    findable by whoever is standing at the rig.  ``FLOW_CONTROLLER_UI_CONFIG``
    overrides it for testing or for a per-operator profile.
    """
    override = os.environ.get(ENV_VAR)
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / FILENAME


def defaults():
    return copy.deepcopy(DEFAULTS)


def merge(base, override):
    """Deep-merge ``override`` onto a copy of ``base``.

    Only keys already present in ``base`` are taken, so a stale or misspelled
    key in the file is ignored rather than silently creating a setting that
    nothing reads.
    """
    result = copy.deepcopy(base)
    if not isinstance(override, dict):
        return result
    for key, value in override.items():
        if key not in result:
            continue
        if isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load(config_path=None):
    """Read the config, falling back to defaults for anything missing.

    Returns ``(config, error)``.  ``error`` is a human-readable string when the
    file existed but could not be used — the caller can surface it, but the
    config it gets back is always usable.
    """
    target = Path(config_path) if config_path else path()
    if not target.exists():
        return defaults(), None
    try:
        with target.open('r', encoding='utf-8') as handle:
            raw = json.load(handle)
    except (OSError, ValueError) as exc:
        return defaults(), f'{target.name}: {exc}'
    return merge(DEFAULTS, raw), None


def save(config, config_path=None):
    """Write the config back out.  Returns an error string, or None."""
    target = Path(config_path) if config_path else path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('w', encoding='utf-8') as handle:
            json.dump(config, handle, indent=2)
            handle.write('\n')
    except OSError as exc:
        return f'{target}: {exc}'
    return None
