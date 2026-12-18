"""Palette and stylesheet for the Qt view layer.

The palette keeps the application recognisable as the same instrument while
providing distinct hover, focus, pressed and disabled states.

The whole window has one look, chosen in Settings.  *Frosted* leaves the
window unpainted so the Windows 11 backdrop -- a blur of whatever is behind the
window -- shows through, and every panel is a smoked sheet over it.  *Opaque*
paints the window in one plain colour and lifts the panels off it with a little
white.  ``FROSTED`` says which is in force; it is false wherever the system
cannot blur (older Windows, transparency effects off, another platform), so the
rest of the view layer never has to ask.

Nothing here is a literal.  Every name below is *derived* from
``qt_config``, and ``apply()`` rebuilds the whole module from a config dict.
That is what lets the Settings dialog re-theme a running window: callers keep
reading ``theme.ACCENT`` and get the new value.  The one rule that falls out of
it — and it is easy to break — is that no other module may capture a theme value
in a default argument, because defaults bind once at import and would then
survive a re-theme as stale copies.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

from . import qt_config
from . import qt_win_frame

CONFIG = qt_config.defaults()
CONFIG_ERROR = None


# --------------------------------------------------------------------- #
#  Helpers                                                              #
# --------------------------------------------------------------------- #
def rgba(values):
    """``(r, g, b, a)`` -> a Qt stylesheet ``rgba()`` literal."""
    return 'rgba({}, {}, {}, {})'.format(*values)


def hex_rgb(value):
    """``'#rrggbb'`` -> ``(r, g, b)``."""
    text = str(value).lstrip('#')
    if len(text) == 3:
        text = ''.join(character * 2 for character in text)
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (0, 0, 0)


def mix(color, other, share):
    """``color`` with ``share`` of it kept and the rest ``other``, as hex."""
    return '#' + ''.join(
        f'{round(a * share + b * (1 - share)):02x}'
        for a, b in zip(hex_rgb(color), hex_rgb(other)))


def tint(color, alpha):
    """A config colour plus an alpha -> the RGBA tuple the painters want."""
    return hex_rgb(color) + (int(alpha),)


def veil(alpha):
    """A wash of the ink colour: rims, hairlines, hover and selected fills.

    White in dark mode and black in light mode, so code that asks for "a
    faint line" gets one that shows on either.
    """
    return INK + (int(alpha),)


def well(alpha):
    """The fill of something sunken: an entry field, the track of a bar."""
    return WELL + (min(255, int(round(alpha * WELL_GAIN))),)


_WHITE_WASH = re.compile(r'rgba[(]255, 255, 255, ([0-9]+)[)]')
_BLACK_WASH = re.compile(r'rgba[(]0, 0, 0, ([0-9]+)[)]')


def in_mode(sheet):
    """Rewrite the sheet's white and black washes in this mode's colours.

    The sheet is written for dark mode: a white wash lifts, a black one
    sinks.  Both become ``veil`` and ``well``, which leaves dark mode exactly
    as written and gives light mode dark lines and pale wells.
    """
    if INK == (255, 255, 255) and WELL == (0, 0, 0) and WELL_GAIN == 1.0:
        return sheet
    marked = _WHITE_WASH.sub(lambda m: '@veil' + m.group(1) + '@', sheet)
    marked = _BLACK_WASH.sub(lambda m: rgba(well(int(m.group(1)))), marked)
    return re.sub(r'@veil([0-9]+)@',
                  lambda m: rgba(veil(int(m.group(1)))), marked)


#: Family names that are CSS keywords rather than fonts.  They belong in a
#: stylesheet chain and mean nothing to QFont, which wants real families.
_GENERIC_FAMILIES = {'monospace', 'sans-serif', 'serif', 'cursive', 'fantasy'}


def families(family, fallback):
    """``('JetBrains Mono', "'Consolas', monospace")`` -> a QFont family list.

    The stylesheet gets a fallback chain for free -- it is CSS, and CSS walks
    the list.  ``QFont`` does not: asked for one absent family it substitutes
    something of its own choosing, which is how a widget that sets its font in
    code ends up in a different face from the widget beside it that was styled.
    ``QFont.setFamilies`` takes the same list, so both paths can be fed from
    the one config value.
    """
    names = [family]
    for part in str(fallback).split(','):
        name = part.strip().strip('\'"')
        if name and name.lower() not in _GENERIC_FAMILIES and name not in names:
            names.append(name)
    return names


def font_pt(size):
    """Scale a design-time point size by the user's base font size.

    Widget helpers set point sizes directly on ``QFont`` rather than through
    the stylesheet, so they need this to follow the same knob the stylesheet
    does.  Floored at 6pt: below that the readings stop being readable across
    a room, which is the whole job of this screen.
    """
    return max(6, round(size * FONT_SCALE))


#: The alpha of the tint the window lays over Windows' blur, at the two ends
#: of the Tint slider.  Where the blur is the accent the window
#: always lays a tint; over the system backdrop, which is tinted already, the
#: slider can take it down to none.
FROST_ALPHA_RANGE = {'accent': (128, 250), 'backdrop': (0, 235)}


def _tint_setting(value):
    """A saved tint strength as a number from 0 to 100, or ``None``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0.0, min(100.0, float(value)))


