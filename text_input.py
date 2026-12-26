"""Preserve Windows Unicode packet input in the bundled Tk 8.6 editor."""

import ctypes as ct
from ctypes import wintypes as win


WM_NCDESTROY = 0x0082
WM_KEYDOWN = 0x0100
WM_CHAR = 0x0102
WM_SYSKEYDOWN = 0x0104
WM_UNICHAR = 0x0109
WM_PASTE = 0x0302
VK_PACKET = 0xE7
PM_REMOVE = 1

_SUBCLASS = ct.WINFUNCTYPE(ct.c_ssize_t, win.HWND, win.UINT, win.WPARAM, win.LPARAM,
                          ct.c_size_t, ct.c_size_t)
_comctl = ct.WinDLL('comctl32')
_comctl.SetWindowSubclass.argtypes = (win.HWND, _SUBCLASS, ct.c_size_t, ct.c_size_t)
_comctl.SetWindowSubclass.restype = win.BOOL
_comctl.RemoveWindowSubclass.argtypes = (win.HWND, _SUBCLASS, ct.c_size_t)
_comctl.RemoveWindowSubclass.restype = win.BOOL
_comctl.DefSubclassProc.argtypes = (win.HWND, win.UINT, win.WPARAM, win.LPARAM)
_comctl.DefSubclassProc.restype = ct.c_ssize_t
_user = ct.WinDLL('user32')
_user.PeekMessageW.argtypes = (ct.POINTER(win.MSG), win.HWND, win.UINT, win.UINT, win.UINT)
_user.PeekMessageW.restype = win.BOOL


def attach_unicode_input(root, *editors, scope=lambda: None):
    """Handle synthetic Unicode and direct paste, leaving regular keys and IME to Tk."""
    editor_handles = {editor.winfo_id(): editor for editor in editors}
    high_surrogate = None
    focused = None
    pending = []
    timer = None
    last_target = None

    def set_focus(widget):
        nonlocal focused, high_surrogate
        focused = widget
        high_surrogate = None

    def insert(widget, unit):
        nonlocal high_surrogate
        if 0xD800 <= unit <= 0xDBFF:
            high_surrogate = unit
            return
        if 0xDC00 <= unit <= 0xDFFF:
            if high_surrogate is None:
                return
            unit = 0x10000 + ((high_surrogate - 0xD800) << 10) + unit - 0xDC00
        high_surrogate = None
        if 32 <= unit <= 0x10FFFF or unit in (9, 10, 13):
            # The Tk editing command replaces a selection and participates in undo.
            text = '\n' if unit == 13 else chr(unit)
            if widget.winfo_class() == 'Text':
                widget.tk.call('tk::TextInsert', str(widget), text)
            elif text not in ('\n', '\t'):
                widget.tk.call('tk::EntryInsert', str(widget), text)

    @_SUBCLASS
    def receive(hwnd, message, wparam, lparam, identifier, _data):
        if message == WM_NCDESTROY:
            _comctl.RemoveWindowSubclass(hwnd, receive, identifier)
            return _comctl.DefSubclassProc(hwnd, message, wparam, lparam)
        packet = message in (WM_KEYDOWN, WM_SYSKEYDOWN) and wparam == VK_PACKET
        empty_character = message == WM_CHAR and not wparam
        if not packet and not empty_character and message not in (WM_UNICHAR, WM_PASTE):
            return _comctl.DefSubclassProc(hwnd, message, wparam, lparam)
        widget = editor_handles.get(hwnd) or focused
        if widget not in editors:
            return _comctl.DefSubclassProc(hwnd, message, wparam, lparam)
        if empty_character:
            return 0
        if packet:
            translated = win.MSG()
            # Tk 8.6.13 pulls this through the ANSI queue, losing Unicode in some layouts.
            if _user.PeekMessageW(ct.byref(translated), hwnd, WM_CHAR, WM_CHAR, PM_REMOVE):
                pending.append((widget, translated.wParam, scope()))
                return 0
        elif message == WM_UNICHAR:
            if wparam == 0xFFFF:
                return 1
            pending.append((widget, wparam, scope()))
            return 0
        elif message == WM_PASTE:
            pending.append((widget, None, scope()))
            return 0
        return _comctl.DefSubclassProc(hwnd, message, wparam, lparam)

    def flush():
        nonlocal pending, timer, high_surrogate, last_target
        events, pending = pending, []
        for widget, unit, target_scope in events:
            if target_scope != scope() or widget.cget('state') != 'normal':
                continue
            target = widget, target_scope
            if last_target != target:
                high_surrogate = None
            if unit is None:
                widget.event_generate('<<Paste>>')
            else:
                insert(widget, unit)
            last_target = target
        timer = root.after(20, flush)

    def stop(event):
        if event.widget is root and timer is not None:
            root.after_cancel(timer)

    # Tk tracks logical focus separately while Windows sends keys to the toplevel's client HWND.
    for handle in (root.winfo_id(), *editor_handles):
        _comctl.SetWindowSubclass(handle, receive, 1, 0)
    for widget in editors:
        widget.bind('<FocusIn>', lambda _, target=widget: set_focus(target), add='+')
        widget.bind('<FocusOut>', lambda _: set_focus(None), add='+')
    root.bind('<Destroy>', stop, add='+')
    root._unicode_input_proc = receive
    timer = root.after(20, flush)
