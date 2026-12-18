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
from pathlib import Path

from ..core.prefs_io import load_json_pref, pref_path, save_json_pref

# --------------------------------------------------------------------- #
#  Defaults                                                             #
#                                                                       #
#  This dict is the schema.  ``load`` merges the user's file over it key #
#  by key, and anything the file does not mention keeps the value here.  #
# --------------------------------------------------------------------- #
DEFAULTS = {
    # 'dark' or 'light'.  The one appearance choice the window offers.  The
    # values below are the dark look; ``light`` further down lists what the
    # light look changes.
    'mode': 'dark',
    # True paints the window in ``bg`` with nothing showing through it, on a
    # machine that could have frosted it.
    'opaque': False,
    # The Tint slider, 0 to 100 (``qt_theme.frost_tint``).  ``None`` is the
    # look the ``glass`` section describes.  A file saved under the slider's
    # first name, ``blur``, is still read (``_renamed``).
    'tint': None,
    # The key of each batch command, as Qt writes a key ('F5', 'Ctrl+F9').
    # '' leaves a command with no key.  Set in the window, under the gear.
    'keys': {'set_all': 'F5', 'zero_fuel': 'F9', 'zero_all': 'F12'},
    # Set all flows' own ramp, set on the button itself.  ``mode`` is
    # 'duration' (every line takes ``seconds``) or 'rate' (every line moves
    # at ``rate`` SLPM/s).  Each mode keeps its own figure.
    'batch_ramp': {'on': False, 'mode': 'duration', 'seconds': 10.0,
                   'rate': 0.5},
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

        # The accent is the user's blue, #bbd5da, the same fill in both
        # modes.  It is pale, so the text on it is dark.  ``accent_strong``
        # is the fill that has to read as "on" against the sheet (a ticked
        # box, a progress bar) and ``accent_line`` the tone for a one-pixel
        # stroke; on a dark sheet the fill colour does for both.
        # ``accent_soft`` is a selected row, a deep shade of the same hue so
        # that bright text can sit on it.
        'accent': '#bbd5da',
        'accent_hover': '#cfe2e6',
        'accent_pressed': '#93b8c0',
        'accent_soft': '#27434a',
        'accent_strong': '#bbd5da',
        'accent_line': '#bbd5da',
        'on_accent': '#10262b',      # text drawn on top of an accent fill
        # Pure red is kept for Zero all and used for nothing else, and
        # this orange for Zero fuel.
        'stop': '#ff0000',
        'stop_hover': '#ff3a3a',
        'stop_fuel': '#ff8a1f',

        'ok': '#3ddc97',
        'info': '#a8c8cf',
        'warn': '#f2b84b',
        'amber': '#e08a2b',
        'danger': '#d9432f',
        'danger_hover': '#e85c48',
        'danger_text': '#ff9c8f',    # red words on the window, not on red
        'sky': '#7dd3fc',
        'leaf': '#4ade80',
        'gold': '#fbbf24',
        'slate': '#94a3b8',
        'teal': '#4ecdc4',
        'phi_stage': '#fb923c',
        'phi_global': '#34d399',

        # The user's gas palette.  Its white is left out: it is the colour
        # of the text here and cannot be seen on the light window.
        'gas': {
            'NH3': '#c8553d',
            'H2': '#ffd5c2',
            'Air': '#588b8b',
            'CH4': '#f28f3b',
        },
    },
    'glass': {
        # The window is frosted wherever Windows can blur what is behind it,
        # and every surface is a sheet over that blur.  Where it cannot (see
        # ``qt_win_frame.frost_method``) the window is painted in ``bg`` and
        # the sheets are a lift of ``sheet`` over it.

        # Sheet tints when frosted.  The colour is the sheet, the alpha is
        # how much of the blur comes through it.  Alphas are 0-255.
        'tint': '#090b0f',        'tint_alpha': 104,   # top-level cards
        'tint_soft': '#090b0f',   'tint_soft_alpha': 104,  # controller cards
        'tint_bar': '#090b0f',    'tint_bar_alpha': 0,     # top row, status
        # Laid over the whole window where Windows supplies a blur and no
        # tint of its own (Windows 10): without it the desktop shows through
        # at full strength and nothing on top of it can be read.
        'frost': '#14171c',       'frost_alpha': 220,
        # Laid over the Windows 11 backdrop, which is tinted already, until
        # the Tint slider is first moved: a little more of the same dark.
        'backdrop_alpha': 60,
        # Sheets when not frosted.
        'sheet': '#ffffff',       'opaque_alpha': 13,

        # ``ink`` draws rims, hairlines and hover fills; ``well`` fills the
        # sunken things -- entry fields, bar tracks.  ``well_gain`` scales
        # the alphas the code asks for, because a white well on a light sheet
        # needs more of itself than a black one on a dark sheet.
        'ink': '#ffffff',
        'well': '#000000',        'well_gain': 1.0,
        'inset_alpha': 10,        # tiles: a sheet sitting on a sheet

        # One flat hairline round every sheet.  Raise ``rim_high`` above
        # ``rim_low`` for an edge that is lit from the top-left.
        'rim': 24,
        'rim_high': 24,
        'rim_low': 24,
        'sheen': 0,               # light falling down the front face
    },
    # What light mode changes.  Merged over everything above when ``mode`` is
    # 'light'; a key not listed here keeps its dark value.
    'light': {
        'colors': {
            'bg': '#eef0f3',
            'bg_panel': '#e4e7eb',
            'bg_card': '#ffffff',
            'bg_card_alt': '#f4f5f7',
            'border': '#c3c8d0',
            'border_soft': '#d9dde2',

            'text': '#1f2329',
            'text_bright': '#0b0d10',
            'text_muted': '#4a525c',
            'text_dim': '#69717b',

            # The same fill, with #dff1f1 for the soft tone.  Both are
            # pale, so the strong and line tones, which have to show on a
            # light sheet, are a deeper shade of the same hue.
            'accent': '#bbd5da',
            'accent_hover': '#a8c8cf',
            'accent_pressed': '#93b8c0',
            'accent_soft': '#dff1f1',
            'accent_strong': '#4f8591',
            'accent_line': '#4f8591',
            'on_accent': '#10262b',
            'stop': '#ff0000',
            'stop_hover': '#e00000',
            'stop_fuel': '#c2570c',   # deep enough to be read as text

            'ok': '#12915c',
            'info': '#3f7480',
            'warn': '#9a6200',
            'amber': '#b0620f',
            'danger': '#d1341f',
            'danger_hover': '#e04a36',
            'danger_text': '#b3261a',
            'sky': '#0369a1',
            'leaf': '#15803d',
            'gold': '#a16207',
            'slate': '#64748b',
            'teal': '#0f8a84',
            'phi_stage': '#c2570c',
            'phi_global': '#0f8f63',

            # The same four hues.  The peach and the orange are deepened,
            # since a gas name is text and those two do not read on white.
            'gas': {
                'NH3': '#c8553d',
                'H2': '#bd7f63',
                'Air': '#447575',
                'CH4': '#c9670f',
            },
        },
        'glass': {
            'tint': '#ffffff',        'tint_alpha': 112,
            'tint_soft': '#ffffff',   'tint_soft_alpha': 138,
            'tint_bar': '#ffffff',    'tint_bar_alpha': 0,
            'frost': '#eef0f3',       'frost_alpha': 200,
            'backdrop_alpha': 0,
            'sheet': '#ffffff',       'opaque_alpha': 170,
            'ink': '#000000',
            'well': '#ffffff',        'well_gain': 1.7,
            'inset_alpha': 9,
            'rim': 30,
            'rim_high': 30,
            'rim_low': 30,
            'sheen': 0,
        },
    },
}

