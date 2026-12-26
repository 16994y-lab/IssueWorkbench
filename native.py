import ctypes
from contextlib import contextmanager
from ctypes import wintypes
from io import BytesIO
import struct
import time
import tkinter as tk
from tkinter import messagebox

from PIL import Image, ImageGrab, ImageTk

from i18n import tr
from theme import action_button, palette as T

USER32 = ctypes.WinDLL('user32', use_last_error=True)
KERNEL32 = ctypes.WinDLL('kernel32', use_last_error=True)
USER32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
USER32.GetAncestor.restype = wintypes.HWND
USER32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
USER32.OpenClipboard.argtypes = [wintypes.HWND]
USER32.GetClipboardData.argtypes = [wintypes.UINT]
USER32.GetClipboardData.restype = wintypes.HANDLE
SHELL32 = ctypes.WinDLL('shell32', use_last_error=True)
SHELL32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
SHELL32.DragQueryFileW.restype = wintypes.UINT
USER32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
USER32.SetClipboardData.restype = wintypes.HANDLE
USER32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
USER32.RegisterClipboardFormatW.restype = wintypes.UINT
USER32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
USER32.MonitorFromPoint.restype = wintypes.HMONITOR
KERNEL32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
KERNEL32.GlobalAlloc.restype = wintypes.HGLOBAL
KERNEL32.GlobalLock.argtypes = [wintypes.HGLOBAL]
KERNEL32.GlobalLock.restype = ctypes.c_void_p
KERNEL32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
KERNEL32.GlobalFree.argtypes = [wintypes.HGLOBAL]
KERNEL32.GlobalFree.restype = wintypes.HGLOBAL


class MonitorInfo(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('bounds', wintypes.RECT), ('work', wintypes.RECT),
                ('flags', wintypes.DWORD)]


USER32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]


_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
_MODIFIERS = {'Ctrl': 2, 'Alt': 1, 'Shift': 4, 'Win': 8}
_FUNCTION_KEYS = {f'F{number}': 0x6F + number for number in range(1, 12)}
_CHARACTER_KEYS = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')
_SUBCLASS_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                     wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
_COMCTL32 = ctypes.WinDLL('comctl32', use_last_error=True)
USER32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
USER32.RegisterHotKey.restype = wintypes.BOOL
USER32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
USER32.UnregisterHotKey.restype = wintypes.BOOL
USER32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
USER32.CreateWindowExW.restype = wintypes.HWND
USER32.DestroyWindow.argtypes = (wintypes.HWND,)
USER32.DestroyWindow.restype = wintypes.BOOL
_COMCTL32.SetWindowSubclass.argtypes = (wintypes.HWND, _SUBCLASS_PROC, ctypes.c_size_t, ctypes.c_size_t)
_COMCTL32.SetWindowSubclass.restype = wintypes.BOOL
_COMCTL32.RemoveWindowSubclass.argtypes = (wintypes.HWND, _SUBCLASS_PROC, ctypes.c_size_t)
_COMCTL32.RemoveWindowSubclass.restype = wintypes.BOOL
_COMCTL32.DefSubclassProc.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_COMCTL32.DefSubclassProc.restype = ctypes.c_ssize_t


def parse_capture_hotkey(value):
    """Return a display name, Windows modifiers, and virtual key for a user shortcut."""
    if isinstance(value, str):
        if not value.strip():
            return '', 0, 0
        parts = [part.strip().upper() for part in value.split('+')]
        modifiers, key = parts[:-1], parts[-1]
        names = [name for name in _MODIFIERS if name.upper() in modifiers]
        valid_key = key in _FUNCTION_KEYS or (key in _CHARACTER_KEYS and any(name != 'Shift' for name in names))
        if len(names) == len(modifiers) and valid_key:
            flags = sum(_MODIFIERS[name] for name in names)
            code = _FUNCTION_KEYS[key] if key in _FUNCTION_KEYS else ord(key)
            return '+'.join([*names, key]), flags, code
    raise ValueError(tr('请输入例如 Ctrl+Shift+S 或 Alt+F2 的组合，留空可关闭。'))


