"""A no-activate action row beside the Windows caption controls."""

import ctypes as ct
from ctypes import wintypes as win
from functools import lru_cache
import os
from pathlib import Path
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont

from i18n import tr
from native import top_handle
from theme import get_theme, palette as T


_USER = ct.WinDLL('user32', use_last_error=True)
_DWM = ct.WinDLL('dwmapi')
_GDI = ct.WinDLL('gdi32')
_KERNEL = ct.WinDLL('kernel32')
_LRESULT = ct.c_ssize_t
_PROC = ct.WINFUNCTYPE(_LRESULT, win.HWND, win.UINT, win.WPARAM, win.LPARAM)

WM_MOUSEACTIVATE = 0x0021
WM_PAINT = 0x000F
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSELEAVE = 0x02A3
WM_CANCELMODE = 0x001F
WM_GETTITLEBARINFOEX = 0x033F
DWMWA_CAPTION_BUTTON_BOUNDS = 5
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WS_POPUP = 0x80000000
GWL_EXSTYLE = -20
GW_HWNDPREV = 3
HWND_TOPMOST = ct.c_void_p(-1)
HWND_NOTOPMOST = ct.c_void_p(-2)
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_NOOWNERZORDER = 0x0200
SW_HIDE = 0
MA_NOACTIVATE = 3
TME_LEAVE = 2
IDC_HAND = 32649
STATE_SYSTEM_INVISIBLE = 0x8000
PIN = 'pin'
SYMBOLS = frozenset(('☀', '☾'))
FONT_DIRECTORY = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'


class _TitleBarInfo(ct.Structure):
    _fields_ = [('size', win.DWORD), ('title', win.RECT), ('states', win.DWORD * 6), ('buttons', win.RECT * 6)]


class _WindowClass(ct.Structure):
    _fields_ = [('style', win.UINT), ('procedure', _PROC), ('class_extra', ct.c_int), ('window_extra', ct.c_int),
                ('instance', win.HINSTANCE), ('icon', win.HICON), ('cursor', win.HANDLE), ('background', win.HBRUSH),
                ('menu', win.LPCWSTR), ('name', win.LPCWSTR)]


class _TrackMouse(ct.Structure):
    _fields_ = [('size', win.DWORD), ('flags', win.DWORD), ('window', win.HWND), ('hover_time', win.DWORD)]


class _BitmapInfo(ct.Structure):
    _fields_ = [('size', win.DWORD), ('width', win.LONG), ('height', win.LONG), ('planes', win.WORD),
                ('bit_count', win.WORD), ('compression', win.DWORD), ('image_size', win.DWORD),
                ('x_pels', win.LONG), ('y_pels', win.LONG), ('colors', win.DWORD), ('important', win.DWORD)]


class _PaintInfo(ct.Structure):
    _fields_ = [('dc', win.HDC), ('erase', win.BOOL), ('area', win.RECT), ('restore', win.BOOL),
                ('update', win.BOOL), ('reserved', win.BYTE * 32)]


