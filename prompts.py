"""Local prompt library and Tkinter controls for the feedback workbench."""

import json
import os
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from caption_pin import apply_window_chrome
from i18n import tr
from theme import action_button, palette as T


FONT = ('Microsoft YaHei UI', 10)
SCOPE_LABELS = {'issue': '单条问题', 'batch': '整批提交'}
DEFAULTS = (
    ('按编号逐条处理', '请按下面的编号逐条处理。完成后按相同的编号说明每处改动。', 'batch'),
    ('按截图标注定位', '请先根据截图上的标注定位，再结合文字说明修改。', 'issue'),
    ('以附件定稿为准', '请以对应附件中的定稿为准，按说明指明的位置修改。', 'issue'),
)


def _record(title, body, scope, identifier=None):
    return {'id': identifier or uuid4().hex, 'title': title.strip(), 'body': body, 'scope': scope}


def _read_records(path):
    payload = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if isinstance(payload, dict) and payload.get('version') == 1:
        payload = payload.get('prompts')
    if not isinstance(payload, list):
        raise ValueError(tr('请选择本软件导出的提示词 JSON 文件。'))

    records = []
    seen_ids = set()
    for index, entry in enumerate(payload, 1):
        if not isinstance(entry, dict):
            raise ValueError(tr(f'第 {index} 条提示词的格式有误。'))
        title, body, scope = (entry.get(field) for field in ('title', 'body', 'scope'))
        if not isinstance(title, str) or not isinstance(body, str) or not title.strip() or not body.strip():
            raise ValueError(tr(f'第 {index} 条提示词缺少名称或正文。'))
        if not isinstance(scope, str) or scope not in SCOPE_LABELS:
            raise ValueError(tr(f'第 {index} 条提示词的用途有误。'))
        identifier = entry.get('id')
        if not isinstance(identifier, str) or not identifier or identifier in seen_ids:
            identifier = None
        record = _record(title, body, scope, identifier)
        seen_ids.add(record['id'])
        records.append(record)
    return records