class GlobalCaptureHotkey:
    """A message-only window keeps the registration alive while Tk is hidden."""

    def __init__(self, root, on_capture):
        self.root = root
        self.on_capture = on_capture
        self.window = None
        self.shortcut = ''
        self.active = None
        self.pending = False
        self.timer = None
        self.procedure = _SUBCLASS_PROC(self._message)
        root.bind('<Destroy>', self._on_destroy, add='+')

    def configure(self, value):
        shortcut, flags, code = parse_capture_hotkey(value)
        if shortcut == self.shortcut:
            return shortcut
        if not shortcut:
            self.close()
            return shortcut
        if not self.window:
            self.window = USER32.CreateWindowExW(0, 'STATIC', None, 0, 0, 0, 0, 0, ctypes.c_void_p(-3),
                                                  None, None, None)  # HWND_MESSAGE
            if not self.window or not _COMCTL32.SetWindowSubclass(self.window, self.procedure, 1, 0):
                self.close()
                raise OSError(tr('无法启用 Windows 全局截图快捷键。'))
        previous = self.active
        hotkey_id = 2 if previous and previous[0] == 1 else 1
        if not USER32.RegisterHotKey(self.window, hotkey_id, flags | _MOD_NOREPEAT, code):
            if not previous:
                self.close()
            raise OSError(tr('无法注册 {shortcut}。它可能已被其他程序或 Windows 占用。').format(shortcut=shortcut))
        if previous:
            USER32.UnregisterHotKey(self.window, previous[0])
        self.active = (hotkey_id, flags, code)
        self.shortcut = shortcut
        self.pending = False
        if self.timer is None:
            self.timer = self.root.after(65, self._dispatch)
        return shortcut

    def _message(self, window, message, wparam, lparam, _subclass, _data):
        if message == _WM_HOTKEY and self.active == (wparam, lparam & 0xF, (lparam >> 16) & 0xFFFF):
            self.pending = True
            return 0
        return _COMCTL32.DefSubclassProc(window, message, wparam, lparam)

    def _dispatch(self):
        self.timer = self.root.after(65, self._dispatch) if self.active else None
        if self.pending:
            self.pending = False
            self.on_capture()

    def _on_destroy(self, event):
        if event.widget is self.root:
            self.close()

    def close(self):
        if self.timer is not None:
            try:
                self.root.after_cancel(self.timer)
            except tk.TclError:
                pass
            self.timer = None
        if self.active:
            USER32.UnregisterHotKey(self.window, self.active[0])
        self.active = None
        self.shortcut = ''
        self.pending = False
        if self.window:
            _COMCTL32.RemoveWindowSubclass(self.window, self.procedure, 1)
            USER32.DestroyWindow(self.window)
            self.window = None


def enable_dpi_awareness():
    try:
        USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        USER32.SetProcessDPIAware()


def top_handle(window):
    return USER32.GetAncestor(window.winfo_id(), 2) or window.winfo_id()


def move_window(window, x, y):
    USER32.SetWindowPos(top_handle(window), None, x, y, 0, 0, 0x0015)


def work_area():
    rect = wintypes.RECT()
    if USER32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)


def monitor_area(x, y, *, full=False):
    monitor = USER32.MonitorFromPoint(wintypes.POINT(x, y), 2)
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    if monitor and USER32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        area = info.bounds if full else info.work
        return area.left, area.top, area.right, area.bottom
    return work_area()


def copy_files(window, paths):
    paths = list(paths)
    if not paths:
        raise ValueError(tr('没有可以复制的附件。'))
    names = ('\0'.join(str(path) for path in paths) + '\0\0').encode('utf-16-le')
    data = struct.pack('<IiiII', 20, 0, 0, 0, 1) + names
    put_clipboard(window, 15, data)  # CF_HDROP