def frost_alpha(glass, method, strength=None):
    """The alpha of the window's own tint, for a strength of the slider.

    Windows fixes how wide its blur is, so the slider sets the tint laid
    over the blur instead: the more of it, the less of what is behind the
    window comes through.  With no strength chosen the alpha is the configured one.
    """
    if method not in FROST_ALPHA_RANGE:
        return 0
    strength = _tint_setting(strength)
    if strength is None:
        return int(glass['frost_alpha' if method == 'accent'
                         else 'backdrop_alpha'])
    low, high = FROST_ALPHA_RANGE[method]
    return round(low + (high - low) * strength / 100)


def tint_strength(glass, method, strength=None):
    """Where the slider stands: the chosen strength, or the configured look's."""
    chosen = _tint_setting(strength)
    if chosen is not None:
        return round(chosen)
    if method not in FROST_ALPHA_RANGE:
        return 0
    low, high = FROST_ALPHA_RANGE[method]
    alpha = frost_alpha(glass, method)
    return max(0, min(100, round(100 * (alpha - low) / (high - low))))


def frost_tint(glass, method, strength=None):
    """The window's own tint over the blur, or ``None`` for no tint."""
    alpha = frost_alpha(glass, method, strength)
    return tint(glass['frost'], alpha) if alpha > 0 else None


_CACHED_GLASS = None
_CACHED_FROST_METHOD = None


def set_tint(strength):
    """Change the tint strength in place.

    Only the window's tint depends on it, and that is read each time the
    window is painted, so nothing has to be rebuilt: the caller repaints.
    """
    CONFIG['tint'] = strength
    glass = _CACHED_GLASS if _CACHED_GLASS is not None else qt_config.resolved(CONFIG)['glass']
    method = _CACHED_FROST_METHOD if _CACHED_FROST_METHOD is not None else qt_win_frame.frost_method()
    globals().update(
        TINT=tint_strength(glass, method, strength),
        FROST_TINT=frost_tint(glass, method, strength) if FROSTED else None)


def scale(pixels):
    """Scale a design-time pixel width by the user's base font size.

    The fixed widths in the unit card exist to keep its columns aligned down
    the stack.  They were measured against 10pt text, so if the base size goes
    up and they do not, the labels they were sized for get clipped.
    """
    return max(1, round(pixels * FONT_SCALE))


# --------------------------------------------------------------------- #
#  Build                                                                #
# --------------------------------------------------------------------- #
def apply(config=None):
    """Rebuild every theme name from ``config``.

    Rewrites this module's globals in place, so code that already holds a
    reference to the module (``from . import qt_theme as theme``) sees the new
    values without reimporting.
    """
    global CONFIG
    if config is not None:
        CONFIG = config

    palette = qt_config.resolved(CONFIG)
    spacing = palette['spacing']
    colors = palette['colors']
    radius = palette['radius']
    font = palette['font']
    glass = palette['glass']
    mode = 'light' if palette.get('mode') == 'light' else 'dark'

    values = {}

    # -- Spacing scale.  One scale, used everywhere; ad-hoc pixel values are
    #    what made the first pass feel cramped in places and loose in others.
    values.update(
        PAD_XS=spacing['xs'], PAD_SM=spacing['sm'], PAD_MD=spacing['md'],
        PAD_LG=spacing['lg'], PAD_XL=spacing['xl'],
        CARD_PAD=spacing['card_pad'], CARD_GAP=spacing['card_gap'],
        FIELD_GAP=spacing['field_gap'],
    )

    # -- Opaque colours
    values.update(
        BG=colors['bg'], BG_PANEL=colors['bg_panel'], BG_CARD=colors['bg_card'],
        BG_CARD_ALT=colors['bg_card_alt'],
        BORDER=colors['border'], BORDER_SOFT=colors['border_soft'],
        TEXT=colors['text'], TEXT_BRIGHT=colors['text_bright'],
        TEXT_MUTED=colors['text_muted'], TEXT_DIM=colors['text_dim'],
        ACCENT=colors['accent'], ACCENT_HOVER=colors['accent_hover'],
        ACCENT_PRESSED=colors['accent_pressed'], ON_ACCENT=colors['on_accent'],
        ACCENT_SOFT=colors['accent_soft'], ACCENT_STRONG=colors['accent_strong'],
        ACCENT_LINE=colors['accent_line'],
        STOP=colors['stop'], STOP_HOVER=colors['stop_hover'],
        STOP_FUEL=colors['stop_fuel'],
        OK=colors['ok'], INFO=colors['info'], WARN=colors['warn'],
        AMBER=colors['amber'], DANGER=colors['danger'],
        DANGER_HOVER=colors['danger_hover'], TEAL=colors['teal'],
        DANGER_TEXT=colors['danger_text'], SKY=colors['sky'],
        LEAF=colors['leaf'], GOLD=colors['gold'], SLATE=colors['slate'],
        PHI_STAGE=colors['phi_stage'], PHI_GLOBAL=colors['phi_global'],
        GAS_COLORS=dict(colors['gas']),
    )

    # -- Type
    values.update(
        FONT_UI_FAMILY=font['ui_family'],
        FONT_MONO_FAMILY=font['mono_family'],
        FONT_UI=f"'{font['ui_family']}', {font['ui_fallback']}",
        FONT_MONO=f"'{font['mono_family']}', {font['mono_fallback']}",
        FONT_UI_FAMILIES=families(font['ui_family'], font['ui_fallback']),
        FONT_MONO_FAMILIES=families(font['mono_family'],
                                    font['mono_fallback']),
        FONT_SIZE=font['size'],
        FONT_SCALE=font['size'] / 10.0,
    )

    # -- Radii
    values.update(
        RADIUS_CARD=radius['card'], RADIUS_PANEL=radius['panel'],
        RADIUS_TILE=radius['tile'], RADIUS_CONTROL=radius['control'],
        RADIUS_INPUT=radius['input'],
    )

    # -- Glass.  Frosted wherever the system can blur behind the window;
    #    asked here, once, so a machine that cannot do it gets a painted
    #    window rather than a see-through one with nothing behind it.  Before
    #    a QApplication exists the answer is no -- the window calls
    #    ``apply()`` again once there is one.
    method = qt_win_frame.frost_method()
    globals()['_CACHED_GLASS'] = glass
    globals()['_CACHED_FROST_METHOD'] = method
    opaque = bool(palette.get('opaque'))
    frosted = method is not None and not opaque
    ink = hex_rgb(glass['ink'])
    lift = tint(glass['sheet'], glass['opaque_alpha'])
    values.update(
        MODE=mode, DARK=mode == 'dark',
        INK=ink, WELL=hex_rgb(glass['well']),
        WELL_GAIN=float(glass['well_gain']),
        FROSTED=frosted, OPAQUE=opaque,
        TINT=tint_strength(glass, method, palette.get('tint')),
        # The window's own tint: all the tint there is where the blur comes
        # with none, and the chosen tint strength everywhere.
        FROST_TINT=(frost_tint(glass, method, palette.get('tint'))
                    if frosted else None),
        GLASS_TINT=(tint(glass['tint'], glass['tint_alpha'])
                    if frosted else lift),
        GLASS_TINT_SOFT=(tint(glass['tint_soft'], glass['tint_soft_alpha'])
                         if frosted else lift),
        GLASS_TINT_BAR=tint(glass['tint_bar'],
                            glass['tint_bar_alpha'] if frosted else 0),
        GLASS_INSET=ink + (int(glass['inset_alpha']),),
        GLASS_RIM=ink + (int(glass['rim']),),
        GLASS_RIM_HI=ink + (int(glass['rim_high']),),
        GLASS_RIM_LO=ink + (int(glass['rim_low']),),
        GLASS_SHEEN=ink + (int(glass['sheen']),),
    )

    globals().update(values)
    globals()['STYLESHEET'] = in_mode(_stylesheet())
    return CONFIG