MODES = ('dark', 'light')

ENV_VAR = 'FLOW_CONTROLLER_UI_CONFIG'
FILENAME = 'ui_theme.json'


def path():
    """Where the config lives.

    Next to the application by default, so it travels with the install and is
    findable by whoever is standing at the rig.  ``FLOW_CONTROLLER_UI_CONFIG``
    overrides it for testing or for a per-operator profile.
    """
    return pref_path(ENV_VAR, FILENAME)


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


def _renamed(raw):
    """``raw`` with the Tint slider's first key, ``blur``, under ``tint``."""
    if isinstance(raw, dict) and 'blur' in raw:
        old = raw.pop('blur')
        raw.setdefault('tint', old)
    return raw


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
    return merge(DEFAULTS, _renamed(raw)), None


def resolved(config):
    """``config`` with the light look laid over it when its mode is light.

    This is what the theme is built from.  The ``light`` section stays in
    the result, unused, so the same dict can be resolved again.
    """
    if config.get('mode') != 'light':
        return config
    result = copy.deepcopy(config)
    for section, changes in config.get('light', {}).items():
        if isinstance(result.get(section), dict):
            result[section] = merge(result[section], changes)
    return result


def save_mode(mode, config_path=None):
    """Record light or dark in the file, leaving the rest of it alone."""
    return save_appearance(mode=mode, config_path=config_path)


