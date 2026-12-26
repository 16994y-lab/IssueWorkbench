"""A bounded, scrollable view of the workbench's filtered records."""

import tkinter as tk
from tkinter import font, ttk
from time import perf_counter

from PIL import Image, ImageOps, ImageTk

from batches import batch_title, missing_image_notes, needs_explanation
from i18n import tr
from storage import issue_has_content, issue_title
from submission_guard import Protection, masked_group, has_mosaic
from theme import palette as T, set_action_ink


def searchable_text(issue):
    parts = [issue_title(issue), issue.get('description', '')]
    for item in issue.get('files', ()):
        parts.extend((item.get('name', ''), item.get('description', '')))
    return '\n'.join(parts).casefold()


def filter_records(records, query='', only_missing=False):
    """Match all search terms across the human-readable parts of a record."""
    terms = query.casefold().split()
    if only_missing:
        records = [issue for issue in records if needs_explanation(issue)]
    if not terms:
        return records

    def matches(issue):
        text = searchable_text(issue)
        return all(term in text for term in terms)

    return [issue for issue in records if matches(issue)]


def elide(text, face, budget):
    """Fit a single line of text in a pixel budget, measured with the displayed font."""
    if face.measure(text) <= budget:
        return text
    if face.measure('…') > budget:
        return ''
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if face.measure(text[:mid] + '…') <= budget:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + '…'


class WorkspaceSearch(tk.Toplevel):
    """Resolve the selection by ID again on open, never by a stale row index."""

    def __init__(self, app, label, button):
        super().__init__(app.root, bg=T.PAPER, padx=12, pady=12)
        self.app = app
        self.title(tr('跨批次搜索'))
        self.transient(app.root)
        label(self, '搜索批次、问题、附件名或单图说明').pack(anchor='w')
        self.query = tk.StringVar(self, app.search_query.get())
        entry = ttk.Entry(self, textvariable=self.query)
        entry.pack(fill='x', pady=6)
        results = tk.Frame(self, bg=T.PAPER)
        results.pack(fill='both', expand=True)
        self.rows = ttk.Treeview(results, columns=('batch', 'state'), selectmode='browse', height=10)
        for column, title, size in (('#0', '问题', 275), ('batch', '批次', 135), ('state', '状态', 110)):
            self.rows.heading(column, text=tr(title))
            self.rows.column(column, width=app.px(size), minwidth=60)
        scroll = ttk.Scrollbar(results, orient='vertical', command=self.rows.yview)
        self.rows.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.rows.pack(side='left', fill='both', expand=True)
        actions = tk.Frame(self, bg=T.PAPER)
        actions.pack(fill='x', pady=(8, 0))
        self.total = label(actions, '')
        self.total.pack(side='left')
        button(actions, '打开问题', self.open, variant='primary').pack(side='right')
        button(actions, '取消', self.destroy).pack(side='right', padx=5)
        store = app.store
        records = {item['id']: item for item in store.issues}
        records.update(store.drafts)
        self.index = []
        for row in records.values():
            if not issue_has_content(row):
                continue
            name = batch_title(store.state, row.get('batch_id', 'default'))
            status = '已归档' if row['archived'] else ('未保存' if row['id'] in store.drafts else '待提交')
            self.index.append((row['id'], issue_title(row), name, tr(status),
                               name.casefold() + '\n' + searchable_text(row)))
        self.query.trace_add('write', self.refresh)
        self.rows.bind('<Double-Button-1>', self.open)
        self.bind('<Return>', self.open)
        self.bind('<Escape>', lambda _: self.destroy())
        self.refresh()
        self.grab_set()
        entry.selection_range(0, 'end')
        entry.focus_set()

    def refresh(self, *_):
        self.rows.delete(*self.rows.get_children())
        terms = self.query.get().casefold().split()
        matches = 0
        for identifier, title, batch, state, text in self.index:
            if all(term in text for term in terms):
                matches += 1
                self.rows.insert('', 'end', iid=identifier, text=' '.join(title.split())[:120],
                                 values=(batch, state))
                if matches == 1:
                    self.rows.selection_set(identifier)
                    self.rows.focus(identifier)
        self.total.configure(text=tr('匹配 {count} 条').format(count=matches))

    def open(self, _event=None):
        selection = self.rows.selection()
        if selection:
            self.destroy()
            self.app.open_found_issue(selection[0])
        return 'break'