@contextmanager
def clipboard_file_paths():
    """Hold a stable CF_HDROP snapshot for a short cache sweep. None means defer."""
    if not USER32.OpenClipboard(None):
        yield None
        return
    try:
        if not USER32.IsClipboardFormatAvailable(15):
            yield ()
            return
        handle = USER32.GetClipboardData(15)
        if not handle:
            yield None
            return
        paths = []
        for index in range(SHELL32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)):
            length = SHELL32.DragQueryFileW(handle, index, None, 0)
            name = ctypes.create_unicode_buffer(length + 1)
            if not length or SHELL32.DragQueryFileW(handle, index, name, length + 1) != length:
                yield None
                return
            paths.append(name.value)
        yield tuple(paths)
    finally:
        USER32.CloseClipboard()


def copy_image(window, image):
    png_id = USER32.RegisterClipboardFormatW('PNG')
    with image.convert('RGBA') as rgba, Image.new('RGB', image.size, 'white') as background:
        alternatives = []
        if png_id:
            with BytesIO() as png:
                rgba.save(png, format='PNG')
                alternatives.append((png_id, png.getvalue()))
        with BytesIO() as bmp:
            background.paste(rgba, mask=rgba.getchannel('A'))
            background.save(bmp, format='BMP')
            dib = bmp.getvalue()[14:]  # CF_DIB omits the BMP file header.
    put_clipboard(window, 8, dib, alternatives=alternatives)


def put_clipboard(window, format_id, data, *, alternatives=()):
    put_clipboard_formats(window, [*alternatives, (format_id, data)])


def put_clipboard_formats(window, formats):
    allocations = {}
    try:
        for format_id, data in formats:
            memory = KERNEL32.GlobalAlloc(0x0002, len(data))
            if not memory:
                raise ctypes.WinError(ctypes.get_last_error())
            allocations[format_id] = memory
            target = KERNEL32.GlobalLock(memory)
            if not target:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                ctypes.memmove(target, data, len(data))
            finally:
                KERNEL32.GlobalUnlock(memory)

        owner = top_handle(window)
        for _attempt in range(6):
            if USER32.OpenClipboard(owner):
                break
            time.sleep(.018)
        else:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not USER32.EmptyClipboard():
                raise ctypes.WinError(ctypes.get_last_error())
            transferred = False
            for format_id, memory in tuple(allocations.items()):
                if USER32.SetClipboardData(format_id, memory):
                    del allocations[format_id]  # The clipboard now owns this allocation.
                    transferred = True
            if not transferred:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            USER32.CloseClipboard()
    finally:
        for memory in allocations.values():
            KERNEL32.GlobalFree(memory)


