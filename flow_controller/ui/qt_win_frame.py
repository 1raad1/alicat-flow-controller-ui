"""What the native frame was doing for the window, kept without the frame.

Dropping the title bar took the caption *and* the window styles Windows keys
its own window management off.  A frameless Qt window is a ``WS_POPUP``, and a
``WS_POPUP`` is not something the shell will snap: dragging to the top edge,
``Win`` + arrow, the maximise animation and the rounded corners all left with
the bar that was replaced.

None of that is reimplemented here.  Snapping worked out from cursor
coordinates gets multi-monitor and per-monitor DPI wrong, and a control screen
that sits beside the rig software on a second screen is exactly where those
cases show up.  Instead the window keeps the styles an ordinary window has --
``WS_THICKFRAME`` and its neighbours -- and then declines to give the frame any
room: ``WM_NCCALCSIZE`` is answered with *the client area is the whole window*,
so Windows still manages the window as a normal one while drawing none of its
chrome.

One thing has to be paid for by hand.  A maximised window's rect is the work
area **inflated** by the frame Windows believes it has, on the assumption that
the frame will eat the difference.  With the frame folded into the client area
nothing eats it, and the content hangs off all four edges.  The client area is
*not* shrunk to compensate: a see-through frameless Qt window is a layered
window, which Qt paints at the window's full size, and a client area smaller
than the window leaves the picture frozen at the size it had before maximising.
Instead :func:`overhang` reports how far the window reaches past the screen and
the window pads its content by that much.

The frosted look is Windows' own: :func:`set_backdrop` asks the compositor for
the acrylic system backdrop behind every pixel the window leaves transparent.
Nothing is blurred or painted here, so it costs the application nothing.

With no title bar, Windows has to be told which parts of the client area still
behave like one.  ``WM_NCHITTEST`` is answered for the resize edges and, through
a callback, for the empty parts of the top row that drag the window.

Everything here is a no-op off Windows, where the frameless window is the
window manager's business and Qt's own move and resize calls are enough.
"""

from __future__ import annotations

import ctypes
import math
import sys

from PySide6.QtGui import QGuiApplication

IS_WINDOWS = sys.platform == 'win32'

if IS_WINDOWS:  # pragma: no branch - the import itself is the platform test
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_uint]
    _user32.IsZoomed.argtypes = [wintypes.HWND]
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    _user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.c_void_p]
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.c_void_p]
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = ctypes.c_void_p
    _user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint,
                                     ctypes.c_void_p, ctypes.c_void_p]
    _user32.SendMessageW.argtypes = [wintypes.HWND, ctypes.c_uint,
                                     ctypes.c_void_p, ctypes.c_void_p]
    _user32.SendMessageW.restype = ctypes.c_ssize_t

    class _MonitorInfo(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                    ('work', wintypes.RECT), ('flags', wintypes.DWORD)]

    class _Margins(ctypes.Structure):
        _fields_ = [('left', ctypes.c_int), ('right', ctypes.c_int),
                    ('top', ctypes.c_int), ('bottom', ctypes.c_int)]

#: Window styles.  ``WS_THICKFRAME`` is the one snapping actually reads --
#: the shell only snaps windows it believes are resizable -- but the rest come
#: with it: ``WS_MAXIMIZEBOX`` is what makes a drag to the top edge *maximise*
#: rather than merely stop there, and the caption and system menu bits are how
#: the task bar's own right-click menu finds a window's move and size commands.
GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
NATIVE_STYLES = (WS_CAPTION | WS_THICKFRAME | WS_SYSMENU
                 | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_SYSCOMMAND = 0x0112
WM_ENTERSIZEMOVE = 0x0231
WM_EXITSIZEMOVE = 0x0232

#: What ``WM_NCHITTEST`` may answer.  ``HT_CAPTION`` is the one that makes an
#: empty stretch of the top row drag the window, maximise on a double click and
#: restore-then-drag when maximised, all done by Windows rather than by us.
HT_CLIENT = 1
HT_CAPTION = 2
HT_LEFT, HT_RIGHT, HT_TOP, HT_TOPLEFT = 10, 11, 12, 13
HT_TOPRIGHT, HT_BOTTOM, HT_BOTTOMLEFT, HT_BOTTOMRIGHT = 14, 15, 16, 17

#: Width of the strip inside each edge that resizes the window, in logical
#: pixels.  Narrow on purpose: the strip is inside the visible window, so every
#: pixel of it is a pixel of a control that cannot be clicked.
RESIZE_EDGE = 5

SYSTEM_COMMANDS = {'minimise': 0xF020, 'maximise': 0xF030, 'restore': 0xF120}

#: DWM attributes.  The backdrop type is the Windows 11 system backdrop; 3 is
#: acrylic, which stays frosted when the window loses focus, and 1 is none.
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_NONE = 1
DWMSBT_ACRYLIC = 3

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOOWNERZORDER = 0x0200
SWP_FRAMECHANGED = 0x0020

SM_CXSIZEFRAME = 32
SM_CYSIZEFRAME = 33
SM_CXPADDEDBORDER = 92

#: The event types Qt's Windows plugin hands to ``nativeEvent``.  Two of them,
#: because which one arrives depends on whether the message came through the
#: window procedure or the dispatcher.
_MSG_TYPES = (b'windows_generic_MSG', b'windows_dispatcher_MSG')


def is_native(widget=None):
    """Whether Windows is really managing this window.

    False off Windows and under Qt's ``offscreen`` platform, where ``winId``
    is not a window handle and every call below would be made on a number
    Windows has never heard of.
    """
    # ``platformName`` guesses 'windows' before any application exists, so
    # the instance is asked for first: with none, nothing is being managed.
    return (IS_WINDOWS and QGuiApplication.instance() is not None
            and QGuiApplication.platformName() == 'windows')


def transparency_enabled():
    """False when Windows' own *Transparency effects* setting is off.

    The system backdrop is not drawn then, and a window relying on it would
    show plain black where the frosted surface was meant to be.
    """
    if not IS_WINDOWS:
        return False
    import winreg
    try:
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
        ) as key:
            return bool(winreg.QueryValueEx(key, 'EnableTransparency')[0])
    except OSError:
        return True