def save_appearance(mode=None, opaque=None, tint=None, config_path=None):
    """Record the choices the window offers, leaving the rest of the file.

    A choice left as ``None`` is not touched.  Returns an error string, or
    None.  A file that cannot be read is replaced: it was not being used
    anyway.
    """
    target = Path(config_path) if config_path else path()
    loaded = load_json_pref(target, path)
    raw = _renamed(loaded) if isinstance(loaded, dict) else {}
    if mode is not None:
        raw['mode'] = mode if mode in MODES else MODES[0]
    if opaque is not None:
        raw['opaque'] = bool(opaque)
    if tint is not None:
        raw['tint'] = max(0, min(100, int(tint)))
    return save(raw, target)


def save_keys(keys, config_path=None):
    """Record the batch commands' keys, leaving the rest of the file.

    ``keys`` maps the names in ``DEFAULTS['keys']`` to key text.  Returns an
    error string, or None.
    """
    target = Path(config_path) if config_path else path()
    loaded = load_json_pref(target, path)
    raw = loaded if isinstance(loaded, dict) else {}
    raw['keys'] = {name: str(keys.get(name, default) or '')
                   for name, default in DEFAULTS['keys'].items()}
    return save(raw, target)


#: The least and most Set all flows' ramp may be asked for.
BATCH_RAMP_SECONDS = (0.5, 3600.0)
BATCH_RAMP_RATE = (0.001, 100.0)


def batch_ramp(config):
    """Set all flows' ramp out of ``config``, with every figure in range."""
    raw = config.get('batch_ramp')
    raw = raw if isinstance(raw, dict) else {}
    default = DEFAULTS['batch_ramp']

    def figure(name, limits):
        try:
            value = float(raw.get(name, default[name]))
        except (TypeError, ValueError):
            value = default[name]
        if value != value:
            value = default[name]
        return max(limits[0], min(limits[1], value))

    return {'on': raw.get('on') is True,
            'mode': 'rate' if raw.get('mode') == 'rate' else 'duration',
            'seconds': figure('seconds', BATCH_RAMP_SECONDS),
            'rate': figure('rate', BATCH_RAMP_RATE)}


def save_batch_ramp(ramp, config_path=None):
    """Record Set all flows' ramp, leaving the rest of the file.

    Returns an error string, or None.
    """
    target = Path(config_path) if config_path else path()
    loaded = load_json_pref(target, path)
    raw = loaded if isinstance(loaded, dict) else {}
    raw['batch_ramp'] = batch_ramp({'batch_ramp': ramp})
    return save(raw, target)


def save(config, config_path=None):
    """Write the config back out.  Returns an error string, or None."""
    return save_json_pref(config, config_path, path, sort_keys=False)
