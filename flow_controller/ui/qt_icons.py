"""Line icons for the window chrome.

Each entry is the body of a 24x24 stroke icon (the Lucide set, ISC licence).
They are rendered from SVG at the size and in the colour asked for, so they
follow the theme and stay sharp on a scaled display -- which the icon fonts
this replaced did not, and which also depended on a font being installed.

Rendering is cached per (name, colour, size), because the same handful of
icons is asked for again on every rebuild of the window.
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

ICONS = {
    'flame': (
        '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 '
        '12c0-1.38-.5-2-1-3-1.07-2.14-.22-4.05 2-6 .5 2.5 2 4.9 4 6.5 2 '
        '1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 '
        '0 2.5 2.5z"/>'),
    'plug': (
        '<path d="M12 22v-5M9 8V2M15 8V2M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 '
        '0 1-4-4V8z"/>'),
    'gauge': (
        '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>'),
    'chart': (
        '<path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/>'),
    'flask': (
        '<path d="M10 2v7.53a2 2 0 0 1-.21.9L4.72 20.55A1 1 0 0 0 5.62 '
        '22h12.76a1 1 0 0 0 .9-1.45l-5.07-10.12a2 2 0 0 '
        '1-.21-.9V2"/><path d="M8.5 2h7M7 16h10"/>'),
    'camera': (
        '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 '
        '0 0 0 2-2V9a2 2 0 0 0-2-2h-3z"/><circle cx="12" cy="13" '
        'r="3"/>'),
    'sparkles': (
        '<path d="M9.94 14.06 8.5 19l-1.44-4.94L2 12.5l5.06-1.44L8.5 '
        '6l1.44 5.06L15 12.5z"/><path d="M18 3v4M16 5h4M19 15v4M17 '
        '17h4"/>'),
    'sun': (
        '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 '
        '4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 '
        '17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'),
    'moon': (
        '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/>'),
    'pencil': (
        '<path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5z"/>'
        '<path d="m15 5 4 4"/>'),
    'trash': (
        '<path d="M3 6h18M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6M8 6V4a2 '
        '2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'),
    'play': (
        '<path d="m6 3 14 9-14 9z"/>'),
    'square': (
        '<rect x="5" y="5" width="14" height="14" rx="2"/>'),
    'rec': (
        '<circle cx="12" cy="12" r="6"/>'),
    'send': (
        '<path d="m22 2-7 20-4-9-9-4z"/><path d="M22 2 11 13"/>'),
    'octagon': (
        '<path d="M7.86 2h8.28L22 7.86v8.28L16.14 22H7.86L2 '
        '16.14V7.86z"/><path d="M9 9h6v6H9z"/>'),
    'layers': (
        '<path d="m12 2 10 5-10 5L2 7z"/><path d="m2 17 10 5 10-5M2 '
        '12l10 5 10-5"/>'),
    'settings': (
        '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 '
        '1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 '
        '0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 '
        '1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 '
        '2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 '
        '1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 '
        '1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 '
        '2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 '
        '1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 '
        '.73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 '
        '0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" '
        'cy="12" r="3"/>'),
    'aperture': (
        '<circle cx="12" cy="12" r="10"/><path d="m14.31 8 5.74 '
        '9.94M9.69 8h11.48M7.38 12l5.74-9.94M9.69 16 3.95 6.06M14.31 '
        '16H2.83M16.62 12l-5.74 9.94"/>'),
    'alert': (
        '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 '
        '21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4M12 17h.01"/>'),
    'panel': (
        '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M15 '
        '3v18"/>'),
    'terminal': (
        '<path d="m4 17 6-6-6-6M12 19h8"/>'),
}

#: Rendered at three times the asked size and marked as such, so one pixmap is
#: sharp at 100 %, 125 %, 150 % and 200 % display scaling.
_OVERSAMPLE = 3

_cache = {}


def pixmap(name, color, size=16, *, opacity=1.0, stroke=1.75, fill='none'):
    """One icon as a pixmap ``size`` logical pixels square."""
    key = (name, str(color), size, opacity, stroke, fill)
    cached = _cache.get(key)
    if cached is not None:
        return cached
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="{fill}" stroke="{color}" stroke-opacity="{opacity}" '
        f'stroke-width="{stroke}" stroke-linecap="round" '
        f'stroke-linejoin="round">{ICONS[name]}</svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode('utf-8')))
    image = QPixmap(size * _OVERSAMPLE, size * _OVERSAMPLE)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    renderer.render(painter)
    painter.end()
    image.setDevicePixelRatio(_OVERSAMPLE)
    _cache[key] = image
    return image


def icon(name, color, size=16, **options):
    """The same, wrapped for a button or a tab."""
    return QIcon(pixmap(name, color, size, **options))