#: Windows 11 22H2: the first build with a system backdrop a window can ask
#: for.  Before it, back to the first Windows 10, the blur is asked for
#: through the accent policy instead.
BACKDROP_BUILD = 22621
ACCENT_BUILD = 10240
#: Windows 10 1803: the first build with the acrylic accent, whose blur is
#: wider than the plain one's.
ACRYLIC_ACCENT_BUILD = 17134
#: The first Windows 11.  Before it, a window with the acrylic accent trails
#: behind the mouse while it is dragged.
SMOOTH_ACRYLIC_BUILD = 22000

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
#: The acrylic accent lays this colour over its blur: alpha, blue, green, red.
#: With no alpha at all Windows draws no blur, so it is given the least there
#: is; the window's own tint does the colouring.
ACRYLIC_GRADIENT = 0x01000000

#: Windows whose blur is the accent, by handle, so the blur can be made
#: plain while one of them is being dragged.
_ACCENT_WINDOWS = set()


class _AccentPolicy(ctypes.Structure):
    _fields_ = [('state', ctypes.c_int), ('flags', ctypes.c_int),
                ('gradient', ctypes.c_uint), ('animation', ctypes.c_int)]


class _CompositionData(ctypes.Structure):
    _fields_ = [('attribute', ctypes.c_int),
                ('data', ctypes.POINTER(_AccentPolicy)),
                ('size', ctypes.c_size_t)]


def frost_method():
    """How this machine blurs what is behind a window, or ``None``.

    ``'backdrop'`` is the acrylic system backdrop of Windows 11 22H2 and
    later, which brings its own tint.  ``'accent'`` is the blur-behind accent
    of Windows 10 and the first Windows 11, which is a blur and nothing else:
    the window has to lay its own tint over it (see ``qt_theme.FROST_TINT``).
    Which accent that is, is ``accent_policy``'s business.
    """
    if not is_native() or not transparency_enabled():
        return None
    build = sys.getwindowsversion().build
    if build >= BACKDROP_BUILD:
        return 'backdrop'
    if build >= ACCENT_BUILD:
        return 'accent'
    return None


def can_frost():
    """Whether a frosted window is possible on this machine at all."""
    return frost_method() is not None


def accent_policy(enabled, moving=False, build=None):
    """The accent a window is given, as ``(state, gradient)``.

    The acrylic accent is used wherever Windows has it, because its blur is
    the widest the accent call offers; Windows fixes the width, and there is
    nothing to ask for beyond it.  On Windows 10 a window with that accent
    trails behind the mouse while it is dragged, so for as long as a window
    is ``moving`` it is given the plain blur instead.
    """
    if not enabled:
        return ACCENT_DISABLED, 0
    build = sys.getwindowsversion().build if build is None else build
    if build < ACRYLIC_ACCENT_BUILD or (moving and build < SMOOTH_ACRYLIC_BUILD):
        return ACCENT_ENABLE_BLURBEHIND, 0
    return ACCENT_ENABLE_ACRYLICBLURBEHIND, ACRYLIC_GRADIENT


