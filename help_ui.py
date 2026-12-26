"""Local About dialog and guided walkthrough for the Capture Desk workspace."""

import tkinter as tk

from caption_pin import apply_window_chrome
from i18n import get_language, tr
from native import monitor_area, move_window
from theme import action_button, palette as T


FONT = ('Microsoft YaHei UI', 10)


def _button(parent, title, command, *, primary=False):
    return action_button(parent, text=tr(title), command=command, foreground=T.FOCUS if primary else T.INK,
                         font=FONT, padx=11, pady=5)


def show_about(root, version):
    current = getattr(root, '_desk_about', None)
    if current is not None and current.winfo_exists():
        current.lift()
        return current
    window = tk.Toplevel(root)
    root._desk_about = window
    window.withdraw()
    window.title(tr('关于问题收集台'))
    window.transient(root)
    window.configure(bg=T.PAPER)
    window.resizable(False, False)
    window.bind('<Escape>', lambda _event: window.destroy())

    header = tk.Frame(window, bg=T.HEADER, padx=19, pady=13)
    header.pack(fill='x')
    tk.Label(header, text=tr('问题收集台'), bg=T.HEADER, fg=T.HEADER_INK,
             font=('Microsoft YaHei UI', 15, 'bold')).pack(anchor='w')
    tk.Label(header, text=f'Windows  ·  {version}', bg=T.HEADER, fg=T.HEADER_MUTED, font=FONT).pack(anchor='w')
    body = tk.Frame(window, bg=T.PAPER, padx=19, pady=14)
    body.pack(fill='both', expand=True)
    width = round(root.winfo_fpixels('1i') * 3.2)
    tk.Label(body, text=tr('把截图、文件和文字说明收在同一个本地工作台。'), bg=T.PAPER, fg=T.INK,
             font=FONT, wraplength=width, justify='left').pack(anchor='w', fill='x')
    tk.Label(body, text=tr('截图、草稿与附件保存在当前设备。'), bg=T.PAPER, fg=T.MUTED,
             font=FONT, wraplength=width, justify='left').pack(anchor='w', fill='x', pady=(4, 11))
    tk.Frame(body, height=1, bg=T.BORDER).pack(fill='x', pady=(1, 10))
    tk.Label(body, text=tr('常用快捷键'), bg=T.PAPER, fg=T.INK,
             font=('Microsoft YaHei UI', 10, 'bold')).pack(anchor='w', pady=(0, 4))
    for key, action in (('F1', '截图选区'), ('Ctrl+C', '截图后复制'), ('A', '截图后快速标注'),
                        ('Ctrl+S', '保存当前问题'), ('F8', '切换紧凑窗口')):
        row = tk.Frame(body, bg=T.PAPER)
        row.pack(fill='x')
        tk.Label(row, text=key, width=8, anchor='w', bg=T.PAPER,
                 fg=T.INK, font=('Consolas', 10)).pack(side='left')
        tk.Label(row, text=tr(action), anchor='w', bg=T.PAPER, fg=T.MUTED, font=FONT).pack(side='left')
    _button(body, '关闭', window.destroy, primary=True).pack(anchor='e', pady=(12, 0))
    window.update_idletasks()
    w, h = window.winfo_reqwidth(), window.winfo_reqheight()
    x = root.winfo_rootx() + max(0, (root.winfo_width() - w) // 2)
    y = root.winfo_rooty() + max(0, (root.winfo_height() - h) // 2)
    left, top, right, bottom = monitor_area(root.winfo_rootx(), root.winfo_rooty())
    x = max(left, min(x, right - w))
    y = max(top, min(y, bottom - h))
    window.geometry(f'{w}x{h}+{max(0, x)}+{max(0, y)}')
    window.deiconify()
    if x < 0 or y < 0:
        move_window(window, x, y)
    window.lift()
    apply_window_chrome(window)
    return window


def show_walkthrough(root, steps, on_close=None, *, is_available=None, on_step=None):
    active = getattr(root, '_desk_walkthrough', None)
    if active is not None and not active.closed:
        active.reposition()
        return active
    steps = tuple(steps)
    if not steps:
        if on_close is not None:
            on_close()
        return None
    active = _Walkthrough(root, steps, on_close, is_available, on_step)
    root._desk_walkthrough = active
    return active


class _Walkthrough:
    BORDER_OPTIONS = ('highlightthickness', 'highlightbackground', 'highlightcolor')

    def __init__(self, root, steps, on_close, is_available, on_step):
        self.root = root
        self.steps = steps
        self.on_close = on_close
        self.is_available = is_available
        self.on_step = on_step
        self.reported_step = None
        self.index = 0
        self.closed = False
        self.position_job = None
        self.scale = max(1.0, root.winfo_fpixels('1i') / 96)
        self.highlighted = None
        self.prior_border = None

        # The guide takes a small slot in the workbench, leaving all the canvas and editor input live.
        self.card = tk.Frame(root, bg=T.PAPER, highlightbackground=T.BORDER, highlightthickness=1,
                             padx=self.px(10), pady=self.px(6))
        stripe = tk.Frame(self.card, bg=T.ACCENT, width=self.px(4))
        stripe.pack(side='left', fill='y', padx=(0, self.px(9)))
        self.actions = tk.Frame(self.card, bg=T.PAPER)
        self.actions.pack(side='right', padx=(self.px(10), 0))
        self.forward = _button(self.actions, '下一步', self.next, primary=True)
        self.forward.pack(side='right')
        self.previous = _button(self.actions, '上一步', self.back)
        self.previous.pack(side='right', padx=self.px(4))
        self.skip = _button(self.actions, '跳过', self.close)
        self.skip.pack(side='right')
        detail = tk.Frame(self.card, bg=T.PAPER)
        detail.pack(side='left', fill='both', expand=True)
        heading = tk.Frame(detail, bg=T.PAPER)
        heading.pack(fill='x')
        self.progress = tk.Label(heading, bg=T.PAPER, fg=T.MUTED, font=FONT, anchor='w')
        self.progress.pack(side='left', padx=(0, self.px(7)))
        self.title = tk.Label(heading, bg=T.PAPER, fg=T.INK, font=('Microsoft YaHei UI', 10, 'bold'), anchor='w')
        self.title.pack(side='left', fill='x', expand=True)
        self.body = tk.Label(detail, bg=T.PAPER, fg=T.INK, font=FONT, anchor='w', justify='left')
        self.body.pack(fill='x')
        self.bindings = [(event, root.bind(event, self.reposition, add='+')) for event in ('<Configure>', '<Map>', '<Unmap>')]
        self.bindings.append(('<Destroy>', root.bind('<Destroy>', self.parent_destroyed, add='+')))
        self.update_step()

    def px(self, count):
        return round(count * self.scale)

    def update_step(self):
        _, title, body = self.steps[self.index]
        progress = f'{self.index + 1} / {len(self.steps)}'
        if get_language() == 'en':
            progress = f'Step {progress}'
        self.progress.configure(text=progress)
        self.title.configure(text=tr(title))
        self.body.configure(text=tr(body))
        self.previous.configure(state='normal' if self.index else 'disabled')
        self.forward.configure(text=tr('完成' if self.index == len(self.steps) - 1 else '下一步'))
        self.reposition()

    def reposition(self, event=None):
        if self.closed:
            return
        if event is not None and event.widget is not self.root:
            target = self.steps[self.index][0]
            if target is None or (event.widget is not target and not str(target).startswith(f'{event.widget}.')):
                return
        if self.position_job is None:
            self.position_job = self.root.after_idle(self.place)

    def highlight(self, target=None):
        if self.highlighted is target:
            return
        if self.highlighted is not None and self.highlighted.winfo_exists():
            self.highlighted.configure(**self.prior_border)
        self.highlighted = None
        self.prior_border = None
        if target is None:
            return
        options = target.keys()
        if all(name in options for name in self.BORDER_OPTIONS):
            self.prior_border = {name: target.cget(name) for name in self.BORDER_OPTIONS}
            self.highlighted = target
            target.configure(highlightthickness=self.px(2), highlightbackground=T.FOCUS, highlightcolor=T.FOCUS)

    def place(self):
        self.position_job = None
        if self.closed:
            return
        target = self.steps[self.index][0]
        visible = (self.root.winfo_viewable() and (self.is_available is None or self.is_available())
                   and target is not None and target.winfo_exists() and target.winfo_viewable())
        self.report_step(self.index if visible else None)
        if not visible:
            self.highlight()
            self.card.pack_forget()
            return
        self.highlight(target)
        available = self.root.winfo_width() - self.actions.winfo_reqwidth() - self.px(70)
        wraplength = max(self.px(160), available)
        if self.body.winfo_pixels(self.body.cget('wraplength')) != wraplength:
            self.body.configure(wraplength=wraplength)
        if not self.card.winfo_manager():
            packed = self.root.pack_slaves()
            self.card.pack(side='bottom', fill='x', padx=self.px(10), pady=(0, self.px(6)),
                           before=packed[0] if packed else None)

    def next(self):
        if self.index == len(self.steps) - 1:
            self.close()
        else:
            self.index += 1
            self.update_step()
        return 'break'

    def report_step(self, index):
        if self.on_step is not None and index != self.reported_step:
            self.reported_step = index
            self.on_step(index)

    def back(self):
        if self.index:
            self.index -= 1
            self.update_step()
        return 'break'

    def parent_destroyed(self, event):
        if event.widget is self.root:
            self.closed = True
            self.cancel_reposition()

    def cancel_reposition(self):
        if self.position_job is not None:
            self.root.after_cancel(self.position_job)
            self.position_job = None

    def close(self, notify=True):
        if self.closed:
            return 'break'
        self.closed = True
        self.cancel_reposition()
        self.highlight()
        self.report_step(None)
        self.root._desk_walkthrough = None
        if self.root.winfo_exists():
            for event, identifier in self.bindings:
                self.root.unbind(event, identifier)
        if self.card.winfo_exists():
            self.card.destroy()
        if notify and self.on_close is not None:
            self.on_close()
        return 'break'