def reload_from_disk():
    """Re-read the config file and rebuild.  Returns an error string, or None."""
    global CONFIG_ERROR
    config, error = qt_config.load()
    CONFIG_ERROR = error
    apply(config)
    return error


#: Smallest and largest design sizes a label may ask for.
_LABEL_SIZES = range(6, 31)
_SMALLEST_LABEL = 8


def _label_sizes():
    """One sheet rule per label size -- see ``qt_widgets.label``."""
    return '\n'.join(
        f'QLabel[pt="{size}"] {{ font-size: '
        f'{font_pt(max(size, _SMALLEST_LABEL))}pt; }}'
        for size in _LABEL_SIZES)


_CHEVRONS = {}


def _chevron(direction, colour):
    """A small chevron as an image file, for the sheet rules that need one.

    A style sheet can only take the arrow of a spin box from a file.  The
    image is drawn three times the size it is shown at, so it stays sharp on
    a scaled display, and is written once per colour to the temporary folder.
    Returns the sheet's ``image`` value; ``none`` when the file cannot be
    written, which leaves the buttons working without a mark on them.
    """
    key = (direction, colour)
    if key not in _CHEVRONS:
        value = 'none'
        try:
            folder = Path(tempfile.gettempdir()) / 'flow-controller-ui'
            path = folder / f"chevron-{direction}-{colour.lstrip('#')}.png"
            if path.is_file() and path.stat().st_size > 0:
                value = f'url("{path.as_posix()}")'
            else:
                from PySide6.QtCore import QPointF, Qt
                from PySide6.QtGui import QColor, QImage, QPainter, QPen
                size = 27
                image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(Qt.GlobalColor.transparent)
                painter = QPainter(image)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                pen = QPen(QColor(colour), 4.2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                if direction == 'tick':     # the mark of a ticked menu entry
                    painter.drawPolyline([QPointF(5.5, 14.5), QPointF(11.0, 20.0),
                                          QPointF(21.5, 7.5)])
                else:
                    tip, base = (9.5, 17.5) if direction == 'up' else (17.5, 9.5)
                    painter.drawPolyline([QPointF(5.5, base), QPointF(13.5, tip),
                                          QPointF(21.5, base)])
                painter.end()
                folder.mkdir(parents=True, exist_ok=True)
                if image.save(str(path)):
                    value = f'url("{path.as_posix()}")'
        except Exception:       # no image is a cosmetic loss, never a failure
            value = 'none'
        if value == 'none':
            return value        # not remembered, so the next sheet tries again
        _CHEVRONS[key] = value
    return _CHEVRONS[key]


def _stylesheet():
    pt = font_pt
    return f"""
/* Nothing fills its own rectangle by default.  The window is either left to
   the system's blur or filled once, at the root, and every panel above it is
   translucent -- so a widget that quietly painted an opaque background would
   punch a hole in the effect. */
QWidget {{
    background: transparent;
    color: {TEXT};
    font-family: {FONT_UI};
    font-size: {FONT_SIZE}pt;
}}
QMainWindow {{ background: {'transparent' if FROSTED else BG}; }}
QDialog {{ background-color: {BG}; }}

/* Labels made by qt_widgets.label() say how big they are and which face they
   want through two properties.  Nothing is drawn below 8pt: that is the
   smallest size that can still be read from where the operator stands. */
QLabel[face="mono"] {{ font-family: {FONT_MONO}; }}
{_label_sizes()}

/* ---- Top row and sidebar ------------------------------------------ */
/* There is no title bar.  The first row carries the tabs, the run controls
   and, at its right-hand end, the window's own three buttons, which are
   painted (see qt_main_window.WindowButton) so they look the way Windows
   draws them. */
#TitleName {{ color: {TEXT_BRIGHT}; font-size: {pt(10)}pt; font-weight: 600; }}
#TitleSub  {{ color: {TEXT_MUTED};  font-size: {pt(8)}pt; }}
#TitleStatus {{ color: {TEXT_MUTED}; font-size: {pt(8)}pt;
                font-family: {FONT_MONO}; }}
#TitleDivider {{ background-color: rgba(255, 255, 255, 24); }}

#IconButton {{
    background-color: rgba(255, 255, 255, 13);
    border: 1px solid rgba(255, 255, 255, 24);
    border-radius: {RADIUS_CONTROL}px;
    padding: 0;
}}
#IconButton:hover {{ background-color: rgba(255, 255, 255, 26); }}

/* The log state, in the top row.  Loud when nothing is being recorded,
   because a run that was never logged cannot be recovered afterwards. */
#LogButton {{ padding: 5px 11px; font-weight: 500; }}
#LogButton[state="off"] {{
    color: {WARN};
    background-color: {rgba(hex_rgb(WARN) + (24,))};
    border-color: {rgba(hex_rgb(WARN) + (95,))};
}}
#LogButton[state="off"]:hover {{
    background-color: {rgba(hex_rgb(WARN) + (44,))}; }}
#LogButton[state="rec"] {{
    color: {DANGER_TEXT};
    background-color: {rgba(hex_rgb(DANGER) + (40,))};
    border-color: {rgba(hex_rgb(DANGER_HOVER) + (130,))};
}}
#LogButton[state="idle"] {{ color: {TEXT_MUTED}; }}

#SideHeading {{ color: {TEXT_DIM}; font-size: {pt(8)}pt; }}
#SideMeta {{ color: {TEXT_DIM}; font-size: {pt(8)}pt;
             font-family: {FONT_MONO}; }}
#SideText {{ color: {TEXT_MUTED}; font-size: {pt(9)}pt; }}
#SideNote {{ color: {TEXT_DIM}; font-size: {pt(8)}pt; }}
#SideRow {{ border-radius: {RADIUS_CONTROL}px; }}
#SideGroup {{ color: {TEXT_DIM}; font-size: {pt(7)}pt; font-weight: 600;
              padding: 5px {PAD_SM}px 1px {PAD_SM}px; }}
#SideFlowId {{ color: {TEXT_DIM}; font-family: {FONT_MONO};
               font-size: {pt(8)}pt; }}
#SideFlowGas {{ font-size: {pt(9)}pt; font-weight: 600; }}
#SideFlowValue {{ color: {TEXT_BRIGHT}; font-family: {FONT_MONO};
                  font-size: {pt(9)}pt; }}
#SideFlowEntry {{ padding: 2px 6px; min-height: 0;
                  font-family: {FONT_MONO}; font-size: {pt(9)}pt; }}
#SideRow:hover {{ background-color: rgba(255, 255, 255, 13); }}
#SideRow[on="1"] {{ background-color: rgba(255, 255, 255, 23); }}
#SideRowName {{ color: {TEXT}; font-size: {pt(9)}pt; }}
#SideRowSub {{ color: {TEXT_DIM}; font-size: {pt(8)}pt; }}
#SideRow[on="1"] #SideRowSub {{ color: {INFO}; }}
#MiniButton {{ padding: 2px 9px; font-size: {pt(8)}pt; }}

/* The send, above the stops and shaped like them.  It is always in the
   accent colour: an outline while nothing is waiting, and the filled accent
   button once a field is. */
#SideSend {{ text-align: left; padding: 8px 12px; font-weight: 500; }}
#SideSend[variant="plain"] {{
    color: {ACCENT_LINE};
    background-color: {rgba(hex_rgb(ACCENT_LINE) + (24,))};
    border-color: {rgba(hex_rgb(ACCENT_LINE) + (120,))};
}}
#SideSend[variant="plain"]:hover {{
    background-color: {rgba(hex_rgb(ACCENT_LINE) + (52,))};
    border-color: {ACCENT_LINE}; }}

/* The function key at the right-hand edge of each of the three, in a faint
   tone of the button's own text. */
#KeyHint {{ font-family: {FONT_MONO}; font-size: {pt(8)}pt;
            color: {TEXT_DIM}; }}
#KeyHint[on="accent"] {{ color: {mix(ON_ACCENT, ACCENT, 0.6)}; }}
#KeyHint[on="plain"] {{ color: {mix(ACCENT_LINE, BG, 0.6)}; }}
#KeyHint[on="StopFuel"] {{ color: {mix(STOP_FUEL, BG, 0.6)}; }}
#KeyHint[on="StopAll"] {{ color: {mix('#ffffff', STOP, 0.62)}; }}
#KeyHint:disabled {{ color: rgba(255, 255, 255, 44); }}

/* The send's own ramp.  "Ramp off" or "Ramp on" before the key, written as
   the key is and brighter while it is on; and, while it is on, the figure
   and its unit in the tray the shortened button sits in. */
#RampHint {{ font-size: {pt(8)}pt; color: {TEXT_DIM}; }}
#RampHint[on="accent"] {{ color: {mix(ON_ACCENT, ACCENT, 0.6)}; }}
#RampHint[on="plain"] {{ color: {mix(ACCENT_LINE, BG, 0.6)}; }}
#RampHint[on="accent"][lit="true"] {{ color: {ON_ACCENT}; font-weight: 600; }}
#RampHint[on="plain"][lit="true"] {{ color: {ACCENT_LINE}; font-weight: 600; }}
#RampHint:disabled {{ color: rgba(255, 255, 255, 44); }}
#SendTray[open="true"] {{
    background-color: {rgba(hex_rgb(ACCENT_LINE) + (10,))};
    border: 1px solid {BORDER_SOFT};
    border-radius: {RADIUS_CONTROL}px;
}}
#RampUnit {{ font-size: {pt(8)}pt; color: {mix(ACCENT_LINE, BG, 0.75)}; }}
#RampValue {{ font-family: {FONT_MONO}; font-size: {pt(9)}pt;
              font-weight: 600; color: {ACCENT_LINE};
              background: transparent; border: none; border-radius: 0;
              padding: 0; min-height: 0; }}
#RampValue:focus {{ border-bottom: 1px solid {ACCENT_LINE}; }}

/* The two stops.  Zero fuel is an orange outline, Zero all a block of pure
   red: the one that shuts everything is the one the eye has to find first. */
#StopFuel {{
    color: {STOP_FUEL}; font-weight: 600; text-align: left;
    padding: 8px 12px;
    background-color: {rgba(hex_rgb(STOP_FUEL) + (24,))};
    border: 1px solid {rgba(hex_rgb(STOP_FUEL) + (120,))};
    border-radius: {RADIUS_CONTROL}px;
}}
#StopFuel:hover {{ background-color: {rgba(hex_rgb(STOP_FUEL) + (52,))};
                   border-color: {STOP_FUEL}; }}
#StopAll {{
    color: #ffffff; font-weight: 600; text-align: left;
    padding: 11px 12px;
    background-color: {STOP};
    border: 1px solid {STOP};
    border-radius: {RADIUS_CONTROL}px;
}}
#StopAll:hover {{ background-color: {STOP_HOVER};
                  border-color: {STOP_HOVER}; }}
#StopFuel:disabled, #StopAll:disabled,
#SideSend[variant="plain"]:disabled {{
    color: {TEXT_DIM};
    background-color: rgba(255, 255, 255, 6);
    border-color: rgba(255, 255, 255, 14);
}}

/* Rename and delete on a saved sequence in the sidebar.  They appear when
   the row is pointed at, so a list that is mostly read stays a list. */
#RowTool {{
    padding: 0; background-color: transparent; border: 1px solid transparent;
    border-radius: 5px;
}}
#RowTool:hover {{ background-color: rgba(255, 255, 255, 30); }}
#RowTool[danger="1"]:hover {{ background-color: {DANGER};
                             border-color: {DANGER_HOVER}; }}
#RowTool:disabled {{ background-color: transparent; }}

/* ---- Tabs ---------------------------------------------------------- */
QTabWidget::pane {{ border: none; background: transparent; }}
/* Text and an icon, no box.  A soft block marks the tab the pointer is on and
   a slightly stronger one the current tab.  Every state has the same padding
   and weight, so choosing a tab never moves the ones beside it. */
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{
    background: transparent;
    color: {TEXT_MUTED};
    padding: {scale(6)}px {scale(11)}px;
    margin: 0 2px;
    border: none;
    border-radius: {RADIUS_CONTROL - 1}px;
}}
QTabBar::tab:hover {{
    color: {TEXT_BRIGHT};
    background-color: rgba(255, 255, 255, 13);
}}
QTabBar::tab:selected {{
    color: {TEXT_BRIGHT};
    background-color: rgba(255, 255, 255, 26);
}}
/* The first row's tabs: the block behind the current one is painted by
   ``qt_motion.SlidingTabBar``, which slides it to the tab just chosen. */
#TitleTabs::tab:selected {{ background-color: transparent; }}

/* ---- Card interior ------------------------------------------------- */
/* The card frame itself is painted, not styled — see qt_widgets.Card. */
#CardTitle {{
    color: {TEXT_BRIGHT};
    font-size: {pt(10)}pt;
    font-weight: 600;
    letter-spacing: 0.2px;
}}
#CardIndex {{
    color: {ON_ACCENT};
    background-color: {ACCENT};
    border-radius: 5px;
    font-size: {pt(8)}pt;
    font-weight: 700;
    min-width: 18px;  max-width: 18px;
    min-height: 18px; max-height: 18px;
}}
#CardInfo {{
    color: {INFO};
    font-size: {pt(10)}pt;
    min-width: 16px;
    padding: 0 1px;
}}
#CardInfo:hover {{ color: {TEXT_BRIGHT}; }}
#CardChevron {{ color: {TEXT_DIM}; font-size: {pt(9)}pt; padding-right: 2px; }}
#Hint {{ color: {TEXT_DIM}; font-size: {pt(8)}pt; }}
#FieldLabel {{ color: {TEXT_MUTED}; font-size: {pt(9)}pt; }}
#SectionLabel {{ color: {TEXT_BRIGHT}; font-size: {pt(9)}pt; font-weight: 700;
                 letter-spacing: 0.8px; }}
#CombustionStageCard {{
    background-color: rgba(0, 0, 0, 42);
    border: 1px solid rgba(255, 255, 255, 24);
    border-radius: {RADIUS_TILE}px;
}}
#CombustionGroupTitle {{ letter-spacing: 0.8px; }}
#CombustionGroupSubtitle {{ letter-spacing: 0.4px; }}
#CardMenuButton {{
    background-color: rgba(255, 255, 255, 10);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: {RADIUS_CONTROL}px;
    padding: 0;
    color: {TEXT_BRIGHT};
    font-size: {pt(10)}pt;
}}
#CardMenuButton:hover {{
    background-color: rgba(255, 255, 255, 24);
    border-color: rgba(255, 255, 255, 44);
}}
#CardMenuButton::menu-indicator {{ width: 0; image: none; }}
#ControllerMenuButton {{
    background-color: rgba(255, 255, 255, 10);
    border: 1px solid rgba(255, 255, 255, 22);
    border-radius: {RADIUS_CONTROL}px;
    padding: 0;
    color: {TEXT_BRIGHT};
    font-size: {pt(10)}pt;
}}
#ControllerMenuButton:hover {{
    background-color: rgba(255, 255, 255, 24);
    border-color: rgba(255, 255, 255, 44);
}}
#ControllerMenuButton::menu-indicator {{ width: 0; image: none; }}
#AgentLaunchButton {{
    min-width: 0;
    padding: {scale(6)}px;
    background-color: rgba(255, 255, 255, 10);
    border: 1px solid rgba(255, 255, 255, 24);
    border-radius: {RADIUS_CONTROL}px;
}}
#AgentLaunchButton:hover {{
    background-color: rgba(255, 255, 255, 26);
    border-color: rgba(255, 255, 255, 52);
}}
/* Every menu of commands: the appearance menu and the right-click menus. */
QMenu {{
    background-color: {BG_CARD_ALT};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_CONTROL}px;
    padding: {PAD_XS}px;
}}
QMenu::item {{
    padding: 5px 22px 5px 10px;
    border-radius: {RADIUS_INPUT}px;
    color: {TEXT};
}}
QMenu::item:selected {{ background-color: rgba(255, 255, 255, 26); }}
QMenu::item:disabled {{ color: {TEXT_DIM}; }}
QMenu::separator {{
    height: 1px;
    margin: {PAD_XS}px 6px;
    background-color: rgba(255, 255, 255, 24);
}}
QMenu::indicator {{
    width: 12px; height: 12px;
    margin-left: 8px;
}}
QMenu::indicator:checked {{ image: {_chevron('tick', ACCENT_LINE)}; }}
#MenuRow {{ background-color: transparent; }}
#MenuRowLabel {{ color: {TEXT}; }}
QMenu#CombustionSettingsMenu {{
    background-color: {BG_CARD_ALT};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_CONTROL}px;
    padding: {PAD_XS}px;
}}
#CombustionMenuPanel {{ background-color: transparent; }}
QMenu#ControllerSettingsMenu {{
    background-color: {BG_CARD_ALT};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_CONTROL}px;
    padding: {PAD_XS}px;
}}
#ControllerSettingsPanel {{ background-color: transparent; }}

/* ---- Inputs -------------------------------------------------------- */
QLineEdit, QSpinBox, QDoubleSpinBox {{
    background-color: rgba(0, 0, 0, 92);
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: {RADIUS_INPUT}px;
    padding: 7px 10px;
    color: {TEXT_BRIGHT};
    font-family: {FONT_MONO};
    selection-background-color: {ACCENT};
    selection-color: {ON_ACCENT};
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: rgba(255, 255, 255, 46); }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {ACCENT_LINE}; background-color: rgba(0, 0, 0, 120); }}
/* The step buttons: two small chevrons stacked at the right edge, with no
   box of their own.  Left to the system they were two grey squares side by
   side, the one control in the window that looked like another program's. */
QSpinBox, QDoubleSpinBox {{ padding-right: 4px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; width: 20px;
    border: none; background: transparent;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-position: top right; margin: 3px 3px 0 0;
    border-top-right-radius: {max(2, RADIUS_INPUT - 3)}px; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-position: bottom right; margin: 0 3px 3px 0;
    border-bottom-right-radius: {max(2, RADIUS_INPUT - 3)}px; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: rgba(255, 255, 255, 22); }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: {_chevron('up', TEXT_MUTED)}; width: 9px; height: 9px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: {_chevron('down', TEXT_MUTED)}; width: 9px; height: 9px; }}
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled,
QSpinBox::up-arrow:off, QDoubleSpinBox::up-arrow:off {{
    image: {_chevron('up', TEXT_DIM)}; }}
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled,
QSpinBox::down-arrow:off, QDoubleSpinBox::down-arrow:off {{
    image: {_chevron('down', TEXT_DIM)}; }}
QLineEdit:disabled {{ color: {TEXT_DIM};
                      border-color: rgba(255, 255, 255, 14); }}

QComboBox, QFontComboBox {{
    background-color: rgba(0, 0, 0, 92);
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: {RADIUS_INPUT}px;
    padding: 7px 10px;
    color: {TEXT_BRIGHT};
}}
QComboBox:hover, QFontComboBox:hover {{ border-color: rgba(255, 255, 255, 46); }}
QComboBox::drop-down, QFontComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox QAbstractItemView, QFontComboBox QAbstractItemView {{
    background-color: {BG_CARD_ALT};
    border: 1px solid {BORDER};
    selection-background-color: {ACCENT};
    selection-color: {ON_ACCENT};
    padding: 4px;
    outline: none;
}}

/* Every list in the app, styled once.  They were each carrying their own
   inline sheet, which is how one of them came to be missing it entirely and
   sat in the middle of the glass as a square, opaque, system-grey box.  The
   treatment is the input treatment -- a well sunk into the sheet -- because
   that is what a list is: somewhere content is held, not a panel floating on
   top of one. */
QListWidget {{
    background-color: rgba(0, 0, 0, 92);
    border: 1px solid rgba(255, 255, 255, 26);
    border-radius: {RADIUS_INPUT}px;
    padding: {PAD_XS}px;
    color: {TEXT};
    outline: none;
}}
QListWidget:focus {{ border-color: {ACCENT_LINE}; }}
QListWidget:disabled {{ color: {TEXT_DIM};
                        border-color: rgba(255, 255, 255, 14); }}
QListWidget::item {{
    padding: 4px 6px;
    border-radius: {max(3, RADIUS_INPUT - 2)}px;
    color: {TEXT};
}}
QListWidget::item:hover {{ background-color: rgba(255, 255, 255, 14); }}
/* A list of short records, one line each. */
#CompactList {{ font-family: {FONT_MONO}; font-size: {pt(8)}pt; }}
#CompactList::item {{ padding: 0 6px; }}
QListWidget::item:selected {{
    background-color: {ACCENT_SOFT};
    color: {TEXT_BRIGHT};
}}

QCheckBox {{ color: {TEXT}; spacing: 9px; padding: 2px 0; }}
QCheckBox::indicator {{
    width: 15px; height: 15px;
    border: 1px solid rgba(255, 255, 255, 34);
    border-radius: 4px;
    background-color: rgba(0, 0, 0, 92);
}}
QCheckBox::indicator:hover {{ border-color: {ACCENT_LINE}; }}
/* Filled and ticked.  The fill alone is not enough: in dark mode it is pale,
   and a pale box with nothing in it reads as an empty one. */
QCheckBox::indicator:checked {{
    background-color: {ACCENT_STRONG};
    border-color: {ACCENT_LINE};
    image: {_chevron('tick', BG_CARD)};
}}

QSlider::groove:horizontal {{ height: 4px; border-radius: 2px;
                              background: rgba(255, 255, 255, 26); }}
QSlider::sub-page:horizontal {{ height: 4px; border-radius: 2px;
                                background: {ACCENT_STRONG}; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -6px 0;
                              border-radius: 7px; background: {TEXT_BRIGHT}; }}

/* ---- Buttons ------------------------------------------------------- */
QPushButton {{
    background-color: rgba(255, 255, 255, 13);
    border: 1px solid rgba(255, 255, 255, 24);
    border-radius: {RADIUS_CONTROL}px;
    padding: 7px 14px;
    color: {TEXT};
}}
QPushButton:hover   {{ background-color: rgba(255, 255, 255, 26);
                       border-color: rgba(255, 255, 255, 44);
                       color: {TEXT_BRIGHT}; }}
QPushButton:pressed {{ background-color: rgba(0, 0, 0, 60); }}
QPushButton:disabled {{ color: {TEXT_DIM};
                        background-color: rgba(255, 255, 255, 6);
                        border-color: rgba(255, 255, 255, 12); }}

QPushButton[variant="accent"] {{
    background-color: {ACCENT}; border-color: {ACCENT_PRESSED};
    color: {ON_ACCENT}; font-weight: 600;
}}
QPushButton[variant="accent"]:hover   {{ background-color: {ACCENT_HOVER};
                                         border-color: {ACCENT_PRESSED}; }}
QPushButton[variant="accent"]:pressed {{ background-color: {ACCENT_PRESSED}; }}
QPushButton[variant="accent"]:disabled {{
    background-color: {rgba(hex_rgb(ACCENT) + (55,))};
    border-color: {rgba(hex_rgb(ACCENT) + (60,))};
    color: rgba(255, 255, 255, 90); }}

QPushButton[variant="danger"] {{
    background-color: {rgba(hex_rgb(DANGER) + (34,))};
    border: 1px solid {rgba(hex_rgb(DANGER_HOVER) + (130,))};
    color: {DANGER_TEXT}; font-weight: 600;
}}
QPushButton[variant="danger"]:hover   {{ background-color: {DANGER};
                                         border-color: {DANGER_HOVER};
                                         color: #ffffff; }}
QPushButton[variant="danger"]:pressed {{ background-color: {DANGER}; }}
QPushButton[variant="danger"]:disabled {{
    background-color: {rgba(hex_rgb(DANGER) + (14,))};
    border-color: {rgba(hex_rgb(DANGER_HOVER) + (50,))};
    color: {rgba(hex_rgb(DANGER_TEXT) + (90,))}; }}

QPushButton[variant="ready"] {{
    background-color: {rgba(hex_rgb(WARN) + (26,))};
    border: 1px solid {rgba(hex_rgb(WARN) + (130,))};
    color: {WARN}; font-weight: 600;
}}
QPushButton[variant="ready"]:hover {{ background-color: {WARN};
                                      border-color: {WARN};
                                      color: #241a02; }}
QPushButton[variant="ready"]:disabled {{
    background-color: {rgba(hex_rgb(WARN) + (10,))};
    border-color: {rgba(hex_rgb(WARN) + (45,))};
    color: {rgba(hex_rgb(WARN) + (95,))}; }}

/* The one in force out of a set of alternatives -- the operating mode, list
   or grid.  A soft block, like the current tab: it marks a state, and a fill
   in the accent colour would read as the next thing to press. */
QPushButton[variant="chosen"] {{
    background-color: rgba(255, 255, 255, 30);
    border-color: rgba(255, 255, 255, 60);
    color: {TEXT_BRIGHT}; font-weight: 600;
}}

QPushButton[variant="quiet"] {{
    background-color: rgba(255, 255, 255, 8);
    border: 1px solid rgba(255, 255, 255, 18);
    color: {TEXT_MUTED};
}}
QPushButton[variant="quiet"]:hover {{ color: {TEXT_BRIGHT};
                                      background-color: rgba(255, 255, 255, 22);
                                      border-color: rgba(255, 255, 255, 40); }}

/* Buttons that live inside a dense row, where the default 18px side padding
   would eat the label rather than frame it.  The 7px top and bottom is not
   arbitrary: it lands the button on the same height as the QLineEdit beside it.
   They cannot simply share a padding, because the entry is set in the mono face
   and the button in the UI face, and the two have different metrics at the same
   point size -- the 2px trim is that difference.

   The attribute is "density" rather than the more natural "size" because
   ``size`` is already a QWidget property of type QSize: setProperty('size',
   'compact') is silently dropped as an untranslatable type, and the selector
   then matches nothing at all. */
QPushButton[density="compact"] {{ padding: 7px 8px; }}

#SafetyButton {{
    background-color: {rgba(hex_rgb(DANGER) + (38,))};
    border: 1px solid {rgba(hex_rgb(DANGER_HOVER) + (140,))};
    color: {DANGER_TEXT}; font-weight: 700; font-size: {pt(9)}pt;
    padding: 7px 14px; border-radius: {RADIUS_CONTROL}px;
}}
#SafetyButton:hover {{ background-color: {DANGER_HOVER}; color: #ffffff;
                       border-color: {DANGER_HOVER}; }}
#SafetyButton:disabled {{ background-color: rgba(255, 255, 255, 6);
                          border-color: rgba(255, 255, 255, 14);
                          color: {TEXT_DIM}; }}

/* ---- Splitter, scroll --------------------------------------------- */
/* The second row: which parts of the page are showing.  Drawn like the main
   tabs -- no box, a soft block when on -- because they do the same kind of
   job one level down. */
#PanelToggle {{ color: {TEXT_MUTED}; background: transparent;
                border: 1px solid transparent; padding: 5px 11px; }}
#PanelToggle:hover {{ color: {TEXT_BRIGHT};
                      background-color: rgba(255, 255, 255, 13); }}
#PanelToggle:checked {{
    color: {TEXT_BRIGHT};
    background-color: rgba(255, 255, 255, 26);
}}
#PanelToggle:focus {{ border-color: {rgba(tint(ACCENT_LINE, 150))}; }}

/* The edge between the sidebar and the rest: one hairline to look at, a
   wider strip to take hold of. */
#ShellSplit::handle:horizontal {{
    width: 5px; margin: 0; border-radius: 0;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 transparent, stop:0.39 transparent,
        stop:0.4 rgba(255, 255, 255, 24), stop:0.6 rgba(255, 255, 255, 24),
        stop:0.61 transparent, stop:1 transparent);
}}
#ShellSplit::handle:horizontal:hover {{ background: {rgba(tint(ACCENT_LINE, 160))}; }}

QSplitter::handle {{ background-color: rgba(255, 255, 255, 14);
                     margin: 12px 0; border-radius: 2px; }}
QSplitter::handle:horizontal {{ width: 4px; }}
QSplitter::handle:hover {{ background-color: {ACCENT_LINE}; }}

QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px;
                       margin: 2px 0 2px 0; }}
QScrollBar::handle:vertical {{ background: rgba(255, 255, 255, 34);
                               border-radius: 3px; min-height: 32px;
                               margin: 0 2px; }}
QScrollBar::handle:vertical:hover {{ background: rgba(255, 255, 255, 62); }}
QScrollBar:horizontal {{ background: transparent; height: 10px;
                         margin: 0 2px 0 2px; }}
QScrollBar::handle:horizontal {{ background: rgba(255, 255, 255, 34);
                                 border-radius: 3px; min-width: 32px;
                                 margin: 2px 0; }}
QScrollBar::handle:horizontal:hover {{ background: rgba(255, 255, 255, 62); }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---- Log view ------------------------------------------------------ */
QPlainTextEdit {{
    background-color: rgba(0, 0, 0, 92);
    border: 1px solid rgba(255, 255, 255, 20);
    border-radius: {RADIUS_CONTROL}px;
    padding: 7px 9px;
    color: {TEXT_MUTED};
    font-family: {FONT_MONO};
    font-size: {pt(8)}pt;
}}

/* ---- Status bar ---------------------------------------------------- */
/* The standing run state along the bottom, and under it the one-off message,
   which hides itself when there is nothing to say. */
#StatusBar QLabel {{ color: {TEXT}; font-size: {pt(8)}pt;
                     font-family: {FONT_MONO}; }}

QToolTip {{
    background-color: {BG_CARD_ALT};
    color: {TEXT_BRIGHT};
    border: 1px solid {BORDER};
    border-radius: {RADIUS_INPUT}px;
    padding: 6px 9px;
}}
"""


# Build once at import so plain ``theme.ACCENT`` access works immediately.
CONFIG_ERROR = reload_from_disk()