def _set_accent(hwnd, enabled, moving=False):
    state, gradient = accent_policy(enabled, moving)
    policy = _AccentPolicy(state, 0, gradient, 0)
    data = _CompositionData(WCA_ACCENT_POLICY, ctypes.pointer(policy),
                            ctypes.sizeof(policy))
    call = _user32.SetWindowCompositionAttribute
    call.argtypes = [wintypes.HWND, ctypes.POINTER(_CompositionData)]
    call.restype = ctypes.c_int
    (_ACCENT_WINDOWS.add if enabled else _ACCENT_WINDOWS.discard)(hwnd.value)
    return bool(call(hwnd, ctypes.byref(data)))


def set_backdrop(widget, frosted, dark=True, method=None):
    """Blur what is behind ``widget``'s window, or stop blurring it.

    Only has an effect on a window created with a translucent background: the
    blur shows through whatever the window leaves unpainted.  ``dark`` picks
    the dark or the light acrylic where Windows supplies the tint.  ``method``
    is ``frost_method()`` unless given.  Returns whether a request was made.
    """
    if not is_native(widget):
        return False
    hwnd = wintypes.HWND(int(widget.winId()))
    dwm = ctypes.windll.dwmapi
    dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                          ctypes.c_void_p, wintypes.DWORD]
    dwm.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.c_void_p]
    flag = ctypes.c_int(1 if dark else 0)
    dwm.DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE,
                              ctypes.byref(flag), ctypes.sizeof(flag))
    method = frost_method() if method is None else method
    if method == 'accent' or (
            method is None
            and sys.getwindowsversion().build < BACKDROP_BUILD):
        return _set_accent(hwnd, bool(frosted) and method == 'accent')
    blurred = bool(frosted) and method == 'backdrop'
    if blurred:
        # A margin of -1 on every side is "the whole window is frame", which is
        # what lets the backdrop reach the client area.
        margins = _Margins(-1, -1, -1, -1)
        dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
    kind = ctypes.c_int(DWMSBT_ACRYLIC if blurred else DWMSBT_NONE)
    dwm.DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE,
                              ctypes.byref(kind), ctypes.sizeof(kind))
    return True


def is_zoomed(widget):
    """Whether Windows has the window maximised (Qt's own flag can lag)."""
    if not is_native(widget):
        return bool(widget.isMaximized())
    return bool(_user32.IsZoomed(wintypes.HWND(int(widget.winId()))))


def system_command(widget, name):
    """Minimise, maximise or restore exactly as the title bar buttons would.

    Handing the command to Windows keeps the animation and leaves the window
    in the state snapping expects; Qt's ``showMaximized`` moves a frameless
    window to the work area by hand and Windows never learns it is maximised.
    Returns ``False`` where Windows is not managing the window, so the caller
    can fall back to Qt.
    """
    if not is_native(widget):
        return False
    _user32.PostMessageW(wintypes.HWND(int(widget.winId())), WM_SYSCOMMAND,
                         SYSTEM_COMMANDS[name], 0)
    return True


def overhang(widget):
    """How far a maximised window reaches past its screen, in logical pixels.

    Zero when the window is not maximised.  Rounded up, so the content is never
    cut off; the pixel or so left over shows the window's own background.
    """
    if not is_native(widget):
        return 0
    hwnd = wintypes.HWND(int(widget.winId()))
    if not _user32.IsZoomed(hwnd) or widget.isFullScreen():
        return 0
    rect = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    info = _MonitorInfo()
    info.size = ctypes.sizeof(info)
    if _user32.GetMonitorInfoW(_user32.MonitorFromWindow(hwnd, 2),
                               ctypes.byref(info)):
        pixels = max(0, info.work.left - rect.left, info.work.top - rect.top)
    else:
        pixels = _frame_thickness(int(widget.winId()))[0]
    return math.ceil(pixels / (widget.devicePixelRatioF() or 1.0))


def hit_test(widget, x, y):
    """What Windows is told is at client pixel ``(x, y)``.  For tests."""
    if not is_native(widget):
        return None
    hwnd = wintypes.HWND(int(widget.winId()))
    point = wintypes.POINT(int(x), int(y))
    _user32.ClientToScreen(hwnd, ctypes.byref(point))
    return _user32.SendMessageW(hwnd, WM_NCHITTEST, 0,
                                ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF))


