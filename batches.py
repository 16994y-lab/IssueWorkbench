"""Collection batch metadata and editor."""

import re
import tkinter as tk
from tkinter import simpledialog, ttk
from urllib.parse import urlsplit

from i18n import tr
from theme import action_button, palette as T


DEFAULT_BATCH_ID = 'default'
THREAD_PATH = re.compile(r'/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?', re.IGNORECASE)
WEB_AUTHORITY = re.compile(r'(?:[a-z0-9.-]+|\[[a-f0-9:.]+\])(?::[0-9]{1,5})?', re.IGNORECASE)


def batch_metadata(state, batch_id):
    return state.get('collection_batches', {}).get(batch_id, {})


def valid_batch_id(state, batch_id):
    if batch_id == DEFAULT_BATCH_ID or batch_metadata(state, batch_id):
        return batch_id
    return DEFAULT_BATCH_ID


def batch_title(state, batch_id):
    return batch_metadata(state, batch_id).get('name') or tr('默认批次')


def batch_prompts(state, batch_id):
    if valid_batch_id(state, batch_id) == DEFAULT_BATCH_ID:
        return state['batch_prompts']
    return batch_metadata(state, batch_id).setdefault('prompts', [])


def missing_image_notes(issue):
    return sum(attachment.get('kind') == 'image' and not attachment.get('description', '').strip()
               for attachment in issue.get('files', ()))


def needs_explanation(issue):
    return (bool(missing_image_notes(issue)) or
            not (issue.get('description', '').strip() or
                 any(attachment.get('description', '').strip() for attachment in issue.get('files', ()))))


def normalize_target_url(value):
    if not isinstance(value, str):
        return ''
    value = value.strip()
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char in '\\<>"' for char in value):
        return ''
    try:
        parts = urlsplit(value)
        if parts.scheme == 'https' and parts.hostname:
            authority = parts.netloc.encode('idna').decode('ascii')
            if WEB_AUTHORITY.fullmatch(authority) and (parts.port is None or parts.port > 0):
                return parts._replace(netloc=authority).geturl()
        if parts.scheme == 'codex' and parts.netloc.lower() == 'threads' and '?' not in value and '#' not in value:
            match = THREAD_PATH.fullmatch(parts.path)
            if match:
                return 'codex://threads/' + match[1].lower()
    except (UnicodeError, ValueError):
        pass
    return ''


class BatchDetailsDialog(simpledialog.Dialog):
    def __init__(self, parent, initial, *, editing):
        self.initial = initial
        super().__init__(parent, tr('编辑批次' if editing else '新建批次'))

    def body(self, master):
        self.configure(bg=T.PAPER)
        master.configure(bg=T.PAPER)
        ttk.Label(master, text=tr('批次名称')).pack(anchor='w')
        self.name = tk.Entry(master, width=42, font=('Microsoft YaHei UI', 10))
        self.name.insert(0, self.initial[0])
        self.name.pack(fill='x', pady=(3, 10))
        ttk.Label(master, text=tr('目标对话备注（选填）')).pack(anchor='w')
        self.target = tk.Entry(master, width=42, font=('Microsoft YaHei UI', 10))
        self.target.insert(0, self.initial[1])
        self.target.pack(fill='x', pady=(3, 10))
        ttk.Label(master, text=tr('目标对话链接（选填）')).pack(anchor='w')
        self.target_url = tk.Entry(master, width=42, font=('Microsoft YaHei UI', 10))
        self.target_url.insert(0, self.initial[2])
        self.target_url.pack(fill='x', pady=(3, 0))
        self.error = ttk.Label(master, text='', foreground=T.ERROR)
        self.error.pack(anchor='w')
        return self.name

    def buttonbox(self):
        actions = tk.Frame(self, bg=T.PAPER)
        actions.pack(fill='x', padx=8, pady=(0, 10))
        action_button(actions, text=tr('取消'), command=self.cancel, padx=9, pady=4).pack(side='right')
        action_button(actions, text=tr('保存'), command=self.ok, foreground=T.FOCUS, padx=9, pady=4).pack(
            side='right', padx=(0, 6))
        self.bind('<Return>', self.ok)
        self.bind('<Escape>', self.cancel)

    def validate(self):
        name = ' '.join(self.name.get().splitlines()).strip()
        if not name or len(name) > 80:
            self.error.configure(text=tr('批次名称最多 80 个字符。' if name else '批次名称不能为空。'))
            self.name.focus_set()
            return False
        url = self.target_url.get().strip()
        if url and not normalize_target_url(url):
            self.error.configure(text=tr('请输入 HTTPS 链接或 Codex 对话链接。'))
            self.target_url.focus_set()
            return False
        return True

    def apply(self):
        self.result = (' '.join(self.name.get().splitlines()).strip(),
                       ' '.join(self.target.get().splitlines()).strip(), normalize_target_url(self.target_url.get()))