def _declare(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


GetWindowRect = _declare(_USER, 'GetWindowRect', win.BOOL, win.HWND, ct.POINTER(win.RECT))
GetWindow = _declare(_USER, 'GetWindow', win.HWND, win.HWND, win.UINT)
GetWindowLong = _declare(_USER, 'GetWindowLongPtrW', ct.c_ssize_t, win.HWND, ct.c_int)
IsWindowVisible = _declare(_USER, 'IsWindowVisible', win.BOOL, win.HWND)
IsIconic = _declare(_USER, 'IsIconic', win.BOOL, win.HWND)
SendMessage = _declare(_USER, 'SendMessageW', _LRESULT, win.HWND, win.UINT, win.WPARAM, win.LPARAM)
DefWindowProc = _declare(_USER, 'DefWindowProcW', _LRESULT, win.HWND, win.UINT, win.WPARAM, win.LPARAM)
RegisterClass = _declare(_USER, 'RegisterClassW', win.ATOM, ct.POINTER(_WindowClass))
UnregisterClass = _declare(_USER, 'UnregisterClassW', win.BOOL, win.LPCWSTR, win.HINSTANCE)
LoadCursor = _declare(_USER, 'LoadCursorW', win.HANDLE, win.HINSTANCE, ct.c_void_p)
CreateWindow = _declare(_USER, 'CreateWindowExW', win.HWND, win.DWORD, win.LPCWSTR, win.LPCWSTR, win.DWORD,
                        ct.c_int, ct.c_int, ct.c_int, ct.c_int, win.HWND, win.HMENU, win.HINSTANCE, ct.c_void_p)
DestroyWindow = _declare(_USER, 'DestroyWindow', win.BOOL, win.HWND)
ShowWindow = _declare(_USER, 'ShowWindow', win.BOOL, win.HWND, ct.c_int)
TrackMouse = _declare(_USER, 'TrackMouseEvent', win.BOOL, ct.POINTER(_TrackMouse))
SetWindowText = _declare(_USER, 'SetWindowTextW', win.BOOL, win.HWND, win.LPCWSTR)
SetWindowPos = _declare(_USER, 'SetWindowPos', win.BOOL, win.HWND, win.HWND, ct.c_int, ct.c_int,
                        ct.c_int, ct.c_int, win.UINT)
BeginPaint = _declare(_USER, 'BeginPaint', win.HDC, win.HWND, ct.POINTER(_PaintInfo))
EndPaint = _declare(_USER, 'EndPaint', win.BOOL, win.HWND, ct.POINTER(_PaintInfo))
InvalidateRect = _declare(_USER, 'InvalidateRect', win.BOOL, win.HWND, ct.c_void_p, win.BOOL)
UpdateWindow = _declare(_USER, 'UpdateWindow', win.BOOL, win.HWND)
GetWindowAttribute = _declare(_DWM, 'DwmGetWindowAttribute', ct.c_long, win.HWND, win.DWORD, ct.c_void_p, win.DWORD)
SetWindowAttribute = _declare(_DWM, 'DwmSetWindowAttribute', ct.c_long, win.HWND, win.DWORD, ct.c_void_p, win.DWORD)
GetModuleHandle = _declare(_KERNEL, 'GetModuleHandleW', win.HMODULE, win.LPCWSTR)
StretchDIBits = _declare(_GDI, 'StretchDIBits', ct.c_int, win.HDC, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
                         ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_void_p, ct.POINTER(_BitmapInfo),
                         win.UINT, win.DWORD)
GetDpiForWindow = (_declare(_USER, 'GetDpiForWindow', win.UINT, win.HWND)
                   if hasattr(_USER, 'GetDpiForWindow') else lambda _window: 96)


def _colorref(color):
    red, green, blue = bytes.fromhex(color[1:])
    return win.DWORD(red | (green << 8) | (blue << 16))


def apply_window_chrome(window):
    """Match native caption colors when supported by Windows."""
    owner = top_handle(window)
    dark = win.BOOL(get_theme() == 'dark')
    if SetWindowAttribute(owner, DWMWA_USE_IMMERSIVE_DARK_MODE, ct.byref(dark), ct.sizeof(dark)):
        SetWindowAttribute(owner, 19, ct.byref(dark), ct.sizeof(dark))
    # DWM accepts the caption color on Windows 11, but fails to read it back.
    # Reuse the exact accepted fill beneath our action labels and pin.
    background = _colorref(T.HEADER)
    result = SetWindowAttribute(owner, DWMWA_CAPTION_COLOR, ct.byref(background), ct.sizeof(background))
    window._desk_caption_background = T.HEADER if result == 0 else None
    ink = _colorref(T.HEADER_INK)
    SetWindowAttribute(owner, DWMWA_TEXT_COLOR, ct.byref(ink), ct.sizeof(ink))


def _caption_box(owner):
    frame = win.RECT()
    if not GetWindowRect(owner, ct.byref(frame)):
        return None
    info = _TitleBarInfo()
    info.size = ct.sizeof(info)
    SendMessage(owner, WM_GETTITLEBARINFOEX, 0, ct.addressof(info))
    minimize = info.buttons[2]
    dpi = GetDpiForWindow(owner) or 96
    if (minimize.right <= minimize.left or minimize.bottom <= minimize.top
            or info.states[2] & STATE_SYSTEM_INVISIBLE):
        buttons = win.RECT()
        if GetWindowAttribute(owner, DWMWA_CAPTION_BUTTON_BOUNDS, ct.byref(buttons), ct.sizeof(buttons)):
            return None
        if buttons.right <= buttons.left or buttons.bottom <= buttons.top:
            return None
        width = round(44 * dpi / 96)
        minimize = win.RECT(frame.left + buttons.left, frame.top + buttons.top,
                            frame.left + buttons.left + width, frame.top + buttons.bottom)
    visible = win.RECT()
    if GetWindowAttribute(owner, DWMWA_EXTENDED_FRAME_BOUNDS, ct.byref(visible), ct.sizeof(visible)):
        visible = frame
    inset = max(1, round(dpi / 48))
    width = min(minimize.right - minimize.left, round(34 * dpi / 96))
    top = max(minimize.top, visible.top + inset)
    bottom = min(minimize.bottom, visible.bottom - inset)
    height = min(bottom - top, round(23 * dpi / 96))
    left = minimize.left - width
    if left < max(visible.left, info.title.left) + round(92 * dpi / 96) or height < 12 or width < 16:
        return None
    return left, top + (bottom - top - height) // 2, width, height, dpi


def _pin_glyph(height, dpi, pinned, supersample):
    foreground = T.ACCENT
    glyph_size = max(13, min(height * 3 // 4, round(19 * dpi / 96))) * supersample
    glyph = Image.new('RGBA', (glyph_size, glyph_size))
    draw = ImageDraw.Draw(glyph)

    def points(coordinates):
        return [(round(x * glyph_size), round(y * glyph_size)) for x, y in coordinates]

    body = points(((.29, .18), (.71, .18), (.74, .24), (.65, .38), (.65, .46), (.77, .58),
                   (.77, .65), (.23, .65), (.23, .58), (.35, .46), (.35, .38), (.26, .24)))
    line = max(supersample, round(glyph_size / 14))
    if pinned:
        draw.polygon(body, fill=foreground)
    else:
        draw.line(body + body[:1], fill=foreground, width=line, joint='curve')
    draw.line(points(((.5, .65), (.5, .87))), fill=foreground, width=line)
    if not pinned:
        glyph = glyph.rotate(-40, resample=Image.Resampling.BICUBIC)
    return glyph


def _icon(width, height, dpi, pinned, dark, hover, pressed, background=None, actions=(), highlight=None):
    supersample = 3
    full_size = width * supersample, height * supersample
    tile = Image.new('RGBA', full_size, background or ('#202020' if dark else '#f3f3f3'))
    draw = ImageDraw.Draw(tile)
    ink = T.HEADER_INK
    for key, label, start, stop in actions:
        center_x = (start + stop) * supersample / 2
        font = _caption_font(dpi * supersample, label in SYMBOLS)
        color = T.ACCENT if key in (hover, pressed, highlight) else ink
        draw.text((center_x, full_size[1] / 2), label, font=font, anchor='mm', fill=color)
    glyph = _pin_glyph(height, dpi, pinned, supersample)
    pin_left = actions[-1][3] if actions else 0
    pin_center = (pin_left + width) * supersample // 2
    tile.alpha_composite(glyph, (pin_center - glyph.width // 2, (full_size[1] - glyph.height) // 2))
    return tile.resize((width, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=32)
def _caption_font(dpi, symbol=False):
    size = round((16 if symbol else 13) * dpi / 96)
    names = ('seguisym.ttf', 'segoeui.ttf') if symbol else ('msyh.ttc', 'segoeui.ttf')
    for name in names:
        try:
            return ImageFont.truetype(str(FONT_DIRECTORY / name), size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _label_width(label, dpi):
    # Measure and draw at the same scale to avoid clipping glyphs at the divider.
    font = _caption_font(dpi * 3, label in SYMBOLS)
    return round(font.getlength(label) / 3)


class CaptionPin:
    """Owned action row that preserves the native window controls and input focus."""

    def __init__(self, root, on_toggle):
        self.root = root
        self.on_toggle = on_toggle
        self.owner = None
        self.hwnd = None
        self.requested = False
        self.pinned = False
        self.hover = None
        self.pressed = None
        self.closed = False
        self.shown = False
        self.placement = None
        self.drawing = None
        self.picture = None
        self.pending = None
        self.paint_settle = None
        self.input_timer = None
        self.track_needed = False
        self.tracking = False
        self.clicks_queued = []
        self.actions = ()
        self.commands = {PIN: on_toggle}
        self.zones = ()
        self.show_actions = True
        self.highlighted_action = None
        self._procedure = _PROC(self._message)
        self._class_name = f'IssueDeskCaptionPin_{id(self):x}'
        self._instance = GetModuleHandle(None)
        self._bindings = [(event, root.bind(event, self._watch, add='+'))
                          for event in ('<Configure>', '<Map>', '<Unmap>', '<Destroy>')]
        self._registered = False

    def set_actions(self, actions):
        entries = tuple(actions)
        self.actions = tuple((key, label) for key, label, _callback in entries)
        self.commands = {key: callback for key, _label, callback in entries}
        self.commands[PIN] = self.on_toggle

    @property
    def actions_shown(self):
        return self.shown and bool(self.zones)

    def action_anchor(self, key):
        """Return the menu anchor below a native action in screen coordinates."""
        if self.actions_shown:
            x, y, _width, height, dpi = self.placement
            for action, _label, start, _stop in self.zones:
                if action == key:
                    return x + start, y + height + max(1, round(dpi / 48))
        return None

    def highlight_action(self, key):
        self.highlighted_action = key
        self._refresh()

    def update(self, visible, pinned, *, show_actions=True):
        self.requested = bool(visible)
        self.pinned = bool(pinned)
        self.show_actions = show_actions
        return self._refresh()

    def _layout_actions(self, owner, position):
        if not self.show_actions or not self.actions:
            return position, ()
        x, y, width, height, dpi = position
        frame = win.RECT()
        if not GetWindowRect(owner, ct.byref(frame)):
            return position, ()
        minimum = frame.left + _label_width(self.root.title(), dpi) + round(47 * dpi / 96)
        padding = round(16 * dpi / 96)
        zones = []
        start = 0
        for key, label in self.actions:
            stop = start + max(round(26 * dpi / 96), _label_width(label, dpi) + padding)
            zones.append((key, label, start, stop))
            start = stop
        if x - start < minimum:
            return position, ()
        return (x - start, y, width + start, height, dpi), tuple(zones)

    def _watch(self, event):
        if event.widget is not self.root or self.closed:
            return
        if event.type == tk.EventType.Destroy:
            self.close()
        elif event.type == tk.EventType.Unmap:
            self._hide()
        elif self.requested and self.pending is None:
            self.pending = self.root.after_idle(self._scheduled_refresh)

    def _scheduled_refresh(self):
        self.pending = None
        self._refresh()

    def _create(self, owner):
        if not self._registered:
            info = _WindowClass(0, self._procedure, 0, 0, self._instance, None,
                                LoadCursor(None, IDC_HAND), None, None, self._class_name)
            self._registered = bool(RegisterClass(ct.byref(info)))
        if not self._registered:
            return False
        self.hwnd = CreateWindow(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                                 self._class_name, tr('置顶'), WS_POPUP, 0, 0, 1, 1, owner, None, self._instance, None)
        self.owner = owner
        self.drawing = None
        self.placement = None
        return bool(self.hwnd)

    def _refresh(self):
        if self.closed or not self.requested:
            return self._hide()
        try:
            owner = top_handle(self.root)
        except tk.TclError:
            return self._hide()
        if not IsWindowVisible(owner) or IsIconic(owner):
            return self._hide()
        position = _caption_box(owner)
        if not position:
            return self._hide()
        if self.hwnd and self.owner != owner:
            self._destroy_window()
        if not self.hwnd and not self._create(owner):
            return False
        dark = get_theme() == 'dark'
        background = getattr(self.root, '_desk_caption_background', None)
        position, zones = self._layout_actions(owner, position)
        x, y, width, height, dpi = position
        moved = position != self.placement or not self.shown
        if zones != self.zones:
            self.hover = self.pressed = None
            self.zones = zones
        drawing = (width, height, dpi, self.pinned, dark, self.hover, self.pressed, background,
                   zones, self.highlighted_action)
        pin_changed = self.drawing is None or self.drawing[3] != self.pinned
        if pin_changed:
            SetWindowText(self.hwnd, tr('取消置顶' if self.pinned else '置顶'))
        if moved:
            if not SetWindowPos(self.hwnd, None, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW):
                return self._hide()
            self.placement = position
        self.shown = True
        self._paint_icon(drawing)
        if moved or pin_changed:
            UpdateWindow(self.hwnd)
            if self.paint_settle is None:
                self.paint_settle = self.root.after(30, self._settle_caption)
            self._match_owner_z_order(owner, x, y, width, height, True)
        self._schedule_input()
        return True

    def _paint_icon(self, drawing):
        if drawing != self.drawing:
            self.picture = _icon(*drawing).tobytes('raw', 'BGRA')
            self.drawing = drawing
            InvalidateRect(self.hwnd, None, False)

    def _schedule_input(self):
        if self.shown and not self.closed and self.input_timer is None:
            self.input_timer = self.root.after(25, self._dispatch_input)

    def _dispatch_input(self):
        self.input_timer = None
        if not self.shown or self.closed or not self.hwnd:
            return
        clicks, self.clicks_queued = self.clicks_queued, []
        try:
            if self.track_needed:
                self.track_needed = False
                self.tracking = True
                target = _TrackMouse(ct.sizeof(_TrackMouse), TME_LEAVE, self.hwnd, 0)
                if not TrackMouse(ct.byref(target)):
                    self.tracking = False
            if self.drawing is not None:
                self._paint_icon(self.drawing[:5] + (self.hover, self.pressed) + self.drawing[7:])
            # Native mouse messages only queue state. Toggling Tk and changing
            # the owning HWND's z-order must happen after the WndProc returns.
            for key in clicks:
                if not self.shown or self.closed:
                    break
                callback = self.commands.get(key)
                if callback is not None:
                    callback()
        finally:
            self._schedule_input()

    def _settle_caption(self):
        self.paint_settle = None
        if not self.closed and self.shown and self.requested and IsWindowVisible(self.owner):
            # Tk updates the owner caption asynchronously after show or resize.
            # Briefly defer a final z-order synchronization until that update.
            self._match_owner_z_order(self.owner, *self.placement[:4], True)

    def _match_owner_z_order(self, owner, x, y, width, height, refresh):
        # Tk can leave an already visible owned window in the old topmost band
        # when its parent is unpinned. Reassert the band after painting so DWM
        # composites the caption button, then keep it directly above the owner.
        owner_topmost = bool(GetWindowLong(owner, GWL_EXSTYLE) & WS_EX_TOPMOST)
        popup_topmost = bool(GetWindowLong(self.hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)
        if refresh or owner_topmost != popup_topmost:
            band = HWND_TOPMOST if owner_topmost else HWND_NOTOPMOST
            SetWindowPos(self.hwnd, band, x, y, width, height, SWP_NOACTIVATE | SWP_NOOWNERZORDER)
        previous = GetWindow(owner, GW_HWNDPREV)
        if previous and previous != self.hwnd and bool(GetWindowLong(previous, GWL_EXSTYLE) & WS_EX_TOPMOST) == owner_topmost:
            SetWindowPos(self.hwnd, previous, x, y, width, height, SWP_NOACTIVATE | SWP_NOOWNERZORDER)

    def _hide(self):
        if self.hwnd and self.shown:
            ShowWindow(self.hwnd, SW_HIDE)
        self.shown = False
        self.hover = self.pressed = None
        self.track_needed = self.tracking = False
        self.clicks_queued.clear()
        return False

    def _hit_action(self, lparam):
        width, height = self.placement[2:4]
        x = ct.c_short(lparam & 0xffff).value
        y = ct.c_short((lparam >> 16) & 0xffff).value
        if not (0 <= x < width and 0 <= y < height):
            return None
        for key, _label, start, stop in self.zones:
            if start <= x < stop:
                return key
        return PIN

    def _message(self, window, message, wparam, lparam):
        if message == WM_PAINT:
            paint = _PaintInfo()
            dc = BeginPaint(window, ct.byref(paint))
            try:
                if dc and self.picture is not None:
                    width, height = self.drawing[:2]
                    header = _BitmapInfo(ct.sizeof(_BitmapInfo), width, -height, 1, 32, 0, width * height * 4)
                    StretchDIBits(dc, 0, 0, width, height, 0, 0, width, height, self.picture, ct.byref(header),
                                  0, 0x00CC0020)
            finally:
                EndPaint(window, ct.byref(paint))
            return 0
        if message == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if window == self.hwnd and self.shown and not self.closed:
            if message == WM_MOUSEMOVE:
                self.hover = self._hit_action(lparam)
                self.track_needed = not self.tracking
                return 0
            if message in (WM_MOUSELEAVE, WM_CANCELMODE):
                self.hover = self.pressed = None
                self.track_needed = self.tracking = False
                return 0
            if message == WM_LBUTTONDOWN:
                self.pressed = self._hit_action(lparam)
                return 0
            if message == WM_LBUTTONUP and self.pressed:
                key, self.pressed = self.pressed, None
                if key == self._hit_action(lparam):
                    self.clicks_queued.append(key)
                return 0
        if message == WM_LBUTTONUP:
            return 0
        return DefWindowProc(window, message, wparam, lparam)

    def _destroy_window(self):
        if self.hwnd:
            DestroyWindow(self.hwnd)
            self.hwnd = None
        self.shown = False

    def close(self):
        if self.closed:
            return
        self.closed = True
        self._destroy_window()
        if self._registered:
            UnregisterClass(self._class_name, self._instance)
            self._registered = False
        try:
            for callback in (self.pending, self.paint_settle, self.input_timer):
                if callback is not None:
                    self.root.after_cancel(callback)
            for event, binding in self._bindings:
                if binding:
                    self.root.unbind(event, binding)
        except tk.TclError:
            pass