def enable(widget):
    """Give ``widget``'s frameless window the styles Windows snaps by.

    Returns whether anything was done, so the caller can tell a window that
    now behaves natively from one still relying on Qt alone.  Safe to call
    more than once: the styles are OR-ed in, and re-announcing the frame
    change is what re-triggers the ``WM_NCCALCSIZE`` that hides it.
    """
    if not is_native(widget):
        return False
    hwnd = int(widget.winId())
    if not hwnd:
        return False
    style = _user32.GetWindowLongW(hwnd, GWL_STYLE)
    _user32.SetWindowLongW(hwnd, GWL_STYLE, style | NATIVE_STYLES)
    # Without this the new styles sit unread until something else forces a
    # frame recalculation, and the window keeps the geometry it was created
    # with -- native behaviour that only starts after the first resize.
    _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER
                         | SWP_NOOWNERZORDER | SWP_FRAMECHANGED)
    return True


def handle_native_event(widget, message_type, message, caption_at=None):
    """Answer the messages a window without a title bar has to answer itself.

    ``None`` means *not ours*, which the caller passes on to Qt.

    ``WM_NCCALCSIZE`` is answered with ``0``: keep the proposed rectangle as
    the client area, leaving the non-client area -- the border and caption
    Windows would otherwise draw over the top of ours -- nothing to occupy.

    ``WM_NCHITTEST`` is answered for the resize strip inside each edge and for
    the drag area.  ``caption_at(x, y)`` takes a point in client pixels and
    says whether it is an empty part of the top row; everything else is left
    to Qt, which reports it as ordinary client area.
    """
    if not is_native(widget) or bytes(message_type) not in _MSG_TYPES:
        return None
    msg = wintypes.MSG.from_address(int(message))
    if msg.message in (WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE):
        # The start and the end of a drag or a resize: see ``accent_policy``.
        if msg.hWnd in _ACCENT_WINDOWS:
            _set_accent(wintypes.HWND(msg.hWnd), True,
                        moving=msg.message == WM_ENTERSIZEMOVE)
        return None
    if msg.message == WM_NCCALCSIZE:
        # wParam clear means Windows is only asking where the client area
        # *would* be; there is no rectangle to adjust and the default answer
        # is right.
        if not msg.wParam or not msg.lParam:
            return None
        return True, 0
    if msg.message != WM_NCHITTEST:
        return None
    hwnd = wintypes.HWND(msg.hWnd)
    x = ctypes.c_short(msg.lParam & 0xFFFF).value
    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
    if not _user32.IsZoomed(hwnd) and not widget.isFullScreen():
        rect = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
        dpi = _user32.GetDpiForWindow(hwnd) if hasattr(
            _user32, 'GetDpiForWindow') else 96
        edge = max(1, round(RESIZE_EDGE * (dpi or 96) / 96))
        corner = 2 * edge
        left, right = x - rect.left < edge, rect.right - x <= edge
        top, bottom = y - rect.top < edge, rect.bottom - y <= edge
        near_left, near_right = x - rect.left < corner, rect.right - x <= corner
        near_top, near_bottom = y - rect.top < corner, rect.bottom - y <= corner
        if (top or bottom) and (near_left or near_right):
            if top:
                return True, HT_TOPLEFT if near_left else HT_TOPRIGHT
            return True, HT_BOTTOMLEFT if near_left else HT_BOTTOMRIGHT
        if (left or right) and (near_top or near_bottom):
            if near_top:
                return True, HT_TOPLEFT if left else HT_TOPRIGHT
            return True, HT_BOTTOMLEFT if left else HT_BOTTOMRIGHT
        for hit, code in ((top, HT_TOP), (bottom, HT_BOTTOM),
                          (left, HT_LEFT), (right, HT_RIGHT)):
            if hit:
                return True, code
    if caption_at is not None:
        point = wintypes.POINT(x, y)
        _user32.ScreenToClient(hwnd, ctypes.byref(point))
        if caption_at(point.x, point.y):
            return True, HT_CAPTION
    return None


def _frame_thickness(hwnd):
    """The frame Windows believes the window has, in pixels.

    Only the fallback for :func:`overhang`, which measures the real overhang
    from the window and monitor rectangles when it can.

    Read per-monitor where Windows can: on a mixed-DPI desk the frame is a
    different number of pixels on each screen, and a thickness measured
    against the primary monitor would leave a gap on one and a clipped edge
    on the other.
    """
    dpi = 0
    if hasattr(_user32, 'GetDpiForWindow'):
        dpi = _user32.GetDpiForWindow(hwnd)
    if dpi and hasattr(_user32, 'GetSystemMetricsForDpi'):
        def metric(index):
            return _user32.GetSystemMetricsForDpi(index, dpi)
    else:
        metric = _user32.GetSystemMetrics
    padding = metric(SM_CXPADDEDBORDER)
    return metric(SM_CXSIZEFRAME) + padding, metric(SM_CYSIZEFRAME) + padding
