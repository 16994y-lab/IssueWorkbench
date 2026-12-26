"""Shared colors and widget defaults for Daylight and Dark."""

import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace


GOLD = '#f8b500'
ACCENT_INK = '#242019'

_COLORS = {
    'daylight': dict(
        BG='#f7f7f7', PAPER='#ffffff', INK='#393e46', MUTED='#5c636e',
        BORDER='#d2d6db', SOFT='#e8eaec', HEADER='#e2e5e9', HEADER_INK='#393e46',
        HEADER_MUTED='#5c636e', HEADER_BUTTON='#f7f7f7', HEADER_HOVER='#d4d9e0',
        SELECTED='#fff0bd', SELECTED_HOVER='#ffdf80', DISABLED='#75808c', FOCUS='#805b00',
        GRID='#aeb7c1', ERROR='#962639', SCROLL_THUMB='#c1c7ce', LINK='#485e7c',
        HANDLE='#56677c', NODE_FILL='#e9eef4',
    ),
    'dark': dict(
        BG='#222831', PAPER='#393e46', INK='#eeeeee', MUTED='#c5ccd5',
        BORDER='#596270', SOFT='#2c333d', HEADER='#20262f', HEADER_INK='#eeeeee',
        HEADER_MUTED='#c5ccd5', HEADER_BUTTON='#343b46', HEADER_HOVER='#475161',
        SELECTED='#584723', SELECTED_HOVER='#6b5525', DISABLED='#a2aab6', FOCUS=GOLD,
        GRID='#657286', ERROR='#ffacb7', SCROLL_THUMB='#626d7d', LINK='#b1c9eb',
        HANDLE='#ffd56a', NODE_FILL='#465163',
    ),
}

palette = SimpleNamespace(ACCENT=GOLD, ACCENT_INK=ACCENT_INK, ACCENT_HOVER='#ffc73b')
_theme = 'daylight'


def set_theme(name):
    global _theme
    _theme = name if name == 'dark' else 'daylight'
    vars(palette).update(_COLORS[_theme])


def get_theme():
    return _theme


def action_button(parent, *, text, command, foreground=None, **options):
    surface = parent.cget('bg')
    ink = foreground or palette.INK
    defaults = dict(bg=surface, activebackground=surface, fg=ink, activeforeground=palette.FOCUS,
                    disabledforeground=palette.DISABLED, relief='flat', bd=0, highlightthickness=0,
                    cursor='hand2', takefocus=True)
    defaults.update(options)
    control = tk.Button(parent, text=text, command=command, **defaults)
    control.action_ink = ink
    control.action_hovered = False
    control.bind('<Enter>', lambda _event: _hover_action(control, True), add='+')
    control.bind('<Leave>', lambda _event: _hover_action(control, False), add='+')
    control.bind('<Unmap>', lambda _event: _hover_action(control, False), add='+')
    return control


def _hover_action(control, hovered):
    control.action_hovered = hovered
    _paint_action(control)


def _paint_action(control):
    hovered = control.action_hovered and control.cget('state') != 'disabled'
    control.configure(fg=control.cget('activeforeground') if hovered else control.action_ink)
    if images := getattr(control, 'action_images', None):
        control.configure(image=images[hovered])


def set_action_ink(control, foreground, *, hover=None):
    control.action_ink = foreground
    if hover is not None:
        control.configure(activeforeground=hover)
    _paint_action(control)


def set_action_images(control, normal, highlighted):
    control.action_images = (normal, highlighted)
    _paint_action(control)


def configure_widgets(root):
    p = palette
    for pattern, color in (
        ('*Menu.background', p.PAPER), ('*Menu.foreground', p.INK),
        ('*Menu.activeBackground', p.SELECTED), ('*Menu.activeForeground', p.INK),
        ('*Menu.disabledForeground', p.DISABLED), ('*Entry.background', p.SOFT),
        ('*Entry.foreground', p.INK), ('*Entry.insertBackground', p.INK),
        ('*Entry.selectBackground', p.SELECTED), ('*Entry.selectForeground', p.INK),
        ('*Label.background', p.PAPER), ('*Label.foreground', p.INK),
        ('*Listbox.background', p.SOFT), ('*Listbox.foreground', p.INK),
        ('*Listbox.selectBackground', p.SELECTED), ('*Listbox.selectForeground', p.INK),
        ('*Dialog.msg.background', p.PAPER), ('*Dialog.msg.foreground', p.INK),
    ):
        root.option_add(pattern, color, 'widgetDefault')
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('.', background=p.PAPER, foreground=p.INK, bordercolor=p.BORDER,
                    lightcolor=p.BORDER, darkcolor=p.BORDER, selectbackground=p.SELECTED,
                    selectforeground=p.INK, focuscolor=p.FOCUS)
    style.configure('TScrollbar', background=p.SCROLL_THUMB, troughcolor=p.SOFT,
                    bordercolor=p.SOFT, lightcolor=p.SCROLL_THUMB, darkcolor=p.SCROLL_THUMB,
                    arrowcolor=p.INK, relief='flat', arrowsize=11)
    style.map('TScrollbar', background=[('active', p.HEADER_HOVER)])
    style.configure('TCombobox', background=p.HEADER_BUTTON, fieldbackground=p.SOFT,
                    foreground=p.INK, arrowcolor=p.INK, insertcolor=p.INK)
    style.map('TCombobox', fieldbackground=[('readonly', p.SOFT)],
              foreground=[('disabled', p.DISABLED), ('readonly', p.INK)])
    style.configure('Treeview', background=p.SOFT, fieldbackground=p.SOFT, foreground=p.INK)
    style.map('Treeview', background=[('selected', p.SELECTED)], foreground=[('selected', p.INK)])
    style.configure('Treeview.Heading', background=p.HEADER, foreground=p.HEADER_INK)
    style.map('Treeview.Heading', background=[('active', p.HEADER_HOVER)])


set_theme('daylight')