class ScreenSelection:
    """Pick and adjust a crop against one frozen virtual-desktop frame."""

    def __init__(self, parent, on_complete, *, on_copy=None, on_pin=None, on_annotate=None, keep_selection=False):
        self.on_complete = on_complete
        self.on_copy = on_copy
        self.on_pin = on_pin
        self.on_annotate = on_annotate
        self.keep_selection = keep_selection
        self.image = ImageGrab.grab(all_screens=True, include_layered_windows=True)
        self.width, self.height = self.image.size
        self.left = USER32.GetSystemMetrics(76)
        self.top = USER32.GetSystemMetrics(77)
        self.selection = None
        self.drag = None
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.geometry(f'{self.width}x{self.height}+0+0')
        self.canvas = tk.Canvas(self.window, bg=T.HEADER, bd=0, highlightthickness=0, cursor='crosshair')
        self.canvas.pack(fill='both', expand=True)
        self.actions = self.build_actions()
        self.background = ImageTk.PhotoImage(self.image, master=self.window)
        self.background_item = self.canvas.create_image(0, 0, image=self.background, anchor='nw')
        self.canvas.bind('<Button-1>', self.start)
        self.canvas.bind('<B1-Motion>', self.move)
        self.canvas.bind('<ButtonRelease-1>', self.finish)
        self.canvas.bind('<Motion>', self.hover)
        self.canvas.bind('<Double-Button-1>', self.use_if_inside)
        self.window.bind('<Escape>', lambda _event: self.close(None))
        self.window.bind('<Return>', lambda _event: self.use())
        self.window.bind('<BackSpace>', lambda _event: self.clear())
        self.window.bind('<Button-3>', self.right_click)
        if on_copy is not None:
            self.window.bind('<Control-c>', lambda _event: self.perform(self.on_copy))
        if on_pin is not None:
            self.window.bind('<Control-t>', lambda _event: self.perform(self.on_pin))
        if on_annotate is not None:
            self.window.bind('<KeyPress-a>', lambda _event: self.perform(self.on_annotate))
        for key in ('Left', 'Right', 'Up', 'Down'):
            self.window.bind(f'<{key}>', self.nudge)
        self.resume()

    def resume(self, background=None):
        if background is not None:
            self.background = ImageTk.PhotoImage(background, master=self.window)
            self.canvas.itemconfigure(self.background_item, image=self.background)
        self.window.deiconify()
        self.window.update_idletasks()
        USER32.SetWindowPos(top_handle(self.window), ctypes.c_void_p(-1), self.left, self.top,
                           self.width, self.height, 0x0040)
        self.canvas.focus_force()
        self.redraw()

    def build_actions(self):
        bar = tk.Frame(self.canvas, bg=T.SOFT, bd=0, highlightthickness=1, highlightbackground=T.BORDER)
        options = []
        if self.on_copy is not None:
            options.append(('复制  Ctrl+C', lambda: self.perform(self.on_copy), False))
        if self.on_pin is not None:
            options.append(('贴图  Ctrl+T', lambda: self.perform(self.on_pin), False))
        if self.on_annotate is not None:
            options.append(('标注  A', lambda: self.perform(self.on_annotate), False))
        options.extend([('取消', lambda: self.close(None), False), ('收集  Enter', self.use, True)])
        for title, action, primary in options:
            action_button(bar, text=tr(title), command=action, foreground=T.FOCUS if primary else T.INK,
                          padx=10, pady=4, font=('Microsoft YaHei UI', 9, 'bold' if primary else 'normal')).pack(side='left')
        return bar

    def right_click(self, _event):
        if self.selection and self.drag is None:
            self.clear()
            return 'break'
        return self.close(None)

    def nudge(self, event):
        if not self.valid() or self.drag is not None:
            return None
        left, top, right, bottom = self.selection
        dx, dy = {'Left': (-1, 0), 'Right': (1, 0), 'Up': (0, -1), 'Down': (0, 1)}[event.keysym]
        distance = 10 if event.state & 1 else 1
        dx = max(-left, min(self.width - right, dx * distance))
        dy = max(-top, min(self.height - bottom, dy * distance))
        self.selection = left + dx, top + dy, right + dx, bottom + dy
        self.redraw()
        return 'break'

    def point(self, event):
        return min(self.width, max(0, event.x)), min(self.height, max(0, event.y))

    def hit(self, x, y):
        if not self.selection:
            return ''
        left, top, right, bottom = self.selection
        radius = 9
        if not (left - radius <= x <= right + radius and top - radius <= y <= bottom + radius):
            return ''
        horizontal = 'w' if abs(x - left) <= radius else 'e' if abs(x - right) <= radius else ''
        vertical = 'n' if abs(y - top) <= radius else 's' if abs(y - bottom) <= radius else ''
        return vertical + horizontal or 'move'

    def hover(self, event):
        cursors = {'n': 'sb_v_double_arrow', 's': 'sb_v_double_arrow', 'w': 'sb_h_double_arrow',
                   'e': 'sb_h_double_arrow', 'nw': 'size_nw_se', 'se': 'size_nw_se', 'ne': 'size_ne_sw',
                   'sw': 'size_ne_sw', 'move': 'fleur'}
        self.canvas.configure(cursor=cursors.get(self.hit(*self.point(event)), 'crosshair'))

    def start(self, event):
        x, y = self.point(event)
        mode = self.hit(x, y) or 'new'
        self.drag = mode, x, y, self.selection
        if mode == 'new':
            self.selection = x, y, x, y
        self.redraw()

    def move(self, event):
        if self.drag is None:
            return
        mode, x0, y0, original = self.drag
        x, y = self.point(event)
        if mode == 'new':
            left, top, right, bottom = x0, y0, x, y
        else:
            left, top, right, bottom = original
            if mode == 'move':
                dx = max(-left, min(self.width - right, x - x0))
                dy = max(-top, min(self.height - bottom, y - y0))
                left, top, right, bottom = left + dx, top + dy, right + dx, bottom + dy
            else:
                if 'w' in mode:
                    left = x
                if 'e' in mode:
                    right = x
                if 'n' in mode:
                    top = y
                if 's' in mode:
                    bottom = y
        self.selection = min(left, right), min(top, bottom), max(left, right), max(top, bottom)
        self.redraw()

    def finish(self, event):
        if self.drag is None:
            return
        _, _, _, original = self.drag
        self.move(event)
        self.drag = None
        if not self.valid():
            self.selection = original
        self.redraw()

    def valid(self):
        if not self.selection:
            return False
        left, top, right, bottom = self.selection
        return right - left >= 8 and bottom - top >= 8

    def clear(self):
        self.selection = self.drag = None
        self.redraw()

    def banner(self, x, y, text):
        item = self.canvas.create_text(x, y, anchor='nw', fill=T.HEADER_INK, text=text,
                                       font=('Microsoft YaHei UI', 11, 'bold'), tags='overlay')
        x1, y1, x2, y2 = self.canvas.bbox(item)
        background = self.canvas.create_rectangle(x1 - 9, y1 - 5, x2 + 9, y2 + 5,
                                                  fill=T.HEADER, outline='', tags='overlay')
        self.canvas.tag_lower(background, item)

    def place_actions(self):
        _, top, right, bottom = self.selection
        bar_width, bar_height = self.actions.winfo_reqwidth(), self.actions.winfo_reqheight()
        x_min, y_min, x_max, y_max = monitor_area(self.left + right - 1, self.top + (top + bottom) // 2, full=True)
        x_min, x_max = x_min - self.left, x_max - self.left
        y_min, y_max = y_min - self.top, y_max - self.top
        x = max(x_min + 6, min(x_max - bar_width - 6, right - bar_width))
        if bottom + bar_height + 14 <= y_max:
            y = max(y_min + 6, bottom + 9)
        else:
            y = max(y_min + 6, min(y_max - bar_height - 6, top - bar_height - 38))
        self.canvas.create_window(x, y, window=self.actions, anchor='nw', tags='overlay')

    def redraw(self):
        self.canvas.delete('overlay')
        if not self.selection:
            self.canvas.create_rectangle(0, 0, self.width, self.height, fill='black', outline='', stipple='gray50', tags='overlay')
            pointer_x = self.window.winfo_pointerx() - self.left
            pointer_y = self.window.winfo_pointery() - self.top
            self.banner(max(40, min(self.width - 380, pointer_x - 135)), max(32, min(self.height - 55, pointer_y - 46)),
                        tr('拖动框选截图区域  ·  Esc 取消'))
            return
        left, top, right, bottom = self.selection
        outside = [(0, 0, self.width, top), (0, bottom, self.width, self.height),
                   (0, top, left, bottom), (right, top, self.width, bottom)]
        for rect in outside:
            self.canvas.create_rectangle(*rect, fill='black', outline='', stipple='gray50', tags='overlay')
        self.canvas.create_rectangle(left, top, right, bottom, outline=T.ACCENT_INK, width=4, tags='overlay')
        self.canvas.create_rectangle(left, top, right, bottom, outline=T.ACCENT, width=2, tags='overlay')
        if self.valid():
            for x in (left, (left + right) // 2, right):
                for y in (top, (top + bottom) // 2, bottom):
                    if left < x < right and top < y < bottom:
                        continue
                    self.canvas.create_oval(x - 4, y - 4, x + 4, y + 4, fill=T.ACCENT,
                                            outline=T.ACCENT_INK, tags='overlay')
        label_left = max(12, min(self.width - 160, left + 8))
        self.banner(label_left, max(8, top - 32), f'{right - left} × {bottom - top} px')
        if self.valid() and self.drag is None:
            self.place_actions()

    def use_if_inside(self, event):
        if self.valid() and self.hit(*self.point(event)) == 'move':
            return self.use()
        return None

    def use(self):
        return self.perform(self.on_complete)

    def perform(self, callback):
        if callback is not None and self.valid() and self.window.winfo_exists():
            crop = self.image.crop(self.selection)
            if self.keep_selection and callback is self.on_annotate:
                self.window.withdraw()
                callback(crop)
            else:
                return self.close(crop, callback)
        return 'break'

    def close(self, result, callback=None):
        if self.dispose():
            (callback or self.on_complete)(result)
        return 'break'

    def dispose(self):
        if not self.window.winfo_exists():
            return False
        self.window.destroy()
        self.image.close()
        return True


class PinnedImage:
    """A small independent desktop image window backed by the full-size original."""

    def __init__(self, parent, image):
        self.image = image.copy()
        self.drag = None
        self.photo = None
        self.window = tk.Toplevel(parent)
        self.window.withdraw()
        self.window.title(tr('贴图'))
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.configure(bg=T.BORDER, padx=1, pady=1)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.bind('<Escape>', self.close)
        self.window.bind('<Destroy>', self.on_destroy, add='+')
        self.picture = tk.Label(self.window, bg='white', bd=0, highlightthickness=0, cursor='fleur')
        self.picture.pack(fill='both', expand=True)
        self.picture.bind('<ButtonPress-1>', self.start_drag)
        self.picture.bind('<B1-Motion>', self.move_drag)
        self.picture.bind('<ButtonRelease-1>', self.finish_drag)
        self.picture.bind('<Button-3>', self.context_menu)
        self.picture.bind('<MouseWheel>', self.zoom)
        self.window.bind('<Control-c>', self.copy)
        x, y = self.window.winfo_pointerx(), self.window.winfo_pointery()
        self.scale = 1
        self.show_image(x + 10, y + 10)
        self.window.deiconify()
        self.window.update_idletasks()
        move_window(self.window, *self.position)

    def show_image(self, x, y):
        left, top, right, bottom = monitor_area(x, y)
        source_w, source_h = self.image.size
        self.scale = min(self.scale, (right - left - 12) / source_w, (bottom - top - 12) / source_h)
        width, height = max(1, round(source_w * self.scale)), max(1, round(source_h * self.scale))
        with self.image.resize((width, height), Image.Resampling.LANCZOS) as visible:
            self.photo = ImageTk.PhotoImage(visible, master=self.window)
        self.picture.configure(image=self.photo)
        self.position = (max(left, min(right - width - 2, x)), max(top, min(bottom - height - 2, y)))
        self.window.geometry(f'{width + 2}x{height + 2}')
        self.window.update_idletasks()
        move_window(self.window, *self.position)

    def start_drag(self, event):
        self.picture.focus_set()
        self.drag = event.x_root - self.window.winfo_rootx(), event.y_root - self.window.winfo_rooty()

    def move_drag(self, event):
        if self.drag:
            dx, dy = self.drag
            left, top, right, bottom = monitor_area(event.x_root, event.y_root)
            width, height = self.window.winfo_width(), self.window.winfo_height()
            edge = 28
            x = max(left + min(edge, width) - width, min(right - min(edge, width), event.x_root - dx))
            y = max(top + min(edge, height) - height, min(bottom - min(edge, height), event.y_root - dy))
            move_window(self.window, x, y)

    def finish_drag(self, _event):
        self.drag = None

    def zoom(self, event):
        factor = 1.18 if event.delta > 0 else 1 / 1.18
        floor = min(1.0, 64 / max(self.image.size))
        self.scale = min(4.0, max(floor, self.scale * factor))
        self.show_image(self.window.winfo_rootx(), self.window.winfo_rooty())
        return 'break'

    def context_menu(self, event):
        menu = tk.Menu(self.window, tearoff=False)
        menu.add_command(label=tr('复制图片'), accelerator='Ctrl+C', command=self.copy)
        menu.add_command(label=tr('关闭贴图'), accelerator='Esc', command=self.close)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def copy(self, _event=None):
        try:
            copy_image(self.window, self.image)
        except OSError as error:
            messagebox.showerror(tr('复制贴图失败'), str(error), parent=self.window)
        return 'break'

    def on_destroy(self, event):
        if event.widget is self.window:
            self.image.close()

    def close(self, _event=None):
        if self.window.winfo_exists():
            self.window.destroy()
        return 'break'