def _write_records(path, records):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = {'version': 1, 'prompts': records}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=path.parent, prefix='.prompt-', encoding='utf-8', delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(saved, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _button(parent, label, command, *, primary=False, compact=False):
    return action_button(parent, text=tr(label), command=command, foreground=T.FOCUS if primary else T.INK,
                         font=FONT, padx=8 if compact else 12, pady=3 if compact else 5)


class PromptPanel(tk.Frame):
    """Create with a JSON path and an on_apply(body, scope) callback."""

    def __init__(self, parent, record_path, on_apply):
        super().__init__(parent, bg=T.PAPER, highlightbackground=T.BORDER, highlightthickness=1)
        self.record_path = Path(record_path)
        self.on_apply = on_apply
        self.manager = None
        self.load_error = None
        try:
            self.records = _read_records(self.record_path)
        except FileNotFoundError:
            self.records = [_record(tr(title), tr(body), scope) for title, body, scope in DEFAULTS]
        except (OSError, ValueError) as error:
            self.records = []
            self.load_error = str(error)

        header = tk.Frame(self, bg=T.PAPER)
        header.pack(fill='x', padx=12, pady=(8, 5))
        tk.Label(header, text=tr('常用提示词'), bg=T.PAPER, fg=T.INK,
                 font=('Microsoft YaHei UI', 11, 'bold')).pack(side='left')
        _button(header, '管理', self.open_manager, compact=True).pack(side='right')
        tk.Frame(self, height=1, bg=T.BORDER).pack(fill='x')

        scroll_area = tk.Frame(self, bg=T.PAPER)
        scroll_area.pack(fill='both', expand=True, padx=(10, 5), pady=6)
        self.canvas = tk.Canvas(scroll_area, bg=T.PAPER, bd=0, highlightthickness=0, height=110)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.scrollbar = ttk.Scrollbar(scroll_area, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar.pack(side='right', fill='y')
        self.rows = tk.Frame(self.canvas, bg=T.PAPER)
        self.window_id = self.canvas.create_window((0, 0), anchor='nw', window=self.rows)
        self.canvas.bind('<Configure>', self._resize_rows)
        self.rows.bind('<Configure>', self._update_scroll)
        self.canvas.bind('<MouseWheel>', self._scroll)
        self.rows.bind('<MouseWheel>', self._scroll)
        self.refresh()

    def _resize_rows(self, event):
        self.canvas.itemconfigure(self.window_id, width=max(1, event.width - 2))

    def _update_scroll(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox('all'))

    def _scroll(self, event):
        if event.delta:
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
        return 'break'

    def refresh(self):
        for child in self.rows.winfo_children():
            child.destroy()
        if not self.records:
            hint = '提示词库读取失败，点「管理」查看。' if self.load_error else '点「管理」添加第一条提示词。'
            tk.Label(self.rows, text=tr(hint), bg=T.PAPER, fg=T.MUTED, font=FONT, anchor='w').pack(fill='x', pady=8)
        for record in self.records:
            scope = tr('整批' if record['scope'] == 'batch' else '单条')
            title = record['title'].replace('\n', ' ')
            button = _button(self.rows, f'{scope}  ·  {title}',
                             lambda item=record: self.on_apply(item['body'], item['scope']))
            button.configure(anchor='w')
            button.pack(fill='x', pady=(0, 4))
            button.bind('<MouseWheel>', self._scroll)
        self.canvas.yview_moveto(0)

    def open_manager(self):
        if self.manager is not None and self.manager.winfo_exists():
            self.manager.lift()
            return
        self.manager = _PromptManager(self)

    def update_records(self, records):
        # Preserve an unreadable library before writing a replacement.
        if self.load_error and self.record_path.exists():
            recovery = self.record_path.with_name(f'{self.record_path.stem}-原记录-{uuid4().hex[:8]}.bak')
            recovery.write_bytes(self.record_path.read_bytes())
        _write_records(self.record_path, records)
        self.load_error = None
        self.records = records
        self.refresh()


class _PromptManager(tk.Toplevel):
    def __init__(self, panel):
        owner = panel.winfo_toplevel()
        super().__init__(owner, bg=T.PAPER)
        self.panel = panel
        self.current = None
        self.loaded = ('', '', 'issue')
        self.drag_origin = None
        self.drag_target = None
        self.title(tr('管理常用提示词'))
        self.transient(owner)
        scale = self.winfo_fpixels('1i') / 96
        width = min(round(700 * scale), round(self.winfo_screenwidth() * .88))
        height = min(round(440 * scale), round(self.winfo_screenheight() * .85))
        minimum_width, minimum_height = min(width, round(600 * scale)), min(height, round(360 * scale))
        self.geometry(f'{width}x{height}')
        self.minsize(minimum_width, minimum_height)
        self.protocol('WM_DELETE_WINDOW', self._close)
        self.bind('<Escape>', lambda _event: self._close())

        heading = tk.Frame(self, bg=T.PAPER)
        heading.pack(fill='x', padx=17, pady=(13, 9))
        tk.Label(heading, text=tr('管理常用提示词'), bg=T.PAPER, fg=T.INK,
                 font=('Microsoft YaHei UI', 14, 'bold')).pack(side='left')
        record_tools = tk.Frame(heading, bg=T.PAPER)
        record_tools.pack(side='right')
        _button(record_tools, '导入', self._import, compact=True).pack(side='left', padx=(0, 6))
        _button(record_tools, '导出 ▾', self._export_menu, compact=True).pack(side='left')

        content = tk.Frame(self, bg=T.PAPER)
        content.pack(fill='both', expand=True, padx=17)
        content.columnconfigure(0, weight=2, uniform='panes')
        content.columnconfigure(1, weight=3, uniform='panes')
        content.rowconfigure(0, weight=1)
        left = tk.Frame(content, bg=T.PAPER)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 12))
        right = tk.Frame(content, bg=T.PAPER)
        right.grid(row=0, column=1, sticky='nsew')

        list_tools = tk.Frame(left, bg=T.PAPER)
        list_tools.pack(fill='x', pady=(0, 6))
        _button(list_tools, '新增', self._new, compact=True).pack(side='left', padx=(0, 4))
        _button(list_tools, '上移', lambda: self._move(-1), compact=True).pack(side='left', padx=(0, 4))
        _button(list_tools, '下移', lambda: self._move(1), compact=True).pack(side='left')

        list_box = tk.Frame(left, bg=T.PAPER, highlightbackground=T.BORDER, highlightthickness=1)
        list_box.pack(fill='both', expand=True)
        tree_style = ttk.Style(list_box)
        tree_style.configure('DeskPrompts.Treeview', background=T.PAPER, foreground=T.INK, fieldbackground=T.PAPER)
        tree_style.map('DeskPrompts.Treeview', background=[('selected', T.SELECTED)], foreground=[('selected', T.INK)])
        self.tree = ttk.Treeview(list_box, columns=('title', 'scope'), show='headings', selectmode='browse',
                                 style='DeskPrompts.Treeview')
        scrollbar = ttk.Scrollbar(list_box, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.heading('title', text=tr('名称'), anchor='w')
        self.tree.heading('scope', text=tr('用途'), anchor='w')
        self.tree.column('title', width=round(122 * scale), minwidth=round(70 * scale), stretch=True)
        self.tree.column('scope', width=round(70 * scale), minwidth=round(64 * scale), stretch=False)
        scrollbar.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self._select)
        self.tree.bind('<ButtonPress-1>', self._drag_start)
        self.tree.bind('<B1-Motion>', self._drag_move)
        self.tree.bind('<ButtonRelease-1>', self._drag_end)

        tk.Label(right, text=tr('名称'), bg=T.PAPER, fg=T.INK, font=FONT).pack(anchor='w')
        self.name = tk.Entry(right, bg=T.SOFT, fg=T.INK, font=FONT, relief='flat',
                             highlightthickness=1, highlightbackground=T.BORDER, highlightcolor=T.FOCUS,
                             selectbackground=T.SELECTED, selectforeground=T.INK, insertbackground=T.INK)
        self.name.pack(fill='x', ipady=5, pady=(3, 7))
        scope_row = tk.Frame(right, bg=T.PAPER)
        scope_row.pack(fill='x', pady=(0, 7))
        tk.Label(scope_row, text=tr('用途'), bg=T.PAPER, fg=T.INK, font=FONT).pack(side='left', padx=(0, 8))
        self.scope = tk.StringVar(value='issue')
        for value, label in SCOPE_LABELS.items():
            tk.Radiobutton(scope_row, text=tr(label), variable=self.scope, value=value, bg=T.PAPER, fg=T.INK,
                           activebackground=T.PAPER, activeforeground=T.INK, selectcolor=T.SELECTED,
                           highlightbackground=T.PAPER, highlightcolor=T.FOCUS, font=FONT).pack(side='left', padx=(0, 5))
        tk.Label(right, text=tr('正文'), bg=T.PAPER, fg=T.INK, font=FONT).pack(anchor='w')
        text_box = tk.Frame(right, bg=T.BORDER, padx=1, pady=1)
        text_box.pack(fill='both', expand=True, pady=(3, 8))
        self.body = tk.Text(text_box, bg=T.SOFT, fg=T.INK, font=FONT, relief='flat', padx=8, pady=7,
                            selectbackground=T.SELECTED, selectforeground=T.INK, insertbackground=T.INK,
                            height=6, width=20, wrap='word', undo=True)
        text_scroll = ttk.Scrollbar(text_box, orient='vertical', command=self.body.yview)
        self.body.configure(yscrollcommand=text_scroll.set)
        text_scroll.pack(side='right', fill='y')
        self.body.pack(fill='both', expand=True)

        controls = tk.Frame(right, bg=T.PAPER)
        controls.pack(side='bottom', before=text_box, fill='x')
        _button(controls, '删除', self._delete, compact=True).pack(side='left', padx=(0, 5))
        _button(controls, '复制正文', self._copy, compact=True).pack(side='left')
        _button(controls, '保存提示词', self._save, primary=True).pack(side='right')
        self.status = tk.StringVar()
        tk.Label(self, textvariable=self.status, bg=T.PAPER, fg=T.MUTED, font=FONT,
                 anchor='w', justify='left', wraplength=minimum_width - 34).pack(
                     side='bottom', before=content, fill='x', padx=17, pady=(7, 10))
        initial = self.panel.records[0]['id'] if self.panel.records else None
        self._load_editor(initial)
        self._refresh_rows()
        if self.panel.load_error:
            self.status.set(tr('现有提示词库读取失败。保存新内容时会在同一目录保留原记录备份。'))
        else:
            self.status.set(tr('可拖动列表排序，也可用上移、下移调整。'))
        self.wait_visibility()
        apply_window_chrome(self)
        self.grab_set()
        self.tree.focus_set()

    def _values(self):
        return self.name.get(), self.body.get('1.0', 'end-1c'), self.scope.get()

    def _load_editor(self, identifier):
        record = next((item for item in self.panel.records if item['id'] == identifier), None)
        self.current = record['id'] if record else None
        self.loaded = (record['title'], record['body'], record['scope']) if record else ('', '', 'issue')
        title, body, scope = self.loaded
        self.name.delete(0, 'end')
        self.name.insert(0, title)
        self.body.delete('1.0', 'end')
        self.body.insert('1.0', body)
        self.body.edit_reset()
        self.scope.set(scope)

    def _refresh_rows(self):
        self.tree.delete(*self.tree.get_children())
        for item in self.panel.records:
            scope = tr(SCOPE_LABELS[item['scope']])
            self.tree.insert('', 'end', iid=item['id'], values=(item['title'], scope))
        if self.current is not None:
            self.tree.selection_set(self.current)
            self.tree.see(self.current)

    def _persist(self, records, success):
        try:
            self.panel.update_records(records)
        except OSError as error:
            messagebox.showerror(tr('提示词未保存'), tr(f'保存失败。\n{error}'), parent=self)
            return False
        self.status.set(tr(success))
        return True

    def _leave_editor(self):
        if self._values() == self.loaded:
            return True
        choice = messagebox.askyesnocancel(tr('提示词有修改'), tr('离开前保存当前提示词吗？'), parent=self)
        return self._save() if choice is True else choice is False

    def _select(self, _event):
        selection = self.tree.selection()
        if not selection or selection[0] == self.current:
            return
        identifier = selection[0]
        if self._leave_editor():
            self._load_editor(identifier)
            self.tree.selection_set(identifier)
        elif self.current is not None:
            self.tree.selection_set(self.current)
        else:
            self.tree.selection_remove(identifier)

    def _new(self):
        if not self._leave_editor():
            return
        self._load_editor(None)
        self.tree.selection_remove(*self.tree.selection())
        self.status.set(tr('填写名称、用途和正文，再保存提示词。'))
        self.name.focus_set()

    def _save(self):
        title, body, scope = self._values()
        if not title.strip() or not body.strip():
            self.status.set(tr('请填写提示词的名称和正文。'))
            (self.name if not title.strip() else self.body).focus_set()
            return False
        updated = _record(title, body, scope, self.current)
        records = [updated if item['id'] == self.current else item for item in self.panel.records]
        if self.current is None:
            records.append(updated)
        if not self._persist(records, '已保存提示词。'):
            return False
        self._load_editor(updated['id'])
        self._refresh_rows()
        return True

    def _delete(self):
        if self.current is None:
            self.status.set(tr('请先选中一条已保存的提示词。'))
            return
        record = next(item for item in self.panel.records if item['id'] == self.current)
        confirm = tr('删除「{name}」吗？').format(name=record['title'])
        if not messagebox.askyesno(tr('删除提示词'), confirm, parent=self):
            return
        records = [item for item in self.panel.records if item['id'] != self.current]
        if self._persist(records, '已删除提示词。'):
            self._load_editor(records[0]['id'] if records else None)
            self._refresh_rows()

    def _copy(self):
        body = self.body.get('1.0', 'end-1c')
        if not body.strip():
            self.status.set(tr('当前提示词还没有正文。'))
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(body)
            self.update_idletasks()
        except tk.TclError:
            self.status.set(tr('剪贴板暂时不可用，请稍后再试。'))
        else:
            self.status.set(tr('已复制提示词正文。'))

    def _reorder(self, identifier, offset):
        records = self.panel.records.copy()
        index = next((position for position, item in enumerate(records) if item['id'] == identifier), None)
        if index is None or not 0 <= index + offset < len(records) or not offset:
            return
        records.insert(index + offset, records.pop(index))
        if self._persist(records, '已更新提示词顺序。'):
            self._refresh_rows()

    def _move(self, direction):
        if self.current is not None:
            self._reorder(self.current, direction)

    def _drag_start(self, event):
        row = self.tree.identify_row(event.y)
        self.drag_origin = (row, event.y) if row and self._values() == self.loaded else None
        self.drag_target = None

    def _drag_move(self, event):
        if self.drag_origin and abs(event.y - self.drag_origin[1]) >= 6:
            target = self.tree.identify_row(event.y)
            if target:
                self.drag_target = target
                self.tree.focus(target)
            return 'break'
        return None

    def _drag_end(self, _event):
        origin, target = self.drag_origin, self.drag_target
        self.drag_origin = self.drag_target = None
        if origin and target and origin[0] != target:
            children = self.tree.get_children()
            self._reorder(origin[0], children.index(target) - children.index(origin[0]))
            return 'break'
        return None

    def _export_menu(self):
        menu = tk.Menu(self, tearoff=False)
        menu.add_command(label=tr('导出选中'), command=lambda: self._export(one=True),
                         state='normal' if self.current is not None else 'disabled')
        menu.add_command(label=tr('导出全部'), command=lambda: self._export(one=False),
                         state='normal' if self.panel.records else 'disabled')
        try:
            menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())
        finally:
            menu.grab_release()

    def _export(self, *, one):
        records = [item for item in self.panel.records if not one or item['id'] == self.current]
        path = filedialog.asksaveasfilename(parent=self, title=tr('导出提示词'),
                                            defaultextension='.json', initialfile='常用提示词.json',
                                            filetypes=[(tr('提示词 JSON'), '*.json')])
        if not path:
            return
        if Path(path).resolve() == self.panel.record_path.resolve():
            self.status.set(tr('请选择一个导出位置，原提示词库已保留。'))
            return
        try:
            _write_records(path, records)
        except OSError as error:
            messagebox.showerror(tr('导出失败'), str(error), parent=self)
        else:
            self.status.set(tr(f'已导出 {len(records)} 条提示词。'))

    def _import(self):
        path = filedialog.askopenfilename(parent=self, title=tr('导入提示词'),
                                         filetypes=[(tr('提示词 JSON'), '*.json')])
        if not path:
            return
        try:
            incoming = _read_records(path)
        except (OSError, ValueError) as error:
            messagebox.showerror(tr('导入失败'), str(error), parent=self)
            return
        records = self.panel.records.copy()
        known = {(item['title'], item['body'], item['scope']) for item in records}
        for item in incoming:
            key = item['title'], item['body'], item['scope']
            if key not in known:
                records.append(_record(*key))
                known.add(key)
        added = len(records) - len(self.panel.records)
        if not added:
            self.status.set(tr('没有新的提示词可导入。'))
        elif self._persist(records, f'已导入 {added} 条新提示词。'):
            self._refresh_rows()

    def _close(self):
        if self._leave_editor():
            self.destroy()