class QueueView:
    """Only the canvas scroll region spans the entire list, never a native child window."""

    def __init__(self, app, scrollbar, label, text_action, search):
        self.app = app
        self.canvas = app.queue_canvas
        self.frame = app.queue_rows
        self.window = app.queue_frame
        self.scrollbar = scrollbar
        self.search = search
        self.picker_font = font.Font(root=self.canvas, font=app.batch_picker['font'])
        self.header = None
        self.status_font = None
        self.status = ''
        self.label = label
        self.text_action = text_action
        self.records = []
        self.draft_count = 0
        self.rows = {}
        self.protection = Protection(())
        self.empty = None
        self.scope = self.region = self.viewport = None
        self.repaint = self.decode = None
        line_heights = sum(font.Font(root=self.canvas, family='Microsoft YaHei UI', size=pt).metrics('linespace')
                           for pt in (10, 8))
        self.height = max(app.px(48), line_heights + app.px(10)) + 1
        self.canvas.configure(yscrollcommand=self._scrolled)
        self.canvas.bind('<MouseWheel>', app.queue_scroll)
        self.canvas.bind('<Configure>', self._schedule)
        self.canvas.bind('<Map>', self._schedule)
        self.canvas.bind('<Destroy>', self._cancel)
        self.app.batch_picker.master.bind('<Configure>', self._fit_toolbar)

    def _fit_toolbar(self, _event=None):
        """Reserve room for search and actions, even with long Chinese and English batch names."""
        picker = self.app.batch_picker
        bar = picker.master
        title = self.app.batch_title
        width = bar.winfo_width()
        if self.header == (title, width):
            return
        self.header = title, width
        self.search.configure(width=8 if width < self.app.px(530) else 14)
        actions = sum(w.winfo_reqwidth() for w in bar.winfo_children() if w is not picker)
        budget = width - actions - self.app.px(32)
        caption = tr('批次：{name} ▾')
        if self.picker_font.measure(caption.format(name='样例…')) > budget:
            caption = '{name} ▾'
        title = elide(title, self.picker_font, budget - self.picker_font.measure(caption.format(name='')))
        picker.configure(text=caption.format(name=title))

    def set_status(self, text):
        label = self.app.queue_info
        if self.status_font is None:
            self.status_font = font.Font(root=self.canvas, font=label['font'])
            label.configure(anchor='w')
            label.pack_configure(fill='x', expand=True)
            label.bind('<Configure>', self._fit_status)
        self.status = text
        self._fit_status()

    def _fit_status(self, _event=None):
        label = self.app.queue_info
        budget = label.winfo_width() - self.app.px(5)
        value = self.status
        if self.status_font.measure(value) > budget:
            value = elide(value.split(' · ', 1)[0], self.status_font, budget)
        if label['text'] != value:
            label.configure(text=value)

    def _cancel(self, _event=None):
        for timer in (self.repaint, self.decode):
            if timer is not None:
                self.canvas.after_cancel(timer)
        self.repaint = self.decode = None

    def _scrolled(self, start, end):
        self.scrollbar.set(start, end)
        self._schedule()

    def _schedule(self, _event=None):
        if self.repaint is None:
            self.repaint = self.canvas.after_idle(self._paint)

    def render(self, drafts, listed, *, query=''):
        self._cancel()
        self._fit_toolbar()
        self.protection = Protection.workspace(self.app.store, self.app.current)
        self.records = [*drafts, *listed]
        self.draft_count = len(drafts)
        scope = (self.app.active_batch_id, self.app.archives, self.app.only_missing_notes.get(), query.strip())
        if scope != self.scope:
            self.canvas.yview_moveto(0)
            self.scope = scope
        if self.records:
            if self.empty is not None:
                self.empty.destroy()
                self.empty = None
        else:
            if query.strip():
                text = '未找到匹配的问题。'
            elif self.app.only_missing_notes.get():
                text = '没有待补说明的记录。'
            elif self.app.archives:
                text = '这里还没有归档的问题。'
            else:
                text = '现在还没有问题。点「截图」，或把图和文件粘贴进来。'
            if self.empty is None:
                self.empty = self.label(self.frame, foreground=T.MUTED, size=9)
                self.empty.place(x=self.app.px(12), y=self.app.px(10))
            self.empty.configure(text=tr(text))
        self._paint()

    def _paint(self):
        self.repaint = None
        canvas = self.canvas
        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())
        total = max(1, len(self.records)) * self.height
        if (width, total) != self.region:
            self.region = (width, total)
            canvas.configure(scrollregion=(0, 0, width, total))
        # Add one guard row on either side, without decoding their images.
        top = max(0, min(int(canvas.canvasy(0)), total - height))
        first = top // self.height
        end = min(len(self.records), (top + height + self.height - 1) // self.height)
        start = max(0, first - 1)
        stop = min(len(self.records), end + 1)
        viewport = (width, start, stop)
        if viewport != self.viewport:
            self.viewport = viewport
            canvas.coords(self.window, 0, start * self.height)
            canvas.itemconfigure(self.window, width=width, height=max(1, stop - start) * self.height)

        window = self.records[start:stop]
        wanted = {issue['id'] for issue in window}
        for key in self.rows.keys() - wanted:
            self.rows.pop(key).destroy()
        for slot, issue in enumerate(window):
            key = issue['id']
            if key not in self.rows:
                self.rows[key] = _QueueRow(self)
            row = self.rows[key]
            row.update(issue, unsaved=start + slot < self.draft_count, narrow=width < self.app.px(540))
            if row.photo is not None and not self._can_show_photo(issue):
                row.set_photo(None)
            row.place(slot)
        if self.decode is not None:
            canvas.after_cancel(self.decode)
            self.decode = None
        if end > first and canvas.winfo_viewable():
            self.decode = canvas.after_idle(self._photos, first, end)

    def _photos(self, index, end):
        self.decode = None
        if not self.canvas.winfo_viewable():
            return
        deadline = perf_counter() + .012
        while index < end:
            issue = self.records[index]
            self.rows[issue['id']].set_photo(self.thumbnail(issue))
            index += 1
            if index < end and perf_counter() >= deadline:
                self.decode = self.canvas.after(4, self._photos, index, end)
                break

    def _can_show_photo(self, issue):
        # A source may be masked in another batch, an edit, or the assembled canvas.
        files = issue['files']
        return (not masked_group(issue) and
                not any(has_mosaic(a.get('marks')) or self.protection.protected(a, files)
                        for a in files if a['kind'] == 'image'))

    def thumbnail(self, issue):
        if not self._can_show_photo(issue):
            return None
        size = self.app.px(52), self.app.px(40)
        cache = self.app.queue_thumbnails
        for attachment in issue['files']:
            if attachment['kind'] != 'image':
                continue
            path = self.app.store.path_for(attachment)
            try:
                stat = path.stat()
                key = path, size, stat.st_mtime_ns, stat.st_size
                if key in cache:
                    cache.move_to_end(key)
                    return cache[key]
                with Image.open(path) as original:
                    original.draft('RGB', size)
                    with ImageOps.exif_transpose(original) as miniature:
                        miniature.thumbnail(size, Image.Resampling.LANCZOS)
                        photo = ImageTk.PhotoImage(miniature.convert('RGBA'), master=self.canvas)
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
            cache[key] = photo
            if len(cache) > 96:
                cache.popitem(last=False)
            return photo
        return None


class _QueueRow:
    """Bind controls to one record ID; update snapshots without retaining old callbacks."""

    def __init__(self, view):
        self.view = view
        self.app = app = view.app
        self.issue = None
        self.slot = self.style = self.content = self.photo = self.discard = None
        self.frame = tk.Frame(view.frame, cursor='hand2')
        self.rule = tk.Frame(view.frame, bg=T.BORDER, height=1)
        self.stripe = tk.Frame(self.frame, width=app.px(3))
        self.stripe.pack(side='left', fill='y')
        self.checked = tk.BooleanVar(master=self.frame)
        self.check = tk.Checkbutton(self.frame, variable=self.checked, command=self._toggle, fg=T.INK,
                                    activeforeground=T.INK, selectcolor=T.SELECTED, disabledforeground=T.DISABLED,
                                    bd=0, width=2)
        self.check.pack(side='left', padx=(app.px(6), app.px(4)))
        self.thumbnail = tk.Label(self.frame, cursor='hand2', bd=0)
        self.count = view.label(self.frame, foreground=T.MUTED, size=9, cursor='hand2')
        self.count.pack(side='right', padx=app.px(9))
        self.meta = tk.Frame(self.frame, cursor='hand2')
        self.meta.pack(side='left', fill='x', expand=True)
        self.name = view.label(self.meta, size=10, bold=True, cursor='hand2', anchor='w')
        self.name.pack(fill='x')
        self.detail = view.label(self.meta, foreground=T.MUTED, size=8, cursor='hand2', anchor='w')
        for control in (self.frame, self.stripe, self.meta, self.name, self.detail, self.thumbnail, self.count):
            control.bind('<Button-1>', self._open)
            control.bind('<MouseWheel>', app.queue_scroll)
        self.check.bind('<MouseWheel>', app.queue_scroll)
        self.check.bind('<Button-1>', self._draft_click)

    def _draft_click(self, event):
        if self.check['state'] == 'disabled':
            return self._open(event)

    def _toggle(self):
        self.app.set_selected(self.issue, self.checked.get())

    def _open(self, _event):
        self.app.select_issue(self.issue)
        return 'break'

    def update(self, issue, *, unsaved, narrow):
        self.issue = issue
        app = self.app
        active = bool(app.current and issue['id'] == app.current['id'])
        checked = issue['id'] in app.archive_selected_ids if issue['archived'] else issue['selected']
        if self.checked.get() != (checked and not unsaved):
            self.checked.set(checked and not unsaved)
        has_edit = not issue['archived'] and issue['id'] in app.store.drafts
        style = active, unsaved, has_edit
        if style != self.style:
            self.style = style
            bg = T.SELECTED if active else T.PAPER
            for control in (self.frame, self.meta, self.name, self.detail, self.count, self.thumbnail):
                control.configure(bg=bg)
            self.stripe.configure(bg=T.ACCENT if active else bg)
            self.check.configure(bg=bg, activebackground=bg, state='disabled' if unsaved else 'normal')
            if self.discard is not None:
                self.discard.destroy()
                self.discard = None
            if unsaved or has_edit:
                self.discard = self.view.text_action(self.frame, '删除草稿' if unsaved else '放弃修改',
                                                     lambda: app.discard_queue_draft(self.issue))
                set_action_ink(self.discard, T.ERROR, hover=T.ERROR)
                self.discard.pack(side='right', fill='y', before=self.count)
                self.discard.bind('<MouseWheel>', app.queue_scroll)

        title = ' '.join(issue_title(issue).split())
        text = ' '.join(issue['description'].split())
        count = tr('未保存') if unsaved else tr('{count} 个附件').format(count=len(issue['files']))
        missing = missing_image_notes(issue)
        if narrow:
            if not unsaved and needs_explanation(issue):
                count = tr('待补说明')
        elif missing:
            count += ' · ' + tr('{count} 张待补说明').format(count=missing)
        elif needs_explanation(issue):
            count += ' · ' + tr('待补说明')
        content = title, text, count
        if content != self.content:
            self.content = content
            self.name.configure(text=title if len(title) <= 47 else title[:46] + '…')
            self.detail.configure(text=text if len(text) <= 49 else text[:49] + '…')
            if text:
                self.detail.pack(fill='x')
            else:
                self.detail.pack_forget()
            self.count.configure(text=count)

    def set_photo(self, photo):
        if self.photo is photo:
            return
        self.photo = photo
        if photo is None:
            self.thumbnail.pack_forget()
            self.thumbnail.configure(image='')
        else:
            self.thumbnail.configure(image=photo)
            self.thumbnail.pack(side='left', before=self.meta, padx=(0, self.app.px(6)))

    def place(self, slot):
        if slot != self.slot:
            self.slot = slot
            height = self.view.height
            self.frame.place(x=0, y=slot * height, relwidth=1, height=height - 1)
            self.rule.place(x=0, y=(slot + 1) * height - 1, relwidth=1)

    def destroy(self):
        self.frame.destroy()
        self.rule.destroy()
