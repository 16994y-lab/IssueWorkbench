from collections import OrderedDict
import ctypes
from copy import deepcopy
from ctypes import wintypes
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import filedialog, font, messagebox, simpledialog, ttk
import traceback
from uuid import uuid4

from PIL import Image, ImageDraw, ImageGrab, ImageOps, ImageTk

from app_version import TAG, VERSION
from annotation import AnnotationCanvas, _draw_marks, flatten, solid_masks, paint_solid
from batches import (BatchDetailsDialog, DEFAULT_BATCH_ID, batch_metadata, batch_prompts, batch_title,
                     missing_image_notes, needs_explanation, normalize_target_url, valid_batch_id)
from caption_pin import CaptionPin, apply_window_chrome
from clipboard_cache import ClipboardCache
from documents import open_document_preview
from group_canvas import GroupCanvas, group_mark_frame, project_group_marks, reanchor_group_mosaics, render_group
from help_ui import show_about, show_walkthrough
from i18n import set_language, tr
from native import (GlobalCaptureHotkey, PinnedImage, ScreenSelection, copy_files, copy_image, enable_dpi_awareness,
                    move_window, work_area)
from prompts import PromptPanel
from storage import (Store, clear_attachments, composition_images, composition_title,
                     data_directory, export_zip, has_group_output, issue_has_content, issue_title, make_submission,
                     remove_attachment, stage_submission)
from queue_view import QueueView, WorkspaceSearch, elide, filter_records
from storage import write_submission_zip
from submission_guard import Protection, Staging, has_mosaic, masked_group
from text_input import attach_unicode_input
from workspace_backup import create_backup, restore_copy
from theme import action_button, configure_widgets, get_theme, palette as T, set_action_ink, set_theme


FONT = 'Microsoft YaHei UI'
MARKS = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳'
MARK_PATTERN = re.compile(f'[{MARKS}]|［(\\d+)］')
GEOMETRY_PATTERN = re.compile(r'^(\d+)x(\d+)[+-]\d+[+-]\d+$')
NUMBERED_LINE = re.compile(r'^([ \t]*)([1-9]\d{0,8})\. (.*)$')


def clipboard_has_media():
    user32 = ctypes.windll.user32
    png = user32.RegisterClipboardFormatW('PNG')
    return any(user32.IsClipboardFormatAvailable(code) for code in (2, 8, 15, 17, png) if code)


def label(parent, text='', *, foreground=None, background=None, size=10, bold=False, localize=True, **options):
    return tk.Label(parent, text=tr(text) if localize else text, fg=foreground or T.INK, bg=background or T.PAPER,
                    font=(FONT, size, 'bold' if bold else 'normal'), **options)


def button(parent, text, command, *, variant='quiet', small=False, **options):
    foreground = T.FOCUS if variant in ('primary', 'selected') else T.HEADER_INK if variant == 'header' else T.INK
    return action_button(parent, text=tr(text), command=command, foreground=foreground,
                         padx=8 if small else 12, pady=5 if small else 7,
                         font=(FONT, 9 if small else 10, 'bold'), **options)


def horizontal_rule(parent):
    tk.Frame(parent, bg=T.BORDER, height=1).pack(fill='x')


def text_action(parent, text, command, *, selected=False, **options):
    return action_button(parent, text=tr(text), command=command, foreground=T.FOCUS if selected else T.HEADER_INK,
                         padx=8, pady=5, font=(FONT, 9, 'bold'), **options)


def reference(number):
    return MARKS[number - 1] if 1 <= number <= len(MARKS) else f'［{number}］'


def mini_pin_icon(size, pinned, master):
    width = size * 4
    image = Image.new('RGBA', (width, width))
    ink = T.ACCENT
    painter = ImageDraw.Draw(image)
    outline = ((.26, .18), (.74, .18), (.66, .38), (.66, .46), (.78, .56),
               (.78, .65), (.22, .65), (.22, .56), (.34, .46), (.34, .38))
    shape = [(round(x * width), round(y * width)) for x, y in outline]
    if pinned:
        painter.polygon(shape, fill=ink)
    else:
        painter.line(shape + shape[:1], fill=ink, width=max(4, width // 12), joint='curve')
    painter.line(((width // 2, round(width * .63)), (width // 2, round(width * .88))),
                 fill=ink, width=max(4, width // 12))
    if not pinned:
        image = image.rotate(-40, resample=Image.Resampling.BICUBIC)
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=master)


class ReuseAttachmentPicker(tk.Toplevel):
    def __init__(self, app, choices):
        super().__init__(app.root, bg=T.PAPER)
        self.app = app
        self.choices = choices
        self.visible = []
        self.has_current = bool(app.current and not app.current['archived'])
        current_files = app.current['files'] if self.has_current else ()
        self.current_files = {item['storage'].casefold() for item in current_files}
        self.title(tr('复用附件'))
        self.transient(app.root)
        self.minsize(490, 250)

        panel = tk.Frame(self, bg=T.PAPER, padx=14, pady=12)
        panel.pack(fill='both', expand=True)
        label(panel, '搜索文件名或问题标题').pack(anchor='w', pady=(0, 4))
        self.query = tk.StringVar(self)
        query_entry = ttk.Entry(panel, textvariable=self.query)
        query_entry.pack(fill='x', pady=(0, 8))

        files = tk.Frame(panel, bg=T.PAPER)
        files.pack(fill='both', expand=True)
        self.files = tk.Listbox(files, selectmode='extended', exportselection=False, height=10, width=52,
                                bg=T.PAPER, fg=T.INK, selectbackground=T.SELECTED, selectforeground=T.INK,
                                font=(FONT, 10), highlightthickness=1, highlightbackground=T.BORDER,
                                highlightcolor=T.FOCUS, relief='flat', bd=0)
        scroll = ttk.Scrollbar(files, orient='vertical', command=self.files.yview)
        self.files.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.files.pack(side='left', fill='both', expand=True)

        actions = tk.Frame(panel, bg=T.PAPER)
        actions.pack(fill='x', pady=(8, 0))
        button(actions, '取消', self.destroy).pack(side='left')
        self.add_new = button(actions, '复用并新建问题', lambda: self.apply(new=True))
        self.add_current = button(actions, '复用到当前问题', lambda: self.apply(new=False), variant='primary')
        self.add_new.pack(side='right')
        if self.has_current:
            self.add_current.pack(side='right')

        self.query.trace_add('write', self.refresh)
        self.files.bind('<<ListboxSelect>>', self.refresh_actions)
        self.files.bind('<Double-Button-1>', self.default_action)
        self.bind('<Return>', self.default_action)
        self.bind('<Escape>', lambda _event: self.destroy())
        self.refresh()
        self.grab_set()
        query_entry.focus_set()

    def refresh(self, *_args):
        words = self.query.get().casefold().split()
        self.visible = []
        self.files.delete(0, 'end')
        shown = set()
        for issue, attachment in self.choices:
            storage = attachment['storage'].casefold()
            name, title = attachment['name'], issue_title(issue)
            if masked_group(issue):
                name, storage = tr('打码整图副本'), ('group', issue['id'])
            elif has_mosaic(attachment.get('marks')):
                name = tr('打码副本') + ' · ' + name
            caption = name if name == title else f'{name}  ·  {title}'
            if storage not in shown and all(word in caption.casefold() for word in words):
                shown.add(storage)
                self.visible.append((issue, attachment))
                self.files.insert('end', caption)
        self.refresh_actions()

    def selected(self):
        return [self.visible[index] for index in self.files.curselection()]

    def refresh_actions(self, _event=None):
        selections = self.selected()
        adding_to_current = any(attachment['storage'].casefold() not in self.current_files
                                for _, attachment in selections)
        self.add_new.configure(state='normal' if selections else 'disabled')
        self.add_current.configure(state='normal' if adding_to_current else 'disabled')

    def default_action(self, _event):
        action = self.add_current if self.has_current else self.add_new
        action.invoke()
        return 'break'

    def apply(self, *, new):
        if self.app.reuse_selected_attachments(self.selected(), new=new, parent=self):
            self.destroy()


class Workbench:
    def __init__(self, root, directory):
        self.root = root
        self.store = Store(directory)
        self.language = 'en' if self.store.state.get('language') == 'en' else 'zh'
        self.reopen = False
        self.resume_view = None
        self.walkthrough = None
        self.walkthrough_timer = None
        set_language(self.language)
        self.pin = bool(self.store.state['pin'])
        self.current = None
        self.active_file = None
        self.note_attachment_id = None
        self.group_active = False
        self.composition_markup = False
        self.markup_frame = None
        self.attachment_view = None
        self.archives = False
        self.return_to_mini = False
        self.compact = False
        self.compact_locked = False
        self.expanded_geometry = self.stored_geometry('expanded_geometry')
        self.compact_geometry = self.stored_geometry('compact_geometry')
        self.size_timer = None
        self.loading_editor = False
        self.save_timer = None
        self.save_error = ''
        self.selection = None
        self.capturing = False
        self.preview = None
        self.review_after_import_failure = False
        self.mini = None
        self.mini_drag = None
        self.saved_notice = None
        self.saved_notice_timer = None
        self.temporary = tempfile.TemporaryDirectory(dir=self.store.directory, prefix='本次运行-')
        self.session_path = Path(self.temporary.name)
        # Staged clipboard attachments remain available after the preview and app are closed.
        self.clipboard_cache = ClipboardCache(self.store.directory)
        try:
            self.clipboard_cache.cleanup()
        except (OSError, RuntimeError):
            pass  # Clipboard staging is optional when opening the editor.

        set_theme(self.store.state.get('theme'))
        configure_widgets(root)
        self.scale = max(1, min(1.75, root.winfo_fpixels('1i') / 96))
        for family in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            font.nametofont(family).configure(family=FONT, size=10)
        root.title(tr('问题收集台') + ' ' + TAG + (' · ' + tr('恢复副本') if os.environ.get('ISSUE_DESK_RECOVERED') else ''))
        root.configure(bg=T.BG)
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.bind('<Control-v>', self.paste_keyboard, add='+')
        root.bind('<Control-s>', self.save_keyboard, add='+')
        root.bind('<Control-Alt-s>', lambda _event: self.capture())
        root.bind('<F1>', lambda _event: self.capture(append=self.compact and self.group_active))
        root.bind('<F3>', lambda _event: self.pin_clipboard())
        root.bind('<F8>', self.toggle_compact)
        root.bind('<Control-Shift-F>', self.search_everywhere)
        root.bind('<Unmap>', self.on_unmap, add='+')

        self.build_header()
        self.build_compact_operations()
        self.workspace = tk.Frame(root, bg=T.BG)
        self.workspace.pack(fill='both', expand=True, padx=self.px(10), pady=self.px(10))
        self.dividers = {side: self.build_divider(side) for side in ('top', 'bottom', 'left', 'right')}
        self.build_attachments()
        self.build_editor()
        self.build_queue()
        self.build_helpers()
        self.workspace.bind('<Configure>', self.apply_workspace_layout)
        self.apply_workspace_layout()
        self.status = tk.StringVar(value='')
        self.status_bar = label(root, textvariable=self.status, background=T.BG, foreground=T.MUTED, size=9, anchor='w')
        self.status_bar.pack(fill='x', padx=self.px(14), pady=(0, self.px(5)))
        self.retry_bar = tk.Frame(root, bg=T.SOFT)
        self.retry_label = label(self.retry_bar, text='', background=T.SOFT, foreground=T.ERROR, anchor='w', size=9)
        button(self.retry_bar, '重试暂存', self.retry_save, small=True).pack(side='right')
        self.retry_label.pack(side='left', expand=True, fill='x', padx=self.px(6))
        self.caption_pin = CaptionPin(root, self.toggle_pin)
        self.caption_pin.set_actions(self.caption_actions)
        self.capture_hotkey = GlobalCaptureHotkey(root, self.trigger_global_capture)
        root.bind('<Configure>', self.on_window_size, add='+')
        self.place_main()
        root.after_idle(self.open_initial)
        root.after_idle(self.restore_capture_hotkey)

    def open_initial(self):
        view = self.resume_view
        if view is None:
            if self.expanded_geometry:
                width, height = map(int, GEOMETRY_PATTERN.fullmatch(self.expanded_geometry).groups())
                if self.is_narrow_window(width, height):
                    self.expanded_geometry = None
            self.select_issue(self.new_batch_draft())
            self.show_main()
            if not self.store.state.get('walkthrough_seen'):
                self.walkthrough_timer = self.root.after(260, self.open_walkthrough)
            return
        editor_id = self.store.state.get('editor_active')
        issue = self.store.saved_issue(editor_id) or self.store.drafts.get(editor_id)
        self.archives = bool(issue and issue['archived'])
        self.only_missing_notes.set(view.get('only_missing_notes', False))
        self.search_query.set(view.get('search_query', ''))
        self.select_issue(issue)
        self.change_queue(view['archives'])
        if view['file']:
            self.edit_group_image(view['file'])
        elif view['group']:
            if view['markup']:
                self.show_group_markup()
            else:
                self.show_composition()
        self.show_note_scope(view.get('note_attachment'))
        mode = self.store.state.get('mode')
        if mode == 'full':
            self.show_main()
            if view['zoomed']:
                self.root.state('zoomed')
        elif mode == 'compact':
            self.open_compact(return_to_mini=view['return_to_mini'])
        else:
            self.show_mini()
        if view['guide'] is not None:
            self.walkthrough_timer = self.root.after_idle(lambda: self.open_walkthrough(step=view['guide'], show_workspace=False))
        self.resume_view = None

    def px(self, value):
        return round(value * self.scale)

    def build_header(self):
        self.header_actions = self.header_bar = tk.Frame(self.root, bg=T.HEADER)
        other_language = 'zh' if self.language == 'en' else 'en'
        actions = (
            ('theme', '☾' if get_theme() == 'dark' else '☀', self.toggle_theme),
            ('capture', '截图', self.capture), ('compact', '紧凑', self.open_compact),
            ('mini', '小窗', self.show_mini), ('import', '导入', self.choose_files),
            ('help', '帮助', self.open_help_menu),
            ('language', '中文' if other_language == 'zh' else 'English', lambda: self.switch_language(other_language)),
        )
        self.caption_actions = [(name, tr(title), command) for name, title, command in actions]
        controls = [text_action(self.header_actions, title, command) for _, title, command in actions]
        (self.theme_button, self.header_capture, self.header_compact, self.header_mini,
         self.header_import, self.help_button, self.language_button) = controls
        self.theme_button.configure(font=('Segoe UI Symbol', 9))
        for control in controls:
            control.pack(side='left', fill='y')
        self.pin_button = text_action(self.header_actions, self.pin_text(), self.toggle_pin)
        self.fallback_pin_images = {state: mini_pin_icon(self.px(17), state, self.root) for state in (False, True)}
        self.pin_button.configure(image=self.fallback_pin_images[self.pin], compound='none')

    def add_help_entries(self, menu):
        menu.add_command(label=tr('新手引导'), command=self.open_walkthrough)
        menu.add_command(label=tr('关于'), command=lambda: show_about(self.mini if self.mini_visible() else self.root, TAG))
        menu.add_command(label=tr('全局截图快捷键…'), command=self.edit_capture_hotkey)
        menu.add_command(label=tr('清理复制副本'), command=self.clear_clipboard_cache)
        menu.add_separator()
        menu.add_command(label=tr('私人备份（含原件）…'), command=self.backup_workspace)
        menu.add_command(label=tr('恢复到新目录…'), command=self.restore_workspace)
        menu.add_command(label=tr('打开恢复副本…'), command=self.open_workspace_copy)
        menu.add_separator()
        menu.add_command(label=tr('切换到日光模式' if get_theme() == 'dark' else '切换到黑暗模式'),
                         command=self.toggle_theme)
        languages = tk.Menu(menu, tearoff=False)
        languages.add_command(label='简体中文', command=lambda: self.switch_language('zh'),
                              state='disabled' if self.language == 'zh' else 'normal')
        languages.add_command(label='English', command=lambda: self.switch_language('en'),
                              state='disabled' if self.language == 'en' else 'normal')
        menu.add_cascade(label=tr('界面语言'), menu=languages)

    def backup_workspace(self):
        parent = self.mini if self.mini_visible() else self.root
        title = tr('私人备份（含原件）…')
        if not messagebox.askokcancel(title, tr('备份含所有批次、草稿、提示词和打码前的原件。文件未加密，请私下保管，不要当作提交包发送。') +
                                      '\n' + tr('含实心遮挡的备份需用支持此功能的版本恢复。'),
                                      parent=parent, default=messagebox.CANCEL):
            return
        path = filedialog.asksaveasfilename(parent=parent, title=title, defaultextension='.zip',
                                             filetypes=[('ZIP', '*.zip')], initialfile='私密备份-问题收集台.zip')
        if not path or not self.persist():
            return
        try:
            output = create_backup(self.store, path)
        except (ValueError, OSError) as error:
            messagebox.showerror(title, str(error), parent=parent)
            return
        messagebox.showinfo(title, tr('备份已校验。请妥善保管原件。') + '\n' + str(output), parent=parent)

    def invalidate_import_preview(self):
        # Keep the clipboard and the files it may still reference intact.
        self.close_preview()
        self.review_after_import_failure = True

    def report_restore_failure(self, parent, title, error):
        self.invalidate_import_preview()
        warning = tr('当前工作区未切换。剪贴板未更新，粘贴时仍可能出现上次复制的内容。')
        messagebox.showerror(title, str(error) + '\n\n' + warning, parent=parent)

    def restore_workspace(self):
        parent = self.mini if self.mini_visible() else self.root
        title = tr('恢复到新目录…')
        archive = filedialog.askopenfilename(parent=parent, title=title, filetypes=[('ZIP', '*.zip')])
        if not archive:
            return
        folder = filedialog.askdirectory(parent=parent, title=tr('选择存放恢复副本的位置'), mustexist=True)
        if not folder:
            return
        self.close_preview()
        try:
            target = Path(folder).resolve() / ('问题收集台-恢复副本-' + uuid4().hex[:8])
            if target.is_relative_to(self.store.directory.resolve()):
                raise ValueError(tr('请选择工作区以外尚不存在的新目录。'))
            output = restore_copy(archive, target)
        except (ValueError, OSError) as error:
            self.report_restore_failure(parent, title, error)
            return
        if messagebox.askyesno(title, tr('已恢复到独立目录，当前工作区未改变。要在新窗口打开副本吗？') +
                                '\n' + str(output), parent=parent):
            self.open_workspace_copy(output)

    def open_workspace_copy(self, folder=None):
        parent = self.mini if self.mini_visible() else self.root
        title = tr('打开恢复副本…')
        folder = folder or filedialog.askdirectory(parent=parent, title=title, mustexist=True)
        if not folder:
            return
        self.close_preview()
        try:
            directory = Path(folder).resolve(strict=True)
            local = [directory / name for name in ('工作草稿.json', '附件', '常用提示词.json')]
            if (directory.is_relative_to(self.store.directory.resolve()) or
                    any(p.is_symlink() or p.is_junction() for p in local) or
                    not directory.name.startswith('问题收集台-恢复副本-') or
                    not (directory / '工作草稿.json').is_file()):
                raise ValueError(tr('请选择恢复时创建的副本目录。'))
            subprocess.Popen([sys.executable, '-s', '-B', str(Path(__file__).resolve())],
                             cwd=Path(__file__).resolve().parent,
                             env=dict(os.environ, ISSUE_DESK_DATA=str(directory), ISSUE_DESK_RECOVERED='1'),
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (ValueError, OSError) as error:
            self.report_restore_failure(parent, title, error)

    def open_help_menu(self):
        menu = tk.Menu(self.root, tearoff=False)
        self.add_help_entries(menu)
        anchor = self.caption_pin.action_anchor('help')
        if anchor is None:
            anchor = self.help_button.winfo_rootx(), self.help_button.winfo_rooty() + self.help_button.winfo_height()
        try:
            menu.tk_popup(*anchor)
        finally:
            menu.grab_release()

    def restore_capture_hotkey(self):
        try:
            self.capture_hotkey.configure(self.store.state.get('capture_hotkey', ''))
        except (OSError, ValueError) as error:
            self.set_status(str(error))

    def edit_capture_hotkey(self):
        parent = self.mini if self.mini_visible() else self.root
        title = tr('全局截图快捷键…')
        previous = self.store.state.get('capture_hotkey', '')
        active = self.capture_hotkey.shortcut
        entered = simpledialog.askstring(title, tr('请输入例如 Ctrl+Shift+S 或 Alt+F2 的组合，留空可关闭。'),
                                         parent=parent, initialvalue=previous)
        if entered is None:
            return
        try:
            shortcut = self.capture_hotkey.configure(entered)
        except (OSError, ValueError) as error:
            messagebox.showwarning(title, str(error), parent=parent)
            return
        self.store.state['capture_hotkey'] = shortcut
        if not self.persist():
            self.store.state['capture_hotkey'] = previous
            try:
                self.capture_hotkey.configure(active)
            except OSError as error:
                self.set_status(str(error))
            return
        status = tr('按 {shortcut} 可在其他应用中启动截图。').format(shortcut=shortcut) if shortcut else tr('全局截图快捷键已关闭。')
        self.set_status(status)
        messagebox.showinfo(title, status, parent=parent)

    def trigger_global_capture(self):
        if self.root.grab_current() is None:
            from_mini = self.mini_visible()
            self.capture(from_mini=from_mini, append=not from_mini and self.compact and self.group_active)

    def open_walkthrough(self, *, step=0, show_workspace=True):
        if self.walkthrough_timer is not None:
            self.root.after_cancel(self.walkthrough_timer)
            self.walkthrough_timer = None
        if show_workspace and (self.compact or self.mini_visible()):
            self.show_main()
        if self.walkthrough:
            return
        steps = [
            (self.attachment_header, '选择工作界面', '这里是操作台。点「紧凑」只留图片和说明，点「小窗」收进右下角悬浮条。'),
            (self.attachment_header, '收集截图', '点「截图」框选屏幕，或在左侧图片区右键粘贴图片和文件。'),
            (self.attachment_body, '编辑图片', '在左边查看、标注和排列图片。图片标签旁的 × 可以移除单张图。'),
            (self.save_button, '保存一组图文', '可在右侧补充说明，也可只保存图片。点「保存问题」把这一组加入待提交。'),
            (self.queue_panel, '管理提交和归档', '勾选记录后可预览提交或归档。在已归档中可以恢复或彻底删除。'),
            (self.editor_header, '切换日光或黑暗', '点太阳或月亮切换配色。点右侧的语言按钮直接切换中英文。'),
        ]

        def finish():
            self.walkthrough = None
            self.store.state['walkthrough_seen'] = True
            self.persist()

        caption_steps = {0: 'compact', 1: 'capture', 5: 'theme'}
        self.walkthrough = show_walkthrough(self.root, steps, finish, is_available=lambda: not self.compact,
                                           on_step=lambda index: self.caption_pin.highlight_action(caption_steps.get(index)))
        if step:
            self.walkthrough.index = min(step, len(steps) - 1)
            self.walkthrough.update_step()

    def switch_language(self, language):
        self.switch_setting('language', language, self.language)

    def toggle_theme(self):
        current = get_theme()
        self.switch_setting('theme', 'daylight' if current == 'dark' else 'dark', current)

    def switch_setting(self, key, value, current):
        if value == current:
            return
        self.store.state[key] = value
        self.remember_window_geometry()
        if self.persist():
            self.resume_view = {
                'archives': self.archives,
                'only_missing_notes': self.only_missing_notes.get(),
                'search_query': self.search_query.get(),
                'file': self.active_file['id'] if self.active_file else None,
                'note_attachment': self.note_attachment_id,
                'group': self.group_active,
                'markup': self.composition_markup,
                'guide': self.walkthrough.index if self.walkthrough else 0 if self.walkthrough_timer else None,
                'return_to_mini': self.return_to_mini,
                'zoomed': self.root.state() == 'zoomed',
            }
            self.reopen = True
            self.close(saved=True)
        else:
            self.store.state[key] = current

    def mini_visible(self):
        return bool(self.mini and self.mini.state() == 'normal')

    def build_compact_operations(self):
        self.compact_operations = tk.Frame(self.root, bg=T.PAPER, highlightthickness=1, highlightbackground=T.BORDER)
        self.compact_footer = actions = tk.Frame(self.root, bg=T.BG)
        self.compact_clear = text_action(actions, '清空', self.clear_all)
        self.compact_clear.pack(side='left', fill='y', padx=(0, self.px(4)))
        self.compact_back = text_action(actions, '返回组图', self.show_composition)
        text_action(actions, '操作台', self.toggle_compact).pack(side='right', fill='y')
        self.compact_save = text_action(actions, '保存', self.save_issue)
        self.compact_save.pack(side='right', fill='y')
        self.compact_tool_host = tk.Frame(self.compact_operations, bg=T.PAPER)
        self.compact_tool_host.pack(fill='x')

    def new_panel(self):
        panel = tk.Frame(self.workspace, bg=T.PAPER, highlightthickness=1, highlightbackground=T.BORDER)
        panel.pack_propagate(False)
        return panel

    def panel_header(self, parent, text):
        head = tk.Frame(parent, bg=T.PAPER)
        head.pack(fill='x')
        label(head, text, size=12, bold=True).pack(side='left', padx=self.px(12), pady=self.px(8))
        horizontal_rule(parent)
        return head

    def build_attachments(self):
        self.attachment_panel = self.new_panel()
        self.attachment_header = tk.Frame(self.attachment_panel, bg=T.PAPER)
        self.attachment_header.pack(fill='x')
        header = self.panel_header(self.attachment_header, '截图与附件')
        text_action(header, '＋ 添加附件', self.choose_files).pack(side='right', padx=self.px(7), fill='y')
        text_action(header, '复用附件', self.choose_reusable_attachments).pack(side='right', fill='y')
        self.group_button = text_action(header, '组图 / 流程图', self.show_composition)
        self.group_button.pack(side='right', fill='y')
        self.attachment_body = tk.Frame(self.attachment_panel, bg=T.SOFT)
        self.attachment_body.pack(fill='both', expand=True)
        self.board = AnnotationCanvas(self.attachment_body, on_change=self.marks_changed, on_reference=self.insert_reference,
                                      allocate_number=self.allocate_number, toolbar_parent=self.root)
        self.group_board = GroupCanvas(self.attachment_body, on_change=self.composition_changed,
                                       on_edit_image=self.edit_group_image, on_annotate_group=self.show_group_markup,
                                       toolbar_parent=self.root)
        self.empty_canvas = tk.Frame(self.attachment_body, bg=T.SOFT)
        self.empty_inner = tk.Frame(self.empty_canvas, bg=T.SOFT)
        self.empty_inner.place(relx=.5, rely=.5, anchor='center')
        self.empty_title = label(self.empty_inner, background=T.SOFT, size=13, bold=True, wraplength=self.px(410))
        self.empty_title.pack(pady=(0, self.px(7)))
        self.empty_canvas.bind('<Configure>', lambda event: self.empty_title.configure(
            wraplength=max(self.px(50), min(self.px(410), event.width - self.px(20)))), add='+')
        self.empty_hint = label(self.empty_inner, background=T.SOFT, foreground=T.MUTED, size=9)
        self.empty_hint.pack(pady=(0, self.px(8)))
        self.empty_action = button(self.empty_inner, '添加截图或文件', self.choose_files, variant='white')
        self.empty_action.pack()
        self.attachment_footer = tk.Frame(self.attachment_panel, bg=T.PAPER)
        self.attachment_footer.pack(side='bottom', fill='x', before=self.attachment_body)
        horizontal_rule(self.attachment_footer)
        self.attachment_strip = strip = tk.Frame(self.attachment_footer, bg=T.PAPER)
        strip.pack(fill='x', padx=self.px(10), pady=self.px(4))
        self.clear_pictures_button = text_action(strip, '清空', self.clear_pictures)
        self.clear_pictures_button.pack(side='right', fill='y', padx=(self.px(6), 0))
        file_area = tk.Frame(strip, bg=T.PAPER)
        file_area.pack(side='left', fill='x', expand=True)
        self.file_strip = tk.Canvas(file_area, bg=T.PAPER, height=self.clear_pictures_button.winfo_reqheight(), highlightthickness=0)
        self.file_strip.pack(fill='x')
        self.file_scroll = ttk.Scrollbar(self.attachment_footer, orient='horizontal', command=self.file_strip.xview)
        self.file_strip.configure(xscrollcommand=self.on_file_scroll)
        self.file_buttons = tk.Frame(self.file_strip, bg=T.PAPER)
        self.file_strip.create_window(0, 0, anchor='nw', window=self.file_buttons)
        self.file_buttons.bind('<Configure>', lambda _event: self.file_strip.configure(scrollregion=self.file_strip.bbox('all')))
        for region in (self.attachment_panel, self.attachment_body, self.empty_canvas, self.empty_inner,
                       self.empty_title, self.empty_hint, self.file_strip, self.board.canvas, self.group_board.canvas):
            region.bind('<Button-3>', self.paste_menu, add='+')

    def on_file_scroll(self, lower, upper):
        self.file_scroll.set(lower, upper)
        if float(lower) <= 0 and float(upper) >= 1:
            self.file_scroll.pack_forget()
        elif not self.file_scroll.winfo_manager():
            self.file_scroll.pack(fill='x', before=self.attachment_strip)

    def build_editor(self):
        self.editor_panel = self.new_panel()
        self.editor_header = tk.Frame(self.editor_panel, bg=T.PAPER)
        self.editor_header.pack(fill='x')
        header = self.panel_header(self.editor_header, '文字说明')
        self.note_scope_host = header
        self.note_scope_button = text_action(self.root, '整组说明', self.toggle_note_scope)
        self.mount_note_scope()
        self.editor_state = tk.StringVar(value='')
        label(header, textvariable=self.editor_state, foreground=T.MUTED, size=9).pack(side='right', padx=self.px(12))
        self.editor_body = editor = tk.Frame(self.editor_panel, bg=T.PAPER)
        editor.pack(fill='both', expand=True, padx=self.px(14), pady=self.px(12))
        self.editor_fields = tk.Frame(editor, bg=T.PAPER)
        self.editor_fields.pack(fill='x')
        label(self.editor_fields, '标题（选填）', bold=True).pack(anchor='w', pady=(0, self.px(5)))
        self.title_var = tk.StringVar()
        self.title = tk.Entry(self.editor_fields, textvariable=self.title_var, bg=T.SOFT, fg=T.INK,
                              selectbackground=T.SELECTED, selectforeground=T.INK,
                              insertbackground=T.INK, disabledbackground=T.SOFT, bd=0, highlightthickness=1,
                              highlightbackground=T.BORDER, highlightcolor=T.FOCUS, font=(FONT, 10))
        self.title.pack(fill='x', ipady=self.px(6), pady=(0, self.px(12)))
        self.title.bind('<Control-v>', self.paste_into_editor)
        self.title_var.trace_add('write', lambda *_ignored: self.editor_edited())
        self.description = tk.Text(editor, bg=T.SOFT, fg=T.INK, selectbackground=T.SELECTED, selectforeground=T.INK,
                                   insertbackground=T.INK, wrap='word',
                                   undo=True, bd=0, height=5, padx=self.px(9), pady=self.px(8), spacing3=self.px(3),
                                   highlightthickness=1, highlightbackground=T.BORDER, highlightcolor=T.FOCUS,
                                   font=(FONT, 10))
        self.description.pack(fill='both', expand=True)
        self.description.bind('<<Modified>>', self.description_edited)
        self.description.bind('<Button-3>', self.description_menu)
        self.description.bind('<Control-v>', self.paste_into_editor)
        self.description.bind('<Control-Shift-KeyPress-L>', self.insert_numbered_item)
        self.description.bind('<Return>', self.continue_numbered_item)
        self.description.bind('<KP_Enter>', self.continue_numbered_item)
        attach_unicode_input(self.root, self.title, self.description,
                             scope=lambda: (self.current['id'] if self.current else None, self.note_attachment_id))
        self.description.tag_configure('reference', foreground=T.FOCUS, underline=True)
        self.description.tag_bind('reference', '<Button-1>', self.locate_reference)
        self.editor_hint = label(editor, '点击图上的编号，可以把编号插入说明。', foreground=T.MUTED, size=9)
        self.editor_hint.pack(anchor='w', side='bottom', before=self.description, pady=(self.px(7), 0))
        self.editor_footer = tk.Frame(self.editor_panel, bg=T.PAPER)
        self.editor_footer.pack(side='bottom', fill='x', before=editor)
        horizontal_rule(self.editor_footer)
        actions = tk.Frame(self.editor_footer, bg=T.PAPER)
        actions.pack(fill='x', padx=self.px(10), pady=self.px(4))
        self.clear_group_button = text_action(actions, '整组清空', self.clear_all)
        self.clear_group_button.pack(side='left', fill='y')
        self.save_button = text_action(actions, '保存问题', self.save_issue)
        self.save_button.pack(side='right', fill='y')
        self.clear_text_button = text_action(actions, '清空文字', self.clear_text)
        self.clear_text_button.pack(side='right', fill='y', padx=(0, self.px(8)))

    def mount_note_scope(self):
        host = self.compact_footer if self.compact else self.note_scope_host
        control = self.note_scope_button
        control.pack_forget()
        control.configure(bg=host.cget('bg'), activebackground=host.cget('bg'))
        control.pack(in_=host, side='left', fill='y')

    def build_queue(self):
        self.archive_selected_ids = set()
        self.only_missing_notes = tk.BooleanVar(master=self.root, value=False)
        self.search_query = tk.StringVar(master=self.root)
        self.queue_thumbnails = OrderedDict()
        self.queue_panel = self.new_panel()
        header = self.panel_header(self.queue_panel, '问题列表')
        self.pending_tab = button(header, '待提交 0', lambda: self.change_queue(False), small=True, variant='selected')
        self.pending_tab.pack(side='left', padx=(0, self.px(5)))
        self.archive_tab = button(header, '已归档 0', lambda: self.change_queue(True), small=True, variant='white')
        self.archive_tab.pack(side='left')
        button(header, '＋ 新增问题', self.new_blank, small=True, variant='white').pack(side='right', padx=self.px(7))
        batches = tk.Frame(self.queue_panel, bg=T.PAPER)
        batches.pack(fill='x', padx=self.px(7))
        self.batch_picker = text_action(batches, '', self.show_batch_menu)
        set_action_ink(self.batch_picker, T.INK)
        self.batch_picker.pack(side='left')
        self.batch_menu = None
        self.move_batch_menu = None
        self.move_batch_button = text_action(batches, '移到批次', self.show_move_batch_menu)
        self.move_batch_button.pack(side='left', padx=(self.px(4), 0))
        tk.Checkbutton(batches, text=tr('待补说明'), variable=self.only_missing_notes, command=self.render_queue,
                       bg=T.PAPER, fg=T.INK, selectcolor=T.SELECTED, activebackground=T.PAPER,
                       activeforeground=T.INK, bd=0).pack(side='right')
        search = ttk.Entry(batches, textvariable=self.search_query, width=14)
        search.pack(side='right', padx=self.px(3))
        label(batches, '搜索', size=9).pack(side='right')
        search.bind('<Escape>', lambda _event: self.search_query.set(''))
        self.search_query.trace_add('write', lambda *_: self.render_queue())
        for variable in (self.search_query, self.only_missing_notes):
            variable.trace_add('write', self.clear_retained_selection)
        self.root.bind('<Control-f>', lambda _event: search.focus_set() if not self.compact else None)
        horizontal_rule(self.queue_panel)
        body = tk.Frame(self.queue_panel, bg=T.PAPER)
        body.pack(fill='both', expand=True)
        self.queue_canvas = tk.Canvas(body, bg=T.PAPER, highlightthickness=0, height=self.px(80))
        scroll = ttk.Scrollbar(body, orient='vertical', command=self.queue_canvas.yview)
        self.queue_canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.queue_canvas.pack(side='left', fill='both', expand=True)
        self.queue_rows = tk.Frame(self.queue_canvas, bg=T.PAPER)
        self.queue_frame = self.queue_canvas.create_window(0, 0, anchor='nw', window=self.queue_rows)
        self.queue_view = QueueView(self, scroll, label, text_action, search)
        footer = tk.Frame(self.queue_panel, bg=T.PAPER)
        footer.pack(side='bottom', fill='x', padx=self.px(10), pady=self.px(6), before=body)
        tk.Frame(self.queue_panel, bg=T.BORDER, height=1).pack(side='bottom', fill='x', before=body)
        self.all_var = tk.BooleanVar()
        self.select_all = tk.Checkbutton(footer, text=tr('全选'), variable=self.all_var, command=self.toggle_all,
                                         bg=T.PAPER, fg=T.INK, selectcolor=T.SELECTED, activebackground=T.PAPER, bd=0)
        queue_actions = tk.Frame(footer, bg=T.PAPER)
        queue_actions.pack(side='right')
        self.select_all.pack(side='left')
        self.queue_info = label(footer, foreground=T.MUTED, size=9)
        self.queue_info.pack(side='left', padx=(self.px(8), 0))
        self.preview_button = button(queue_actions, '预览提交', self.open_preview, variant='primary')
        self.preview_button.pack(side='right')
        self.archive_selected_button = button(queue_actions, '归档所选', self.archive_selected, small=True)
        self.restore_button = button(queue_actions, '恢复所选', self.restore_issue, small=True)
        self.delete_archived_button = button(queue_actions, '彻底删除', self.permanently_delete_selected, small=True)
        set_action_ink(self.delete_archived_button, T.ERROR, hover=T.ERROR)

    def build_helpers(self):
        self.helper_panel = self.new_panel()
        self.prompts = PromptPanel(self.helper_panel, self.store.directory / '常用提示词.json', self.apply_prompt)
        self.prompts.pack(fill='both', expand=True)

    @property
    def active_batch_id(self):
        return valid_batch_id(self.store.state, self.store.state.get('active_batch_id'))

    @property
    def batch_title(self):
        return batch_title(self.store.state, self.active_batch_id)

    @property
    def batch_target(self):
        return batch_metadata(self.store.state, self.active_batch_id).get('target', '')

    @property
    def batch_target_url(self):
        return normalize_target_url(batch_metadata(self.store.state, self.active_batch_id).get('target_url', ''))

    def open_batch_target(self, parent=None):
        url = self.batch_target_url
        if not url:
            return
        try:
            os.startfile(url)
        except OSError:
            messagebox.showerror(tr('无法打开目标对话'), tr('请检查链接和系统中的默认应用。'), parent=parent or self.root)

    @property
    def batch_prompts(self):
        return batch_prompts(self.store.state, self.active_batch_id)

    def batch_ids(self):
        configured = self.store.state.get('collection_batches', {})
        return (DEFAULT_BATCH_ID, *(batch_id for batch_id in configured if batch_id != DEFAULT_BATCH_ID))

    def show_batch_menu(self):
        picker = self.batch_picker
        if self.batch_menu is not None:
            self.batch_menu.destroy()
        menu = tk.Menu(picker, tearoff=False, bg=T.PAPER, fg=T.INK,
                       activebackground=T.SELECTED, activeforeground=T.INK)
        self.batch_menu = menu
        menu.batch_choice = tk.StringVar(master=menu, value=self.active_batch_id)
        for batch_id in self.batch_ids():
            menu.add_radiobutton(label=batch_title(self.store.state, batch_id), variable=menu.batch_choice,
                                 value=batch_id, command=lambda current_id=batch_id: self.switch_batch(current_id))
        menu.add_separator()
        menu.add_command(label=tr('跨批次搜索'), command=self.search_everywhere, accelerator='Ctrl+Shift+F')
        menu.add_command(label=tr('新建批次'), command=self.edit_batch)
        menu.add_command(label=tr('编辑批次'), command=lambda: self.edit_batch(self.active_batch_id))
        try:
            menu.tk_popup(picker.winfo_rootx(), picker.winfo_rooty() + picker.winfo_height())
        finally:
            menu.grab_release()

    def search_everywhere(self, _event=None):
        if self.persist():
            WorkspaceSearch(self, label, button)
        return 'break'

    def open_found_issue(self, issue_id):
        issue = self.store.saved_issue(issue_id) or self.store.drafts.get(issue_id)
        if not issue:
            return
        batch = valid_batch_id(self.store.state, issue.get('batch_id'))
        if self.active_batch_id != batch:
            self.switch_batch(batch)
            if self.active_batch_id != batch:
                return
        self.close_preview()
        if self.compact:
            self.show_main()
        self.archives = issue['archived']
        self.only_missing_notes.set(False)
        self.search_query.set('')
        self.select_issue(issue)
        records = self.queue_view.records
        for index, row in enumerate(records):
            if row['id'] == issue_id:
                self.queue_canvas.yview_moveto(index / len(records))
                break

    def edit_batch(self, batch_id=None):
        state = self.store.state
        editing = batch_id is not None
        metadata = batch_metadata(state, batch_id)
        initial = ((batch_title(state, batch_id), metadata.get('target', ''), metadata.get('target_url', ''))
                   if editing else ('', '', ''))
        dialog = BatchDetailsDialog(self.root, initial, editing=editing)
        if not dialog.result:
            return
        name, target, target_url = dialog.result
        if any(batch_title(state, existing).casefold() == name.casefold()
               for existing in self.batch_ids() if existing != batch_id):
            messagebox.showinfo(tr('批次名称'), tr('已存在同名批次。'), parent=self.root)
            return
        previous = state.get('collection_batches', {})
        batch_id = batch_id or uuid4().hex
        state['collection_batches'] = {**previous, batch_id: {**metadata, 'name': name, 'target': target,
                                                             'target_url': target_url}}
        if not self.persist():
            state['collection_batches'] = previous
            return
        if editing:
            self.render_queue()
        else:
            self.switch_batch(batch_id)

    def switch_batch(self, batch_id):
        if batch_id == self.active_batch_id or batch_id not in self.batch_ids():
            return
        self.stash_editor(keep_empty=False)
        state = self.store.state
        previous = state.get('active_batch_id')
        state['active_batch_id'] = batch_id
        if not self.persist(stage=False):
            if previous is None:
                state.pop('active_batch_id')
            else:
                state['active_batch_id'] = previous
            return
        self.close_preview()
        self.archives = False
        self.archive_selected_ids.clear()
        self.only_missing_notes.set(False)
        self.search_query.set('')
        self.select_issue(self.new_batch_draft(), remember=False)

    def show_move_batch_menu(self):
        picker = self.move_batch_button
        if self.move_batch_menu is not None:
            self.move_batch_menu.destroy()
        menu = tk.Menu(picker, tearoff=False, bg=T.PAPER, fg=T.INK,
                       activebackground=T.SELECTED, activeforeground=T.INK)
        self.move_batch_menu = menu
        for batch_id in self.batch_ids():
            if batch_id != self.active_batch_id:
                menu.add_command(label=batch_title(self.store.state, batch_id),
                                 command=lambda target=batch_id: self.move_selected_to_batch(target))
        try:
            menu.tk_popup(picker.winfo_rootx(), picker.winfo_rooty() + picker.winfo_height())
        finally:
            menu.grab_release()

    def move_selected_to_batch(self, target):
        ids = [issue['id'] for issue in (self.selected_archived() if self.archives else self.checked_pending())]
        if not ids:
            return
        self.stash_editor(keep_empty=False)
        try:
            moved = self.store.move_issues(ids, source=self.active_batch_id, target=target,
                                           archived=self.archives, working=self.current)
        except OSError as error:
            self.set_status(tr('移动问题失败：{error}').format(error=error))
            return
        if not moved:
            return
        moved_ids = {issue['id'] for issue in moved}
        self.archive_selected_ids.difference_update(moved_ids)
        if self.current and self.current['id'] in moved_ids:
            candidates = self.archived_records() if self.archives else self.pending() + self.new_draft_rows()
            self.select_issue(next(iter(self.visible_queue_rows(candidates)), None), remember=False)
        else:
            self.render_queue()
        self.set_status(tr('已将 {count} 条问题移到「{batch}」。').format(
            count=len(moved), batch=batch_title(self.store.state, target)))

    def new_batch_draft(self, attachments=()):
        issue = self.store.new_draft(attachments)
        if self.active_batch_id != DEFAULT_BATCH_ID:
            issue['batch_id'] = self.active_batch_id
        return issue

    def in_active_batch(self, issue):
        return valid_batch_id(self.store.state, issue.get('batch_id')) == self.active_batch_id

    def visible_queue_rows(self, records):
        return filter_records(records, self.search_query.get(), self.only_missing_notes.get())

    def pending(self):
        return [issue for issue in self.store.issues if not issue['archived'] and self.in_active_batch(issue)]

    def selected(self):
        return [issue for issue in self.checked_pending() if issue_has_content(issue)]

    def new_draft_rows(self):
        saved_ids = {issue['id'] for issue in self.store.issues}
        drafts = dict(self.store.drafts)
        if self.current and not self.current['archived']:
            drafts[self.current['id']] = self.current
        return [draft for draft in reversed(list(drafts.values()))
                if draft['id'] not in saved_ids and self.in_active_batch(draft) and issue_has_content(draft)]

    def set_status(self, text):
        self.status.set(self.save_error or tr(text))

    def report_save_error(self, error):
        self.dismiss_saved_notice()
        self.save_error = tr(f'保存失败：{error}')
        self.status.set(self.save_error)
        self.retry_label.configure(text=tr('尚未写入本机，请重试。') + '  ' + str(error))
        self.retry_bar.pack(side='bottom', fill='x', before=self.workspace)
        if self.mini_visible():
            self.open_compact(return_to_mini=True)

    def clear_save_error(self):
        if self.save_error:
            self.save_error = ''
            self.retry_bar.pack_forget()
            self.status.set('')

    def retry_save(self):
        if self.persist():
            self.set_status('已暂存到本机。')

    def show_saved_notice(self):
        self.dismiss_saved_notice()
        anchor = self.mini if self.mini_visible() else self.root
        popup = tk.Toplevel(anchor)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.attributes('-topmost', self.pin)
        popup.configure(bg=T.ACCENT, highlightthickness=1, highlightbackground=T.BORDER)
        label(popup, '✓  已保存', foreground=T.ACCENT_INK, background=T.ACCENT, size=10, bold=True).pack(fill='both', expand=True)
        width, height = self.px(112), self.px(34)
        if anchor is self.root:
            area = self.workspace
            x = area.winfo_rootx() + (area.winfo_width() - width) // 2
            y = area.winfo_rooty() + (area.winfo_height() - height) // 2
        else:
            left, top, right, bottom = work_area()
            x, y = (left + right - width) // 2, (top + bottom - height) // 2
        popup.geometry(f'{width}x{height}+{max(0, x)}+{max(0, y)}')
        popup.deiconify()
        if x < 0 or y < 0:
            move_window(popup, x, y)
        self.saved_notice = popup
        self.saved_notice_timer = self.root.after(1000, self.dismiss_saved_notice)

    def dismiss_saved_notice(self):
        if self.saved_notice_timer is not None:
            self.root.after_cancel(self.saved_notice_timer)
            self.saved_notice_timer = None
        if self.saved_notice is not None:
            if self.saved_notice.winfo_exists():
                self.saved_notice.destroy()
            self.saved_notice = None

    def schedule_save(self):
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
        self.save_timer = self.root.after(280, self.persist)

    def stash_editor(self, *, keep_empty=True):
        self.sync_editor()
        if not self.current or self.current['archived']:
            return
        issue_id = self.current['id']
        if keep_empty or issue_has_content(self.current) or self.store.saved_issue(issue_id):
            self.store.stage_draft(self.current)
        else:
            self.store.discard_draft(issue_id)

    def persist(self, *, stage=True):
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
            self.save_timer = None
        issue = self.current
        draft_id = issue['id'] if stage and issue and not issue['archived'] else None
        old_draft = self.store.drafts.get(draft_id)
        if stage:
            self.stash_editor()
        try:
            self.store.save(working=self.current)
        except (OSError, ValueError) as error:
            self.report_save_error(error)
            return False
        self.clear_save_error()
        if draft_id and not self.archives:
            new_draft = self.store.drafts.get(draft_id)
            if old_draft != new_draft:
                self.render_queue()
        if self.preview and self.preview.winfo_exists():
            self.preview.update_revision_notice()
        return True

    def select_issue(self, issue, *, remember=True):
        if issue is not None and not self.in_active_batch(issue):
            return
        if remember:
            self.stash_editor(keep_empty=False)
        self.current = issue = self.store.working_copy(issue) if issue else None
        self.note_attachment_id = None
        self.store.state['editor_active'] = issue['id'] if issue else None
        files = issue['files'] if issue else []
        self.group_active = bool(issue and (issue.get('composition') or {}).get('items'))
        self.composition_markup = bool(self.group_active and issue.get('composition_marks'))
        self.active_file = None if self.group_active else next(
            (item for item in files if item['kind'] == 'image'), next(iter(files), None))
        self.load_editor()
        self.refresh_files()
        self.render_file()
        self.render_queue()
        self.schedule_save()

    def load_editor(self):
        issue = self.current
        self.loading_editor = True
        editable = bool(issue and not issue['archived'])
        self.title.configure(state='normal')
        self.title_var.set(issue['title'] if issue else '')
        self.save_button.configure(state='normal' if editable else 'disabled')
        self.compact_save.configure(state='normal' if editable else 'disabled')
        saved = issue and self.store.saved_issue(issue['id']) and issue['id'] not in self.store.drafts
        self.editor_state.set(tr('已归档' if issue and issue['archived'] else '已保存' if saved else '本地草稿' if issue else ''))
        self.loading_editor = False
        self.load_note()

    def note_target(self):
        issue = self.current
        if issue and self.note_attachment_id:
            return next((item for item in issue['files'] if item['id'] == self.note_attachment_id), issue)
        return issue

    def load_note(self):
        editable = bool(self.current and not self.current['archived'])
        target = self.note_target()
        self.loading_editor = True
        try:
            self.description.configure(state='normal')
            self.description.delete('1.0', 'end')
            if target:
                self.description.insert('1.0', target.get('description', ''))
            self.description.edit_reset()
            self.description.edit_modified(False)
            self.tag_references()
            self.description.configure(state='normal' if editable else 'disabled')
            self.title.configure(state='normal' if editable and not self.note_attachment_id else 'disabled')
        finally:
            self.loading_editor = False
        self.refresh_note_scope()
        self.refresh_clear_actions()

    def refresh_note_scope(self):
        if self.current and self.note_attachment_id:
            number = next((index for index, item in enumerate(self.current['files'], 1)
                           if item['id'] == self.note_attachment_id), None)
        else:
            number = None
        text = (tr('附件 {number} 说明').format(number=number) if number else tr('整组说明'))
        self.note_scope_button.configure(text=text, state='normal' if self.active_file else 'disabled')

    def show_note_scope(self, attachment_id):
        if self.note_attachment_id == attachment_id:
            self.refresh_note_scope()
            return
        self.sync_editor()
        self.note_attachment_id = attachment_id
        self.load_note()

    def toggle_note_scope(self):
        if self.active_file:
            self.show_note_scope(None if self.note_attachment_id else self.active_file['id'])

    def sync_editor(self):
        if self.current and not self.current['archived'] and not self.loading_editor:
            self.current['title'] = self.title_var.get()
            target = self.note_target()
            words = self.description.get('1.0', 'end-1c')
            if target is self.current or words:
                target['description'] = words
            else:
                target.pop('description', None)

    def editor_edited(self):
        if self.loading_editor or not self.current or self.current['archived']:
            return
        self.sync_editor()
        self.editor_state.set(tr('草稿有修改'))
        self.refresh_clear_actions()
        self.schedule_save()

    def description_edited(self, _event):
        if self.description.edit_modified():
            self.description.edit_modified(False)
            self.tag_references()
            self.editor_edited()

    def tag_references(self):
        self.description.tag_remove('reference', '1.0', 'end')
        for line_number, line in enumerate(self.description.get('1.0', 'end-1c').split('\n'), 1):
            for match in MARK_PATTERN.finditer(line):
                start = len(line[:match.start()].encode('utf-16-le')) // 2
                end = len(line[:match.end()].encode('utf-16-le')) // 2
                self.description.tag_add('reference', f'{line_number}.{start}', f'{line_number}.{end}')

    def locate_reference(self, event):
        index = self.description.index(f'@{event.x},{event.y}')
        row, column = map(int, index.split('.'))
        line = self.description.get(f'{row}.0', f'{row}.end')
        match = next((item for item in MARK_PATTERN.finditer(line)
                      if len(line[:item.start()].encode('utf-16-le')) // 2 <= column
                      < len(line[:item.end()].encode('utf-16-le')) // 2), None)
        if not match:
            return None
        token = match.group()
        number = int(match.group(1)) if match.group(1) else MARKS.index(token) + 1
        if self.current and self.attachment_view is self.board and self.board.highlight_reference(number):
            return 'break'
        if self.current and self.has_number(self.current.get('composition_marks', []), number):
            self.show_group_markup()
            self.board.highlight_reference(number)
        else:
            for attachment in self.current['files'] if self.current else []:
                if self.has_number(attachment['marks'], number):
                    self.select_file(attachment, switch_note=bool(self.note_attachment_id))
                    self.board.highlight_reference(number)
                    break
        return 'break'

    @staticmethod
    def has_number(marks, number):
        return any(mark.get('type') == 'number' and mark.get('number') == number for mark in marks)

    def insert_reference(self, number):
        if self.current and not self.current['archived']:
            text = reference(number) + ' '
            self.description.insert('insert', text)
            self.description.focus_set()

    def allocate_number(self):
        issue = self.current
        mark_sets = [issue.get('composition_marks', []), *(attachment['marks'] for attachment in issue['files'])]
        existing = max((mark['number'] for marks in mark_sets for mark in marks
                        if mark.get('type') == 'number'), default=0)
        number = max(existing + 1, issue.get('next_mark_number', 1))
        issue['next_mark_number'] = number + 1
        return number

    def refresh_files(self):
        for widget in self.file_buttons.winfo_children():
            widget.destroy()
        files = self.current['files'] if self.current else []
        if self.current and (self.group_active or (self.current.get('composition') or {}).get('items')):
            group_tab = text_action(self.file_buttons, '组图排布', self.show_composition,
                                    selected=self.group_active and not self.composition_markup)
            group_tab.pack(side='left', padx=(0, self.px(5)))
            group_tab.bind('<Button-3>', self.paste_menu)
            if (self.current.get('composition') or {}).get('items'):
                mark_tab = text_action(self.file_buttons, '整图标注', self.show_group_markup,
                                       selected=self.composition_markup)
                mark_tab.pack(side='left', padx=(0, self.px(5)))
                mark_tab.bind('<Button-3>', self.paste_menu)
        for attachment in files:
            prefix = '图  ' if attachment['kind'] == 'image' else '页  ' if attachment['kind'] == 'document' else '件  '
            name = attachment['name']
            selected = attachment is self.active_file
            chip = tk.Frame(self.file_buttons, bg=T.PAPER)
            chip.pack(side='left', padx=(0, self.px(5)))
            tab = text_action(chip, prefix + (name if len(name) <= 30 else name[:27] + '…'),
                              lambda item=attachment: self.select_file(item), selected=selected)
            tab.pack(side='left')
            tab.bind('<Button-3>', self.paste_menu, add='+')
            if not self.current['archived']:
                remove = text_action(chip, '×', lambda file_id=attachment['id']: self.remove_picture(file_id))
                remove.pack(side='left', padx=(0, self.px(2)))
        if not files and not self.group_active:
            label(self.file_buttons, '可右键粘贴多个文件', foreground=T.MUTED, size=9).pack(pady=self.px(4))

    def select_file(self, attachment, *, switch_note=True):
        if self.active_file is attachment:
            if switch_note:
                self.show_note_scope(attachment['id'])
            return
        self.group_active = False
        self.composition_markup = False
        self.active_file = attachment
        self.show_note_scope(attachment['id'] if switch_note else self.note_attachment_id)
        self.refresh_files()
        self.render_file()

    def render_file(self):
        if self.group_active and self.current:
            if self.composition_markup:
                try:
                    self.load_group_markup()
                except (OSError, ValueError) as error:
                    self.composition_markup = False
                    self.refresh_files()
                    self.set_status(f'无法打开整图标注：{error}')
                else:
                    self.show_attachment_view(self.board)
                    return
            self.group_board.load(self.current['id'], self.current.get('composition') or {},
                                  composition_images(self.store, self.current['files']), not self.current['archived'])
            layout = self.group_board.get_layout()
            if not self.current['archived'] and layout != self.current.get('composition'):
                self.composition_changed(layout)
            self.show_attachment_view(self.group_board)
            return

        attachment = self.active_file
        if attachment and attachment['kind'] == 'image':
            try:
                self.board.load(self.store.path_for(attachment), attachment['marks'], not self.current['archived'],
                                history_key=(self.current['id'], attachment['id']))
            except (OSError, ValueError) as error:
                self.board.load(None, editable=False)
                self.set_status(f'无法预览图片：{error}')
            else:
                self.show_attachment_view(self.board)
                return
        self.board.load(None)
        self.show_attachment_view(self.empty_canvas)
        self.empty_action.pack()
        if not attachment:
            self.empty_title.configure(text=tr('右键粘贴截图或文件'))
            self.empty_hint.configure(text=tr('也可以用右上角的「截图」直接框选屏幕。'))
            self.empty_action.configure(text=tr('添加截图或文件'), command=self.choose_files)
        elif attachment['kind'] == 'document':
            self.empty_title.configure(text=attachment['name'])
            hint = '浏览文档页面' if self.current['archived'] else '选择需要说明的页面，再转成图片画框。'
            self.empty_hint.configure(text=tr(hint))
            self.empty_action.configure(text=tr('按页预览' if self.current['archived'] else '预览并标注页'), command=self.preview_document)
        else:
            self.empty_title.configure(text=attachment['name'])
            text = '这张图片暂时无法预览，可保留为原始附件。' if attachment['kind'] == 'image' else '保存到问题的原始附件'
            self.empty_hint.configure(text=tr(text))
            self.empty_action.configure(text=tr('打开附件'), command=self.open_file)
        if self.compact:
            self.empty_hint.pack_forget()
            self.empty_action.pack_forget()

    def show_attachment_view(self, view):
        self.attachment_view = view
        for panel in (self.board, self.group_board, self.empty_canvas):
            if panel is not view:
                panel.pack_forget()
        view.pack(fill='both', expand=True)
        self.mount_editor_tools()

    def mount_editor_tools(self):
        boards = (self.board, self.group_board)
        if self.compact and self.attachment_view in boards:
            if not self.compact_operations.winfo_manager():
                self.compact_operations.pack(fill='x', before=self.workspace, padx=self.px(3), pady=(self.px(3), 0))
        else:
            self.compact_operations.pack_forget()
        for board in boards:
            host = self.compact_tool_host if self.compact and self.attachment_view is board else None
            board.set_compact(self.compact, toolbar_host=host)
        has_group = bool(self.current and (self.current.get('composition') or {}).get('items'))
        if self.compact and has_group and self.attachment_view is not self.group_board:
            self.compact_back.pack(side='left', fill='y')
        else:
            self.compact_back.pack_forget()

    def show_composition(self):
        if self.current is None:
            self.archives = False
            self.select_issue(self.new_batch_draft())
        if self.group_active and not self.composition_markup:
            return
        self.group_active = True
        self.composition_markup = False
        self.active_file = None
        self.show_note_scope(None)
        self.refresh_files()
        self.render_file()

    def show_group_markup(self):
        if not self.current or not (self.current.get('composition') or {}).get('items'):
            return
        self.group_active = self.composition_markup = True
        self.active_file = None
        self.show_note_scope(None)
        self.refresh_files()
        self.render_file()

    def load_group_markup(self):
        issue = self.current
        layout = issue['composition']
        images = composition_images(self.store, issue['files'])
        image_marks = {file_id: data[1] for file_id, data in images.items()}
        stats = {i: (stat.st_size, stat.st_mtime_ns) for i, (path, _) in images.items()
                 if (stat := path.stat())}
        snapshot = json.dumps([layout, image_marks, stats], sort_keys=True, ensure_ascii=False).encode('utf-8')
        digest = hashlib.sha256(snapshot).hexdigest()[:20]
        source = self.session_path / f'组图-{issue["id"]}-{digest}.png'
        if not source.is_file():
            pending = source.with_suffix('.pending')
            try:
                render_group(layout, images, pending, high_resolution=False)
                pending.replace(source)
            finally:
                pending.unlink(missing_ok=True)
        self.markup_frame = group_mark_frame(layout)
        marks = project_group_marks(issue.get('composition_marks', []), issue.get('composition_mark_frame'), self.markup_frame)
        self.board.load(source, marks, not issue['archived'], history_key=(issue['id'], 'composition'))

    def edit_group_image(self, file_id):
        if self.current:
            attachment = next((item for item in self.current['files'] if item['id'] == file_id), None)
            if attachment is not None:
                self.select_file(attachment)

    def composition_changed(self, layout):
        if (self.group_active and not self.composition_markup and self.current
                and self.group_board.key == self.current['id'] and not self.current['archived']):
            had_items = bool((self.current.get('composition') or {}).get('items'))
            reanchor_group_mosaics(self.current, layout)
            self.current['composition'] = layout
            if had_items != bool(layout.get('items')):
                self.refresh_files()
            self.editor_state.set(tr('草稿有修改'))
            self.refresh_clear_actions()
            self.schedule_save()

    def marks_changed(self, marks):
        if not self.current or self.current['archived']:
            return
        if self.group_active and not self.composition_markup:
            return
        if self.composition_markup:
            self.current['composition_marks'] = marks
            self.current['composition_mark_frame'] = self.markup_frame
        elif self.active_file:
            self.active_file['marks'] = marks
        else:
            return
        self.editor_state.set(tr('草稿有修改'))
        self.schedule_save()

    def refresh_clear_actions(self):
        issue = self.current
        editable = bool(issue and not issue['archived'])
        pictures = editable and bool(issue['files'] or (issue.get('composition') or {}).get('items'))
        words = editable and bool(self.note_target().get('description') or (not self.note_attachment_id and issue['title']))
        clearable = pictures or (editable and bool(issue['title'] or issue['description']))
        self.clear_pictures_button.configure(state='normal' if pictures else 'disabled')
        self.clear_text_button.configure(state='normal' if words else 'disabled')
        for control in (self.clear_group_button, self.compact_clear):
            control.configure(state='normal' if clearable else 'disabled')

    def remove_picture(self, attachment_id):
        self.sync_editor()
        issue = self.current
        if not issue or issue['archived']:
            return
        removed = next((item for item in issue['files'] if item['id'] == attachment_id), None)
        if removed is None:
            return
        if (has_mosaic(removed.get('marks')) and not masked_group(issue)
                and any(a['id'] == removed.get('document_id') or a['storage'] == removed.get('document_storage')
                        for a in issue['files'])
                and not any(a is not removed and a.get('document_id') == removed.get('document_id')
                            and has_mosaic(a.get('marks')) for a in issue['files'])
                and not messagebox.askyesno(tr('移除打码页'),
                                            tr('删除这张打码页并保存后，原文档可能重新出现在提交附件中。仍要删除吗？'),
                                            parent=self.root, default=messagebox.NO)):
            return
        remove_attachment(issue, attachment_id)
        self.store.schedule_attachment_cleanup((removed,))
        if self.group_active and not (issue.get('composition') or {}).get('items'):
            self.group_active = self.composition_markup = False
        if not self.group_active and (not self.active_file or self.active_file['id'] == attachment_id):
            self.active_file = next(iter(issue['files']), None)
        if self.note_attachment_id == attachment_id:
            self.note_attachment_id = self.active_file['id'] if self.active_file else None
            self.load_note()
        else:
            self.refresh_note_scope()
        self.editor_state.set(tr('草稿有修改'))
        self.refresh_files()
        self.render_file()
        self.refresh_clear_actions()
        self.render_queue()
        self.persist()

    def clear_pictures(self):
        self.clear_editor('pictures')

    def clear_text(self):
        self.clear_editor('text')

    def clear_all(self):
        self.clear_editor('all')

    def clear_editor(self, area):
        self.sync_editor()
        issue = self.current
        if not issue or issue['archived']:
            return
        self.dismiss_saved_notice()
        note_id = self.note_attachment_id
        if area in ('all', 'pictures'):
            self.board.forget_history(issue['id'])
            self.group_board.forget_history(issue['id'])
            self.store.schedule_attachment_cleanup(issue['files'])
        self.store.discard_draft(issue['id'])
        if area == 'all':
            draft = self.new_batch_draft()
            message = '已清空当前编辑区。'
        else:
            draft = self.store.detach_draft(issue)
            if area == 'pictures':
                clear_attachments(draft)
                message = '已清空当前图片和附件。'
            else:
                if note_id:
                    next(item for item in draft['files'] if item['id'] == note_id).pop('description', None)
                else:
                    draft['title'] = draft['description'] = ''
                message = '已清空当前文字。'
        self.select_issue(draft, remember=False)
        if area == 'text' and note_id:
            self.edit_group_image(note_id)
        self.set_status(message)
        self.persist()

    def save_keyboard(self, _event):
        if self.current and not self.current['archived']:
            self.save_issue()
            return 'break'
        return None

    def save_issue(self):
        self.sync_editor()
        issue = self.current
        if not issue or issue['archived']:
            return
        if not issue_has_content(issue):
            self.set_status('写一段说明或添加一个附件即可保存。')
            self.description.focus_set()
            return
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
            self.save_timer = None
        try:
            self.store.save_draft(issue)
        except (OSError, ValueError) as error:
            self.report_save_error(error)
            return
        self.clear_save_error()
        self.editor_state.set(tr('已保存'))
        self.render_queue()
        self.set_status('已保存到待提交。')
        if self.return_to_mini and self.root.state() in ('normal', 'zoomed'):
            self.show_mini()
        if not self.save_error:
            self.show_saved_notice()

    def queue_scroll(self, event):
        self.queue_canvas.yview_scroll(-(event.delta // 120), 'units')

    def render_queue(self):
        if not self.queue_rows.winfo_exists():
            return
        pending = self.pending()
        archived = self.archived_records()
        self.archive_selected_ids.intersection_update(issue['id'] for issue in archived)
        self.pending_tab.configure(text=tr('待提交 {count}').format(count=len(pending)))
        self.archive_tab.configure(text=tr('已归档 {count}').format(count=len(archived)))
        set_action_ink(self.pending_tab, T.INK if self.archives else T.FOCUS)
        set_action_ink(self.archive_tab, T.FOCUS if self.archives else T.INK)
        drafts = [] if self.archives else self.visible_queue_rows(self.new_draft_rows())
        listed = self.visible_queue_rows(archived if self.archives else pending)
        self.queue_view.render(drafts, listed, query=self.search_query.get())
        self.refresh_selection()

    def queue_thumbnail(self, issue):
        return self.queue_view.thumbnail(issue)

    def discard_queue_draft(self, issue):
        issue_id = issue['id']
        saved = self.store.saved_issue(issue_id)
        if saved and saved['archived']:
            return
        title = '放弃修改' if saved else '删除草稿'
        prompt = ('放弃「{name}」的未保存修改？已保存的版本会保留。' if saved else
                  '删除「{name}」的未保存草稿？')
        if not messagebox.askyesno(tr(title), tr(prompt).format(name=issue_title(issue)),
                                   default=messagebox.NO, parent=self.root):
            return
        self.stash_editor()
        try:
            removed, blocked = self.store.discard_drafts((issue_id,))
        except OSError as error:
            self.set_status(f'删除失败：{error}')
            return
        if removed:
            self.board.forget_history(issue_id)
            self.group_board.forget_history(issue_id)
        if self.current and self.current['id'] == issue_id:
            self.select_issue(saved or self.new_batch_draft(), remember=False)
        else:
            self.render_queue()
        if removed:
            self.set_status('已放弃修改。' if saved else '已删除草稿。')
        if blocked:
            self.set_status('草稿已清理，部分本地附件稍后重试清理。')

    def refresh_selection(self):
        move_checked = self.selected_archived() if self.archives else self.checked_pending()
        self.move_batch_button.configure(state='normal' if move_checked and len(self.batch_ids()) > 1 else 'disabled')
        if self.archives:
            self.preview_button.pack_forget()
            self.archive_selected_button.pack_forget()
            archived = self.visible_queue_rows(self.archived_records())
            archived_selected = self.selected_archived()
            self.all_var.set(bool(archived) and len(archived_selected) == len(archived))
            self.select_all.configure(state='normal' if archived else 'disabled')
            self.delete_archived_button.pack(side='right')
            self.delete_archived_button.configure(state='normal' if archived_selected else 'disabled')
            self.restore_button.pack(side='right')
            can_restore = archived_selected or (self.current and any(
                issue['id'] == self.current['id'] for issue in archived))
            self.restore_button.configure(state='normal' if can_restore else 'disabled')
            self.queue_view.set_status(tr('已选 {count} 条').format(count=len(archived_selected)) if archived_selected
                                           else tr('勾选要恢复或彻底删除的记录'))
        else:
            self.restore_button.pack_forget()
            self.delete_archived_button.pack_forget()
            selected = self.selected()
            pending = self.visible_queue_rows(self.pending())
            checked = self.checked_pending()
            self.preview_button.pack(side='right')
            self.archive_selected_button.pack(side='right', padx=(0, self.px(5)))
            self.archive_selected_button.configure(state='normal' if checked else 'disabled')
            self.all_var.set(bool(pending) and len(checked) == len(pending))
            self.select_all.configure(state='normal' if pending else 'disabled')
            self.preview_button.configure(text=tr('预览提交（{count} 条）').format(count=len(selected)) if selected else tr('预览提交'),
                                          state='normal' if selected else 'disabled')
            try:
                count = len(make_submission(selected, [], protection=self.queue_view.protection)[1])
            except ValueError:
                count = '—'
            prompt_count = len(self.batch_prompts)
            text = tr('已选 {count} 条 · {files} 个附件').format(count=len(checked), files=count) if checked else tr('勾选这次要一起提交的问题')
            self.queue_view.set_status(f'{text} · {tr("{count} 条整批提示词").format(count=prompt_count)}' if prompt_count else text)

    def checked_pending(self):
        return [issue for issue in self.visible_queue_rows(self.pending()) if issue['selected']]

    def archived_records(self):
        return [issue for issue in self.store.issues if issue['archived'] and self.in_active_batch(issue)]

    def selected_archived(self):
        return [issue for issue in self.visible_queue_rows(self.archived_records())
                if issue['id'] in self.archive_selected_ids]

    def set_selected(self, issue, selected):
        self.clear_retained_selection()
        if issue['archived']:
            if selected:
                self.archive_selected_ids.add(issue['id'])
            else:
                self.archive_selected_ids.discard(issue['id'])
        else:
            issue['selected'] = bool(selected)
            self.schedule_save()
        self.refresh_selection()

    def toggle_all(self):
        self.clear_retained_selection()
        checked = self.all_var.get()
        if self.archives:
            ids = {issue['id'] for issue in self.visible_queue_rows(self.archived_records())}
            if checked:
                self.archive_selected_ids.update(ids)
            else:
                self.archive_selected_ids.difference_update(ids)
        else:
            for issue in self.visible_queue_rows(self.pending()):
                issue['selected'] = checked
            self.schedule_save()
        self.render_queue()

    def change_queue(self, archives):
        if self.archives == archives:
            return
        if archives:
            self.close_preview()
        self.archives = archives
        records = self.archived_records() if archives else self.pending() + self.new_draft_rows()
        self.select_issue(next(iter(self.visible_queue_rows(records)), None))

    def restore_issue(self):
        checked = self.selected_archived()
        ids = [issue['id'] for issue in checked]
        if not ids and self.current and any(
                issue['id'] == self.current['id'] for issue in self.visible_queue_rows(self.archived_records())):
            ids = [self.current['id']]
        if not ids:
            return
        self.stash_editor()
        try:
            restored = self.store.restore_issues(ids)
        except OSError as error:
            self.set_status(tr('恢复失败：{error}').format(error=error))
            return
        if restored:
            self.archive_selected_ids.difference_update(ids)
            self.archives = False
            self.select_issue(restored[0], remember=False)
            self.set_status(tr('已恢复 {count} 条问题。').format(count=len(restored)))

    def archive_selected(self):
        self.archive(self.checked_pending(), clear_prompts=False)

    def permanently_delete_selected(self):
        checked = self.selected_archived()
        if not checked:
            return
        if not messagebox.askyesno(tr('确认彻底删除'),
                                   tr('彻底删除选中的 {count} 条归档记录？删除后无法恢复。').format(count=len(checked)),
                                   default=messagebox.NO, icon=messagebox.WARNING, parent=self.root):
            return
        ids = {issue['id'] for issue in checked}
        self.stash_editor()
        try:
            removed, blocked = self.store.delete_archived(ids, working=self.current)
        except OSError as error:
            self.set_status(tr('删除失败：{error}').format(error=error))
            return
        self.archive_selected_ids.difference_update(ids)
        for issue_id in ids:
            self.board.forget_history(issue_id)
            self.group_board.forget_history(issue_id)
        if self.current and self.current['id'] in ids:
            self.select_issue(next(iter(self.visible_queue_rows(self.archived_records())), None), remember=False)
        else:
            self.render_queue()
        if blocked:
            self.set_status(tr('已删除 {count} 条记录。暂时无法清理 {blocked} 个附件，稍后会重试。').format(count=removed, blocked=blocked))
        else:
            self.set_status(tr('已彻底删除 {count} 条归档记录。').format(count=removed))

    def new_blank(self):
        self.show_main()
        self.add_attachments((), new=True, open_documents=False)
        self.title.focus_set()

    def choose_files(self):
        paths = filedialog.askopenfilenames(parent=self.root, title=tr('添加截图或文件'))
        if paths:
            self.import_paths(paths)

    def reusable_attachments(self):
        records = [*self.store.drafts.values(), *self.store.issues]
        if self.current:
            records.insert(0, self.current)
        protected = Protection(records)
        choices = []
        for issue in records:
            files = issue['files']
            if masked_group(issue):
                # The picker represents a protected composition once, never by one of its raw tiles.
                if (issue.get('composition') or {}).get('items'):
                    tile = next((f for f in files if f['kind'] == 'image'), None)
                    if tile:
                        choices.append((issue, tile))
                continue
            for item in files:
                if has_mosaic(item.get('marks')) or not protected.protected(item, files):
                    choices.append((issue, item))
        return choices

    def choose_reusable_attachments(self):
        choices = self.reusable_attachments()
        if choices:
            ReuseAttachmentPicker(self, choices)
        else:
            messagebox.showinfo(tr('复用附件'), tr('没有可复用的本地附件。'), parent=self.root)

    def reuse_selected_attachments(self, selections, *, new, parent):
        current_items = self.current['files'] if not new and self.current and not self.current['archived'] else ()
        reused, created = [], []
        protected = Protection.workspace(self.store, self.current)
        try:
            for source, item in selections:
                parent_doc = next((f for f in source['files'] if f['id'] == item.get('document_id')), None)
                page_only = parent_doc and protected.protected(parent_doc, source['files'])
                if masked_group(source) or has_mosaic(item.get('marks')) or page_only:
                    # Materialize the displayed result into a new asset. Do not carry the raw
                    # parent, a reversible layer, or a reference to the original document.
                    if masked_group(source):
                        _, entries = make_submission([source], (), protection=protected)
                        entry = entries[0]
                    else:
                        entry = {'attachment': item, 'siblings': source['files'], 'name': 'page.png', 'rendered': True}
                        protected.check_entries([entry])
                    with tempfile.TemporaryDirectory(dir=self.session_path) as folder:
                        rendered, = stage_submission(self.store, [entry], folder, flatten)
                        name = tr('打码整图副本') if masked_group(source) else tr('打码副本')
                        if page_only and not (masked_group(source) or has_mosaic(item.get('marks'))):
                            name = Path(item['name']).stem
                        fresh = self.store.add_path(rendered, display_name=name + '.png')
                        if page_only and not (masked_group(source) or has_mosaic(item.get('marks'))):
                            fresh.update(document_storage=parent_doc['storage'], page=item['page'])
                            if parent_doc.get('sha256'):
                                fresh['document_sha256'] = parent_doc['sha256']
                    created.append(fresh)
                    reused.append(fresh)
                else:
                    if protected.protected(item, source['files']):
                        raise OSError(tr('请改为复用打码副本。'))
                    reused.extend(self.store.reuse_attachments([(source, item)], destination=[*current_items, *reused]))
        except (OSError, RuntimeError, ValueError) as error:
            self.store.schedule_attachment_cleanup(created)
            messagebox.showerror(tr('无法复用附件'), str(error), parent=parent)
            return False
        if reused:
            return self.add_attachments(reused, new=new, open_documents=False)
        self.set_status('选中的附件已经在当前问题中。')
        return False

    def import_paths(self, paths, *, new=False):
        attachments = []
        failures = []
        for path in paths:
            try:
                attachments.append(self.store.add_path(path))
            except OSError:
                failures.append(Path(path).name)
        if attachments:
            self.add_attachments(attachments, new=new)
        if failures:
            self.invalidate_import_preview()
            self.set_status(f'未能添加：{", ".join(failures)}')
            if not attachments and self.mini and self.mini.state() != 'withdrawn':
                messagebox.showwarning(tr('未能粘贴文件'), tr('未能添加：' + '、'.join(failures)), parent=self.mini)

    def add_attachments(self, attachments, *, new=False, open_documents=True):
        attachments = list(attachments)
        if new or not self.current or self.current['archived']:
            self.archives = False
            self.select_issue(self.new_batch_draft(attachments))
            self.queue_canvas.yview_moveto(0)
        else:
            self.sync_editor()
            self.current['files'].extend(attachments)
            self.store.bind_page_sources(self.current['files'])
            if attachments:
                self.group_active = False
                self.composition_markup = False
                self.active_file = attachments[0]
                self.show_note_scope(None)
            self.refresh_files()
            self.render_file()
            self.render_queue()
        if (any(item['kind'] == 'image' for item in attachments)
                and sum(item['kind'] == 'image' for item in self.current['files']) > 1):
            self.show_composition()
        self.refresh_clear_actions()
        if not self.persist():
            return False
        if attachments:
            self.set_status(f'已添加 {len(attachments)} 个附件。')
        if open_documents and self.active_file and self.active_file['kind'] == 'document':
            intended = self.active_file['id']
            self.root.after_idle(lambda: self.preview_document()
                                 if self.active_file and self.active_file['id'] == intended else None)
        return True

    def paste_menu(self, event):
        menu = tk.Menu(event.widget, tearoff=False)
        if self.current and not self.current['archived'] and not self.archives:
            menu.add_command(label=tr('粘贴到当前问题'), command=lambda: self.paste(False))
            menu.add_command(label=tr('截图添加到当前问题'), command=lambda: self.capture(append=True))
        else:
            menu.add_command(label=tr('截图'), accelerator='F1', command=self.capture)
        menu.add_command(label=tr('粘贴并新建问题'), command=lambda: self.paste(True))
        menu.add_command(label=tr('从剪贴板贴图'), accelerator='F3', command=self.pin_clipboard)
        menu.add_separator()
        menu.add_command(label=tr('从电脑选择附件…'), command=self.choose_files)
        menu.add_command(label=tr('复用已有附件…'), command=self.choose_reusable_attachments)
        menu.add_command(label=tr('打开组图画布'), command=self.show_composition)
        if self.current and (self.current.get('composition') or {}).get('items'):
            menu.add_command(label=tr('整图标注'), command=self.show_group_markup)
        has_group = self.group_active and bool((self.current.get('composition') or {}).get('items'))
        if has_group or (self.active_file and self.active_file['kind'] == 'image'):
            menu.add_separator()
            menu.add_command(label=tr('复制组图' if has_group else '复制标注图'), command=self.copy_current_image)
            menu.add_command(label=tr('另存组图…' if has_group else '另存标注图…'), command=self.save_current_image)
        self.add_compact_actions(menu)
        return self.show_context_menu(menu, event)

    def description_menu(self, event):
        menu = tk.Menu(event.widget, tearoff=False)
        menu.add_command(label=tr('复制'), command=lambda: self.description.event_generate('<<Copy>>'))
        if self.current and not self.current['archived']:
            menu.add_command(label=tr('插入编号列表'), accelerator='Ctrl+Shift+L', command=self.insert_numbered_item)
            menu.add_command(label=tr('粘贴文字'), command=lambda: self.description.event_generate('<<Paste>>'))
            menu.add_command(label=tr('粘贴图片或文件'), command=self.paste)
        self.add_compact_actions(menu)
        return self.show_context_menu(menu, event)

    def add_compact_actions(self, menu):
        if self.compact:
            menu.add_separator()
            if self.current and not self.current['archived']:
                menu.add_command(label=tr('保存问题'), accelerator='Ctrl+S', command=self.save_issue)
                menu.add_command(label=tr('清空图和文字'), command=self.clear_all)
            menu.add_command(label=self.pin_text(), command=self.toggle_pin)
            menu.add_command(label=tr('操作台'), accelerator='F8', command=self.show_main)

    @staticmethod
    def show_context_menu(menu, event):
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def paste_keyboard(self, event):
        if event.widget.winfo_class() in {'Entry', 'TEntry', 'Text', 'Spinbox', 'TSpinbox', 'TCombobox'}:
            return None
        self.paste(False)
        return 'break'

    def paste_into_editor(self, _event):
        if ctypes.windll.user32.IsClipboardFormatAvailable(13) or not clipboard_has_media():
            return None
        self.paste(False)
        return 'break'

    def insert_numbered_item(self, _event=None):
        editor = self.description
        if editor.cget('state') != 'normal':
            return 'break'
        line = int(editor.index('insert').split('.')[0])
        start = f'{line}.0'
        if not NUMBERED_LINE.fullmatch(editor.get(start, f'{line}.end')):
            prior = NUMBERED_LINE.fullmatch(editor.get(f'{line - 1}.0', f'{line - 1}.end')) if line > 1 else None
            prefix = f'{prior[1]}{int(prior[2]) + 1}. ' if prior else '1. '
            editor.insert(start, prefix)
            if editor.compare('insert', '<', f'{start}+{len(prefix)}c'):
                editor.mark_set('insert', f'{start}+{len(prefix)}c')
        editor.focus_set()
        return 'break'

    def continue_numbered_item(self, _event):
        editor = self.description
        if (editor.cget('state') != 'normal' or editor.tag_ranges('sel')
                or not editor.compare('insert', '==', 'insert lineend')):
            return None
        start = editor.index('insert linestart')
        match = NUMBERED_LINE.fullmatch(editor.get(start, 'insert'))
        if match is None:
            return None
        indent, number, body = match.groups()
        if body.strip():
            editor.insert('insert', f'\n{indent}{int(number) + 1}. ')
        else:
            editor.delete(start, 'insert')
        editor.see('insert')
        return 'break'

    def paste(self, new=False, from_mini=False):
        parent = self.mini if from_mini and self.mini else self.root
        try:
            content = ImageGrab.grabclipboard()
        except OSError as error:
            messagebox.showinfo(tr('无法读取剪贴板'), str(error), parent=parent)
            return
        if isinstance(content, Image.Image):
            try:
                attachment = self.store.add_image(content)
            except OSError as error:
                self.invalidate_import_preview()
                messagebox.showerror(tr('截图保存失败'), str(error), parent=parent)
                return
            finally:
                content.close()
            if from_mini:
                self.open_compact(return_to_mini=True)
            self.add_attachments([attachment], new=new or from_mini)
        elif isinstance(content, list) and content:
            if from_mini:
                self.open_compact(return_to_mini=True)
            self.import_paths(content, new=new or from_mini)
        else:
            messagebox.showinfo(tr('剪贴板里没有图片或文件'), tr('先复制图片，或在文件资源管理器中复制文件，再回来粘贴。'), parent=parent)

    def pin_clipboard(self):
        parent = self.mini if self.mini and self.mini.state() == 'normal' else self.root
        try:
            content = ImageGrab.grabclipboard()
            if isinstance(content, Image.Image):
                with content:
                    PinnedImage(self.root, content)
                return
            if isinstance(content, list):
                for path in content:
                    try:
                        with Image.open(path) as image:
                            PinnedImage(self.root, ImageOps.exif_transpose(image))
                    except (OSError, ValueError):
                        continue
                    return
        except (OSError, tk.TclError) as error:
            messagebox.showinfo(tr('无法贴图'), str(error), parent=parent)
            return
        messagebox.showinfo(tr('剪贴板里没有图片'), tr('先复制一张截图或图片文件，再贴到桌面。'), parent=parent)

    def preview_document(self):
        issue = self.current
        document = self.active_file
        if not issue or not document or document['kind'] != 'document':
            return

        def create_page_image(path, number):
            if self.current and self.current['id'] == issue['id']:
                working = self.current
            else:
                record = self.store.saved_issue(issue['id']) or self.store.drafts.get(issue['id'])
                if not record:
                    self.set_status('该编辑区已清空。可以重新添加文档再标注。')
                    return
                working = self.store.working_copy(record)
            if working['archived']:
                self.set_status('要给已归档的文档加标注，请先恢复到待提交。')
                return
            if not any(file['id'] == document['id'] for file in working['files']):
                self.set_status('这份原始文档已从当前编辑区移除。')
                return
            page = next((file for file in working['files'] if file.get('document_id') == document['id'] and file.get('page') == number), None)
            if page is None:
                try:
                    name = f'{Path(document["name"]).stem}-第{number}页.png'
                    page = self.store.add_path(path, display_name=name, document_id=document['id'], page=number,
                                               document_storage=document['storage'],
                                               document_sha256=document.get('sha256'))
                except OSError as error:
                    messagebox.showerror(tr('无法添加页面'), str(error), parent=self.root)
                    return
                working['files'].append(page)
            if working is not self.current:
                self.store.stage_draft(working)
                if not self.in_active_batch(working):
                    if self.persist():
                        self.set_status('已将页面加入原收集批次。')
                    return
                self.archives = False
                self.select_issue(working)
            self.select_file(next(file for file in self.current['files'] if file['id'] == page['id']))
            self.refresh_clear_actions()
            self.render_queue()
            if not self.persist():
                return
            self.set_status(f'已打开《{document["name"]}》第 {number} 页，可以在图上标注。')

        try:
            open_document_preview(self.root, self.store.path_for(document), document['name'],
                                  self.session_path / '文档预览', create_page_image if not issue['archived'] else None)
        except (OSError, ValueError) as error:
            messagebox.showerror(tr('文档预览失败'), str(error), parent=self.root)

    def open_file(self):
        try:
            os.startfile(self.store.path_for(self.active_file))
        except OSError as error:
            messagebox.showerror(tr('无法打开附件'), str(error), parent=self.root)

    def copy_current_image(self):
        try:
            with BytesIO() as buffer:
                self.render_current_image(buffer)
                buffer.seek(0)
                with Image.open(buffer) as marked:
                    copy_image(self.root, marked)
        except (OSError, ValueError, tk.TclError) as error:
            messagebox.showerror(tr('无法复制标注图'), str(error), parent=self.root)
        else:
            self.set_status('已将标注图复制到剪贴板。')

    def save_current_image(self):
        name = (composition_title(self.current['composition']) if self.group_active
                else Path(self.active_file['name']).stem + '-标注') + '.png'
        target = filedialog.asksaveasfilename(parent=self.root, title=tr('另存标注图'), defaultextension='.png',
                                              filetypes=[('PNG 图片', '*.png')], initialfile=name)
        if not target:
            return
        try:
            self.render_current_image(target)
        except (OSError, ValueError) as error:
            messagebox.showerror(tr('无法另存标注图'), str(error), parent=self.root)
        else:
            self.set_status('标注图已保存。')

    def render_current_image(self, output):
        protection = Protection.workspace(self.store, self.current)
        if self.group_active:
            protection.check_entries([{'composition': self.current['composition'], 'files': self.current['files'],
                                       'marks': self.current.get('composition_marks'),
                                       'mark_frame': self.current.get('composition_mark_frame')}])
            return render_group(self.current['composition'], composition_images(self.store, self.current['files']), output,
                                marks=self.current.get('composition_marks'), mark_frame=self.current.get('composition_mark_frame'))
        file = self.active_file
        if masked_group(self.current):
            raise ValueError(tr('整图已打码，请从组图复制或另存。'))
        protection.check_entries([{'attachment': file, 'siblings': self.current['files']}])
        return flatten(self.store.path_for(file), file['marks'], output)

    def apply_prompt(self, body, scope):
        if scope == 'batch':
            prompts = self.batch_prompts
            if body not in prompts:
                prompts.append(body)
            if not self.persist():
                self.refresh_selection()
                return False
            self.refresh_selection()
            self.set_status('整批提示词已加入提交正文开头。')
            return True
        if not self.current or self.current['archived']:
            self.archives = False
            self.select_issue(self.new_batch_draft())
        current_text = self.description.get('1.0', 'end-1c').strip()
        self.description.insert('end-1c', ('\n\n' if current_text else '') + body)
        self.description.focus_set()
        self.editor_edited()
        if not self.persist():
            return False
        self.set_status('已把提示词插入当前问题的说明。')
        return True

    def stored_geometry(self, key):
        value = self.store.state.get(key)
        return value if isinstance(value, str) and GEOMETRY_PATTERN.fullmatch(value) else None

    def is_narrow_window(self, width, height):
        left, top, right, bottom = work_area()
        return (width < min(self.px(875), right - left - self.px(48)) or
                height < min(self.px(440), bottom - top - self.px(50)))

    def place_main(self):
        left, top, right, bottom = work_area()
        width = min(self.px(1280), right - left - self.px(48))
        height = min(self.px(765), bottom - top - self.px(50))
        self.root.minsize(min(width, self.px(390)), min(height, self.px(230)))
        x = left + (right - left - width) // 2
        y = top + (bottom - top - height) // 2
        self.root.geometry(self.expanded_geometry or f'{width}x{height}+{max(0, x)}+{max(0, y)}')

    def remember_window_geometry(self):
        if self.root.state() != 'normal':
            return
        geometry = self.root.geometry()
        key = 'compact_geometry' if self.compact else 'expanded_geometry'
        if GEOMETRY_PATTERN.fullmatch(geometry) and geometry != getattr(self, key):
            setattr(self, key, geometry)
            self.store.state[key] = geometry
            self.schedule_save()

    def show_main(self, *, resume_compact=False):
        was_hidden = self.root.state() not in ('normal', 'zoomed')
        was_compact = self.compact
        if self.mini:
            self.mini.withdraw()
        if not resume_compact:
            self.return_to_mini = False
            if was_compact:
                self.remember_window_geometry()
                self.compact_locked = False
                self.set_compact(False)
            if was_hidden or was_compact:
                self.place_main()
        self.store.state['mode'] = 'compact' if self.compact else 'full'
        self.schedule_save()
        self.root.deiconify()
        self.root.attributes('-topmost', self.pin)
        self.root.lift()
        apply_window_chrome(self.root)
        self.refresh_caption_pin()

    def apply_workspace_layout(self, _event=None):
        width, height = self.workspace.winfo_width(), self.workspace.winfo_height()
        gap = self.px(8)
        if min(width, height) <= gap:
            return
        cuts = self.split_positions(width, height, gap)
        top = cuts['top']
        if self.compact:
            self.attachment_panel.place(x=0, y=0, width=top, height=height)
            self.editor_panel.place(x=top + gap, y=0, width=width - top - gap, height=height)
            self.dividers['top'].place(x=top, y=0, width=gap, height=height)
            for widget in (self.queue_panel, self.helper_panel, self.dividers['bottom'],
                           self.dividers['left'], self.dividers['right']):
                widget.place_forget()
            return

        bottom, left, right = (cuts[side] for side in ('bottom', 'left', 'right'))
        self.attachment_panel.place(x=0, y=0, width=top, height=left)
        self.editor_panel.place(x=top + gap, y=0, width=width - top - gap, height=right)
        self.queue_panel.place(x=0, y=left + gap, width=bottom, height=height - left - gap)
        self.helper_panel.place(x=bottom + gap, y=right + gap, width=width - bottom - gap,
                                height=height - right - gap)
        lower = max(left, right) + gap
        outer = max(top, bottom) + gap
        self.dividers['top'].place(x=top, y=0, width=gap, height=min(left, right))
        self.dividers['bottom'].place(x=bottom, y=lower, width=gap, height=height - lower)
        self.dividers['left'].place(x=0, y=left, width=min(top, bottom), height=gap)
        self.dividers['right'].place(x=outer, y=right, width=width - outer, height=gap)

    def build_divider(self, side):
        changes_width = side in ('top', 'bottom')
        divider = tk.Frame(self.workspace, bg=T.BORDER, takefocus=True, highlightthickness=1,
                           highlightbackground=T.BORDER, highlightcolor=T.FOCUS,
                           cursor='sb_h_double_arrow' if changes_width else 'sb_v_double_arrow')
        divider.bind('<ButtonPress-1>', lambda _event: divider.focus_set())
        divider.bind('<B1-Motion>', lambda event: self.drag_divider(side, event))
        divider.bind('<ButtonRelease-1>', lambda _event: self.schedule_save())
        keys = ('Left', 'Right') if changes_width else ('Up', 'Down')
        for key, direction in zip(keys, (-1, 1)):
            divider.bind(f'<{key}>', lambda _event, amount=direction: self.nudge_divider(side, amount))
        divider.bind('<Enter>', lambda _event: divider.configure(bg=T.SCROLL_THUMB))
        divider.bind('<Leave>', lambda _event: divider.configure(bg=T.BORDER))
        return divider

    def split_key(self, side):
        return 'compact_width_split' if self.compact and side == 'top' else f'workbench_{side}_split'

    def split_ratio(self, side):
        if self.compact and side == 'top':
            fallback = .55
        else:
            old_key, default = ('workbench_width_split', .62) if side in ('top', 'bottom') else ('workbench_height_split', .68)
            fallback = self.store.state.get(old_key, default)
            if not isinstance(fallback, (int, float)) or not .15 <= fallback <= .85:
                fallback = default
        ratio = self.store.state.get(self.split_key(side), fallback)
        return ratio if isinstance(ratio, (int, float)) and .15 <= ratio <= .85 else fallback

    def split_limits(self, side, space):
        if self.compact:
            first, second = 102, 102
        else:
            if side == 'bottom':
                start = min(self.px(440), max(space * .5, space - self.px(240)))
                return start, max(start, min(.85 * space, space - self.px(240)))
            if side == 'left':
                end = max(.45 * space, min(.85 * space, space - self.px(183)))
                return min(end, max(.15 * space, self.px(220))), end
            first, second = (275, 240) if side == 'top' else (220, 125)
        return min(.49 * space, max(.15 * space, self.px(first))), max(.51 * space, min(.85 * space, space - self.px(second)))

    def split_positions(self, width, height, gap):
        cuts = {}
        for side in self.dividers:
            space = (width if side in ('top', 'bottom') else height) - gap
            minimum, maximum = self.split_limits(side, space)
            cuts[side] = round(max(minimum, min(maximum, self.split_ratio(side) * space)))
        # Rectangular panes can meet in a stagger but their opposite corners must not intersect.
        if cuts['top'] + gap < cuts['bottom'] and cuts['left'] + gap < cuts['right']:
            cuts['right'] = cuts['left'] + gap
        elif cuts['bottom'] + gap < cuts['top'] and cuts['right'] + gap < cuts['left']:
            cuts['right'] = cuts['left'] - gap
        return cuts

    def change_split(self, side, coordinate):
        width, height = self.workspace.winfo_width(), self.workspace.winfo_height()
        gap = self.px(8)
        if min(width, height) <= gap:
            return
        space = (width if side in ('top', 'bottom') else height) - gap
        minimum, maximum = self.split_limits(side, space)
        if not self.compact:
            cuts = self.split_positions(width, height, gap)
            parallel, across_first, across_second = {
                'top': ('bottom', 'left', 'right'), 'bottom': ('top', 'right', 'left'),
                'left': ('right', 'top', 'bottom'), 'right': ('left', 'bottom', 'top'),
            }[side]
            if cuts[across_first] + gap < cuts[across_second]:
                minimum = max(minimum, cuts[parallel] - gap)
            elif cuts[across_second] + gap < cuts[across_first]:
                maximum = min(maximum, cuts[parallel] + gap)
        self.store.state[self.split_key(side)] = max(minimum, min(maximum, coordinate - gap / 2)) / space
        self.apply_workspace_layout()

    def drag_divider(self, side, event):
        area = self.workspace
        offset = event.x_root - area.winfo_rootx() if side in ('top', 'bottom') else event.y_root - area.winfo_rooty()
        self.change_split(side, offset)

    def nudge_divider(self, side, direction):
        area = self.workspace
        gap = self.px(8)
        cuts = self.split_positions(area.winfo_width(), area.winfo_height(), gap)
        self.change_split(side, cuts[side] + gap / 2 + self.px(14) * direction)
        self.schedule_save()
        return 'break'

    def on_window_size(self, event):
        if event.widget is not self.root:
            return
        if self.size_timer is not None:
            self.root.after_cancel(self.size_timer)
        self.size_timer = self.root.after(65, self.update_compact_for_window)

    def update_compact_for_window(self):
        self.size_timer = None
        if self.root.state() not in ('normal', 'zoomed'):
            self.refresh_caption_pin()
            return
        narrow = self.is_narrow_window(self.root.winfo_width(), self.root.winfo_height())
        compact = self.compact_locked or narrow
        self.set_compact(compact)
        self.remember_window_geometry()
        mode = 'compact' if compact else 'full'
        if self.store.state.get('mode') != mode:
            self.store.state['mode'] = mode
            self.schedule_save()
        self.refresh_caption_pin()

    def open_compact(self, *, return_to_mini=False):
        if self.root.state() == 'zoomed':
            self.root.state('normal')
        self.remember_window_geometry()
        self.return_to_mini = return_to_mini
        self.compact_locked = True
        self.set_compact(True)
        if self.compact_geometry:
            self.root.geometry(self.compact_geometry)
        else:
            left, top, right, bottom = work_area()
            width, height = min(self.px(590), right - left - 28), min(self.px(315), bottom - top - 32)
            x, y = (left + right - width) // 2, (top + bottom - height) // 2
            self.root.geometry(f'{width}x{height}+{max(0, x)}+{max(0, y)}')
        self.show_main(resume_compact=True)

    def toggle_compact(self, _event=None):
        if self.root.state() == 'zoomed':
            self.root.state('normal')
        if self.compact:
            self.show_main()
        else:
            self.open_compact()
        return 'break'

    def set_compact(self, compact):
        if compact == self.compact:
            return
        self.compact = compact
        if compact:
            for widget in (self.header_bar, self.status_bar, self.attachment_header, self.attachment_footer,
                           self.editor_header, self.editor_fields, self.editor_hint, self.editor_footer,
                           self.empty_hint, self.empty_action):
                widget.pack_forget()
            self.compact_footer.pack(side='bottom', fill='x', before=self.workspace, padx=self.px(3), pady=(0, self.px(3)))
        else:
            self.compact_operations.pack_forget()
            self.compact_footer.pack_forget()
            self.status_bar.pack(side='bottom', fill='x', before=self.workspace, padx=self.px(14), pady=(0, self.px(5)))
            self.attachment_header.pack(fill='x', before=self.attachment_body)
            self.attachment_footer.pack(side='bottom', fill='x', before=self.attachment_body)
            self.editor_header.pack(fill='x', before=self.editor_body)
            self.editor_footer.pack(side='bottom', fill='x', before=self.editor_body)
            self.editor_fields.pack(fill='x', before=self.description)
            self.editor_hint.pack(anchor='w', side='bottom', before=self.description, pady=(self.px(7), 0))
            self.empty_hint.pack(before=self.empty_action if self.empty_action.winfo_manager() else None,
                                 pady=(0, self.px(8)))
            self.empty_action.pack()
        self.workspace.pack_configure(padx=self.px(3 if compact else 10), pady=self.px(3 if compact else 10))
        self.editor_body.pack_configure(padx=0 if compact else self.px(14), pady=0 if compact else self.px(12))
        self.apply_workspace_layout()
        self.mount_note_scope()
        self.mount_editor_tools()
        self.refresh_caption_pin()

    def pin_text(self):
        return tr('取消置顶' if self.pin else '锁定置顶')

    def refresh_caption_pin(self):
        visible = self.root.state() in ('normal', 'zoomed')
        pin_shown = self.caption_pin.update(visible, self.pin, show_actions=not self.compact)
        fallback = visible and not self.compact and not self.caption_pin.actions_shown
        if fallback and not self.header_actions.winfo_manager():
            self.header_actions.pack(fill='x', before=self.workspace)
        elif not fallback:
            self.header_actions.pack_forget()
        if fallback and not pin_shown:
            if not self.pin_button.winfo_manager():
                self.pin_button.pack(side='right', fill='y')
        else:
            self.pin_button.pack_forget()

    def toggle_pin(self):
        self.pin = not self.pin
        self.store.state['pin'] = self.pin
        self.pin_button.configure(text=self.pin_text(), image=self.fallback_pin_images[self.pin])
        self.root.attributes('-topmost', self.pin)
        if self.mini:
            self.mini_pin.configure(text=self.pin_text(), image=self.mini_pin_images[self.pin])
            self.mini.attributes('-topmost', self.pin)
        if self.preview and self.preview.winfo_exists():
            self.preview.attributes('-topmost', self.pin)
        self.refresh_caption_pin()
        self.schedule_save()

    def on_unmap(self, event):
        if event.widget is not self.root:
            return
        self.refresh_caption_pin()
        if self.root.state() == 'iconic' and not self.capturing:
            self.root.after_idle(lambda: self.show_mini() if self.root.state() == 'iconic' else None)

    def build_mini(self):
        mini = tk.Toplevel(self.root)
        mini.withdraw()
        mini.title(tr('问题收集台 · 小窗'))
        mini.protocol('WM_DELETE_WINDOW', self.close)
        mini.overrideredirect(True)
        mini.configure(bg=T.HEADER)
        mini.bind('<Control-v>', lambda _event: self.paste(True, True))
        mini.bind('<Control-Alt-s>', lambda _event: self.capture(from_mini=True))
        mini.bind('<F1>', lambda _event: self.capture(from_mini=True))
        mini.bind('<F3>', lambda _event: self.pin_clipboard())
        paper = tk.Frame(mini, bg=T.HEADER, padx=self.px(4), pady=self.px(4))
        paper.pack(fill='both', expand=True)
        handle = label(paper, '⠿', foreground=T.HEADER_MUTED, background=T.HEADER, size=14, cursor='fleur')
        handle.pack(side='left', padx=(self.px(3), self.px(4)))
        handle.bind('<ButtonPress-1>', self.start_mini_drag)
        handle.bind('<B1-Motion>', self.move_mini)
        handle.bind('<ButtonRelease-1>', self.end_mini_drag)
        text_action(paper, '截图', lambda: self.capture(from_mini=True)).pack(side='left', fill='y')
        self.mini_capture_options = text_action(paper, '▾', self.show_mini_capture_menu)
        self.mini_capture_options.pack(side='left', fill='y')
        self.mini_compact = text_action(paper, '紧凑', self.open_compact)
        self.mini_compact.pack(side='left', fill='y')
        self.mini_workbench = text_action(paper, '操作台', self.show_main)
        self.mini_workbench.pack(side='left', fill='y')
        self.mini_pin_images = {pinned: mini_pin_icon(self.px(17), pinned, mini) for pinned in (False, True)}
        self.mini_pin = text_action(paper, self.pin_text(), self.toggle_pin,
                                    image=self.mini_pin_images[self.pin], compound='none')
        self.mini_pin.pack(side='left', fill='y')
        text_action(paper, '×', self.close).pack(side='left', fill='y')
        for region in (mini, paper, handle):
            region.bind('<Button-3>', self.mini_menu)
        self.mini_capture_choices = tk.Menu(mini, tearoff=False)
        self.mini = mini

    def add_mini_capture_entries(self, menu):
        self.sync_editor()
        can_append = self.current and not self.current['archived'] and issue_has_content(self.current)
        menu.add_command(label=tr('截图并新建问题'), command=lambda: self.capture(from_mini=True))
        menu.add_command(label=tr('截图追加到当前组'), command=lambda: self.capture(from_mini=True, append=True),
                         state='normal' if can_append else 'disabled')

    def show_mini_capture_menu(self):
        menu = self.mini_capture_choices
        menu.delete(0, 'end')
        self.add_mini_capture_entries(menu)
        control = self.mini_capture_options
        try:
            menu.tk_popup(control.winfo_rootx(), control.winfo_rooty() + control.winfo_height())
        finally:
            menu.grab_release()

    def mini_menu(self, event):
        menu = tk.Menu(self.mini, tearoff=False)
        menu.add_command(label=tr('粘贴图片或文件'), command=lambda: self.paste(True, True))
        menu.add_command(label=tr('从剪贴板贴图'), accelerator='F3', command=self.pin_clipboard)
        self.add_mini_capture_entries(menu)
        menu.add_command(label=tr('紧凑'), command=self.open_compact)
        menu.add_command(label=tr('操作台'), command=self.show_main)
        if self.current and not self.current['archived'] and issue_has_content(self.current):
            menu.add_command(label=tr('清空当前编辑区'), command=self.clear_all)
        menu.add_separator()
        self.add_help_entries(menu)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return 'break'

    def show_mini(self):
        if not self.mini:
            self.build_mini()
        self.remember_window_geometry()
        self.return_to_mini = False
        self.root.withdraw()
        self.mini.attributes('-topmost', self.pin)
        self.mini.update_idletasks()
        self.mini.deiconify()
        self.mini.update_idletasks()
        left, top, right, bottom = work_area()
        width, height = self.mini.winfo_width(), self.mini.winfo_height()
        x, y = self.store.state.get('mini_pos', (right - width - self.px(18), bottom - height - self.px(18)))
        # Keep the handle visible after display scaling or screen layout changes.
        if not (self.mini.winfo_vrootx() - self.px(55) <= x <= right - self.px(35) and top <= y <= bottom - self.px(22)):
            x, y = right - width - self.px(18), bottom - height - self.px(18)
        move_window(self.mini, x, y)
        self.store.state['mode'] = 'mini'
        self.persist()

    def start_mini_drag(self, event):
        self.mini_drag = event.x_root - self.mini.winfo_rootx(), event.y_root - self.mini.winfo_rooty()

    def move_mini(self, event):
        if self.mini_drag:
            dx, dy = self.mini_drag
            move_window(self.mini, event.x_root - dx, event.y_root - dy)

    def end_mini_drag(self, _event):
        self.mini_drag = None
        self.store.state['mini_pos'] = [self.mini.winfo_rootx(), self.mini.winfo_rooty()]
        self.schedule_save()

    def capture(self, from_mini=False, *, append=False):
        if self.capturing:
            return
        self.capturing = True
        compact = self.compact and not from_mini
        marked_frame = None
        selected_marks = []
        self.root.withdraw()
        if self.mini:
            self.mini.withdraw()

        def reset():
            if self.selection:
                self.selection.dispose()
            self.selection = None
            self.capturing = False

        def go_back():
            reset()
            if from_mini:
                self.show_mini()
                return self.mini
            self.show_main(resume_compact=compact)
            return self.root

        def restore(result=None, marks=None):
            if result is None:
                go_back()
                return
            reset()
            try:
                attachment = self.store.add_image(result)
                if marks:
                    attachment['marks'] = marks
            except OSError as error:
                parent = go_back()
                messagebox.showerror(tr('截图保存失败'), str(error), parent=parent)
            else:
                if from_mini:
                    self.open_compact(return_to_mini=True)
                else:
                    self.show_main(resume_compact=compact)
                self.add_attachments([attachment], new=not append)
            finally:
                result.close()

        def copy_result(image):
            parent = go_back()
            try:
                with image:
                    copy_image(parent, image)
                self.set_status('截图已复制。')
            except (OSError, ValueError, tk.TclError) as error:
                messagebox.showerror(tr('复制截图失败'), str(error), parent=parent)

        def pin_result(image):
            parent = go_back()
            try:
                with image:
                    PinnedImage(self.root, image)
            except (OSError, ValueError, tk.TclError) as error:
                messagebox.showerror(tr('无法贴图'), str(error), parent=parent)

        def crop_frame():
            left, top, right, bottom = self.selection.selection
            return left, top, right - left, bottom - top

        def crop_marks():
            return project_group_marks(selected_marks, marked_frame, crop_frame()) if selected_marks else []

        def return_to_selection(marks):
            nonlocal marked_frame, selected_marks
            source_frame = crop_frame()
            selector = self.selection
            frame = (0, 0, selector.width, selector.height)
            with _draw_marks(selector.image, project_group_marks(marks, source_frame, frame)) as preview:
                try:
                    selector.resume(preview)
                except (OSError, ValueError, tk.TclError):
                    selector.window.withdraw()
                    raise
            marked_frame, selected_marks = source_frame, marks

        def collect_selection(image=None):
            restore(image, crop_marks() if image is not None else None)

        def render_selection(image, done):
            marks = crop_marks()
            if marks:
                with image:
                    image = _draw_marks(image, marks)
            done(image)

        def annotate_result(image):
            try:
                with image:
                    allocate = self.allocate_number if append and self.current and not self.current['archived'] else None
                    CaptureMarkup(self.root, image, self.session_path, restore, copy_result, pin_result, allocate,
                                  on_recrop=return_to_selection, marks=crop_marks())
            except (OSError, ValueError, tk.TclError) as error:
                parent = go_back()
                messagebox.showerror(tr('无法打开截图标注'), str(error), parent=parent)

        def start():
            try:
                self.selection = ScreenSelection(self.root, collect_selection,
                                                 on_copy=lambda image: render_selection(image, copy_result),
                                                 on_pin=lambda image: render_selection(image, pin_result),
                                                 on_annotate=annotate_result, keep_selection=True)
            except (OSError, tk.TclError) as error:
                parent = go_back()
                messagebox.showerror(tr('无法打开截图选区'), str(error), parent=parent)

        self.root.after(160, start)

    def pending_preview_revisions(self, issues):
        self.sync_editor()
        current = self.current
        saved = {issue['id']: issue for issue in self.store.issues if not issue['archived']}
        pending = {}
        for issue in issues:
            issue_id = issue['id']
            original = saved.get(issue_id)
            if not original:
                continue
            working = current if current and current['id'] == issue_id else self.store.drafts.get(issue_id)
            if working and dict(working, selected=original['selected']) != original:
                pending[issue_id] = working
        return pending

    def save_preview_revisions(self, revisions):
        self.stash_editor()
        self.store.save_drafts(revisions)
        self.clear_save_error()
        if self.current and any(issue['id'] == self.current['id'] for issue in revisions):
            self.editor_state.set(tr('已保存'))
        self.render_queue()

    def clear_retained_selection(self, *_):
        if self.preview and self.preview.winfo_exists():
            self.preview.retained.clear()

    def close_preview(self):
        if self.preview and self.preview.winfo_exists():
            self.preview.destroy()
        self.preview = None

    def open_preview(self):
        existing = self.preview and self.preview.winfo_exists()
        if not (existing or self.selected()) or not self.persist():
            return
        if self.review_after_import_failure:
            question = tr('上次导入或恢复未完全成功。是否继续预览当前工作区勾选的 {count} 条记录？')
            if not messagebox.askyesno(tr('核对提交内容'), question.format(count=len(self.selected())),
                                        parent=self.root, default=messagebox.NO):
                return
            self.review_after_import_failure = False
        self.show_main()
        if existing:
            # The workbench count reflects the visible selection. Only the preview's
            # own save-and-refresh action may keep rows that left its filter.
            self.clear_retained_selection()
            self.preview.reload_selection()
            self.preview.lift()
            return
        self.preview = SubmitPreview(self)

    def clear_clipboard_cache(self):
        parent = self.mini if self.mini_visible() else self.root
        if not messagebox.askyesno(tr('清理复制副本'),
                                   tr('清理没有被剪贴板引用的已登记复制副本？'), parent=parent, default=messagebox.NO):
            return
        try:
            removed, busy = self.clipboard_cache.cleanup(all_unused=True)
        except (OSError, RuntimeError) as error:
            messagebox.showerror(tr('清理复制副本'), str(error), parent=parent)
            return
        result = ('剪贴板正在使用，请稍后再试。' if busy else '已清理 {count} 个复制副本。')
        messagebox.showinfo(tr('清理复制副本'), tr(result).format(count=removed), parent=parent)

    def archive(self, issues, *, clear_prompts=True):
        if not issues:
            return False
        self.stash_editor()
        try:
            records = self.store.archive_issues((issue['id'] for issue in issues), clear_prompts=clear_prompts,
                                               batch_id=self.active_batch_id)
        except OSError as error:
            self.set_status(tr('归档失败：{error}').format(error=error))
            return False
        if not records:
            return False
        self.archives = False
        if self.current and any(issue['id'] == self.current['id'] for issue in records):
            self.select_issue(next(iter(self.visible_queue_rows(self.pending() + self.new_draft_rows())), None), remember=False)
        else:
            self.render_queue()
        self.set_status(tr('已归档 {count} 条问题，可以在「已归档」里恢复。').format(count=len(records)))
        return True

    def finish_editor_session(self):
        self.remember_window_geometry()
        self.stash_editor(keep_empty=False)
        parent = self.mini if self.mini_visible() else self.root
        edits = self.store.unsaved_edits()
        saveable = sum(issue_has_content(issue) for issue in edits)
        emptied = len(edits) - saveable
        save_edits = False
        if not saveable and emptied:
            if not messagebox.askokcancel(
                    tr('关闭前确认'), tr('有 {count} 条已保存记录的编辑内容已清空，退出会保留原来保存的版本。').format(count=emptied),
                    parent=parent, default=messagebox.CANCEL):
                return False
        elif saveable:
            prompt = tr('有 {count} 条内容尚未保存。\n\n选「是」保存并退出，选「否」放弃未保存的改动并退出。').format(count=saveable)
            if emptied:
                prompt += '\n\n' + tr('另有 {count} 条已保存记录的编辑内容已清空，退出会保留原来保存的版本。').format(count=emptied)
            save_edits = messagebox.askyesnocancel(
                tr('退出前保存'), prompt,
                parent=parent, default=messagebox.YES,
            )
            if save_edits is None:
                return False
        self.stash_editor(keep_empty=False)
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
            self.save_timer = None
        try:
            self.store.finish_editor_session(save_edits=save_edits)
        except (OSError, ValueError) as error:
            messagebox.showerror(tr('草稿处理失败'), str(error), parent=parent)
            return False
        return True

    def close(self, *, saved=False):
        if not saved and not self.finish_editor_session():
            return
        if self.walkthrough:
            self.walkthrough.close(notify=False)
        for timer in (self.walkthrough_timer, self.size_timer, self.save_timer):
            if timer is not None:
                self.root.after_cancel(timer)
        self.dismiss_saved_notice()
        self.capture_hotkey.close()
        self.caption_pin.close()
        self.root.destroy()
        try:
            self.temporary.cleanup()
        except OSError:
            pass  # A finishing document render can still hold the cache briefly.


class CaptureMarkup(tk.Toplevel):
    def __init__(self, parent, image, scratch, collect, copy, pin, allocate_number=None, *, on_recrop=None, marks=None):
        super().__init__(parent)
        self.withdraw()
        self.collect, self.copy, self.pin = collect, copy, pin
        self.on_recrop = on_recrop
        with tempfile.NamedTemporaryFile(dir=scratch, prefix='截图标注-', suffix='.png', delete=False) as file:
            self.source = Path(file.name)
        try:
            image.save(self.source, format='PNG')
            self.title(tr('截图标注'))
            self.configure(bg=T.BG)
            self.attributes('-topmost', True)
            self.protocol('WM_DELETE_WINDOW', lambda: self.finish('cancel'))
            self.bind('<Escape>', lambda _event: self.finish('cancel'))
            self.bind('<Control-c>', lambda _event: self.finish('copy'))
            self.bind('<Control-t>', lambda _event: self.finish('pin'))
            self.bind('<Return>', lambda _event: self.finish('collect'))
            header = tk.Frame(self, bg=T.PAPER)
            header.pack(fill='x')
            actions = tk.Frame(self, bg=T.BG, padx=7, pady=5)
            actions.pack(side='bottom', fill='x')
            button(actions, '收集  Enter', lambda: self.finish('collect'), variant='primary', small=True).pack(side='right')
            button(actions, '贴图', lambda: self.finish('pin'), small=True).pack(side='right', padx=4)
            button(actions, '复制', lambda: self.finish('copy'), small=True).pack(side='right')
            button(actions, '取消', lambda: self.finish('cancel'), small=True).pack(side='left')
            if on_recrop:
                button(actions, '返回调整选区', self.recrop, small=True).pack(side='left')
            self.board = AnnotationCanvas(self, allocate_number=allocate_number, toolbar_parent=self)
            self.board.pack(fill='both', expand=True)
            self.board.set_compact(True, toolbar_host=header)
            self.board.load(self.source, marks)
            scale = self.winfo_fpixels('1i') / 96
            left, top, right, bottom = work_area()
            width = min(right - left - 32, max(round(570 * scale), min(image.width + 30, round(850 * scale))))
            height = min(bottom - top - 40, max(round(295 * scale), min(image.height + round(140 * scale), round(650 * scale))))
            self.minsize(min(width, round(390 * scale)), min(height, round(220 * scale)))
            self.geometry(f'{width}x{height}+{max(0, left + (right-left-width)//2)}+{max(0, top + (bottom-top-height)//2)}')
            self.deiconify()
            apply_window_chrome(self)
            self.board.canvas.focus_force()
        except Exception:
            self.destroy()
            raise

    def recrop(self):
        try:
            self.on_recrop(self.board.get_marks())
        except (OSError, ValueError, tk.TclError) as error:
            messagebox.showerror(tr('无法返回截图选区'), str(error), parent=self)
        else:
            self.destroy()

    def finish(self, action):
        if action == 'cancel':
            self.destroy()
            self.collect(None)
            return 'break'
        marks = self.board.get_marks()
        try:
            if action == 'collect':
                with Image.open(self.source) as original:
                    image = original.copy()
            else:
                with BytesIO() as buffer:
                    flatten(self.source, marks, buffer)
                    buffer.seek(0)
                    with Image.open(buffer) as rendered:
                        image = rendered.copy()
        except (OSError, ValueError) as error:
            messagebox.showerror(tr('无法读取截图'), str(error), parent=self)
            return 'break'
        self.destroy()
        if action == 'collect':
            self.collect(image, marks)
        elif action == 'copy':
            self.copy(image)
        else:
            self.pin(image)
        return 'break'

    def destroy(self):
        super().destroy()
        source = getattr(self, 'source', None)
        if source is not None:
            source.unlink(missing_ok=True)


class SubmitPreview(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.store = app.store
        self.issues = []
        self.scope = None
        self.staging = Staging(self.store, app.clipboard_cache)
        self.staged = None
        self.selection_filter = None
        self.retained = set()
        self.output_error = ''
        self.oldest_first = tk.BooleanVar(self, False)
        self.entries = []
        self.attachment_thumbnails = OrderedDict()
        self.thumbnail_job = None
        self.accepted_revisions = None
        self.withdraw()
        self.title(tr('预览提交'))
        self.full_labels = {}
        self.configure(bg=T.PAPER, padx=app.px(10), pady=app.px(5))
        self.transient(app.root)
        self.bind('<Escape>', lambda _event: self.destroy())
        top = tk.Frame(self, bg=T.PAPER)
        top.pack(fill='x', pady=(0, app.px(3)))
        heading = tk.Frame(top, bg=T.PAPER)
        heading.pack(fill='x')
        label(heading, '预览提交', size=12, bold=True).pack(side='left')
        tk.Checkbutton(heading, text=tr('先保存的排前面'), variable=self.oldest_first, command=self.reload_selection,
                       bg=T.PAPER, fg=T.INK, activebackground=T.PAPER, activeforeground=T.INK, selectcolor=T.SELECTED,
                       bd=0).pack(side='right')
        self.count = label(heading, foreground=T.MUTED, size=9)
        self.count.pack(side='left', padx=app.px(6))
        destination_row = tk.Frame(top, bg=T.PAPER)
        destination_row.pack(fill='x', pady=(app.px(3), 0))
        self.destination = label(destination_row, foreground=T.MUTED, size=9, anchor='w',
                                 wraplength=app.px(620), justify='left')
        self.destination.pack(side='left', fill='x', expand=True)
        self.open_target_button = button(destination_row, '打开目标对话', self.open_target, small=True)
        self.safety = label(top, foreground=T.ERROR, size=9, anchor='w', justify='left', wraplength=app.px(780))
        self.revision_notice = tk.Frame(top, bg=T.SOFT, padx=app.px(8), pady=app.px(5))
        self.revision_summary = label(self.revision_notice, background=T.SOFT, justify='left', anchor='w',
                                      wraplength=app.px(670), size=9)
        self.revision_summary.pack(fill='x')
        revision_actions = tk.Frame(self.revision_notice, bg=T.SOFT)
        revision_actions.pack(fill='x', pady=(app.px(4), 0))
        self.revision_save = button(revision_actions, '保存改动并刷新', self.save_revisions, small=True)
        self.revision_save.pack(side='left')
        self.revision_accept = button(revision_actions, '使用已保存版本', self.accept_saved_revisions, small=True)
        self.revision_accept.pack(side='left', padx=(app.px(4), 0))
        content = tk.Frame(self, bg=T.PAPER)
        content.pack(fill='both', expand=True)
        content.grid_columnconfigure(0, weight=1, uniform='preview')
        content.grid_columnconfigure(1, weight=1, uniform='preview')
        content.grid_rowconfigure(0, weight=1)
        self.written = written = tk.Frame(content, bg=T.PAPER)
        written.grid(row=0, column=0, sticky='nsew', padx=(0, app.px(8)))
        text_header = tk.Frame(written, bg=T.PAPER)
        text_header.pack(fill='x', pady=(0, app.px(5)))
        label(text_header, '发送正文', bold=True).pack(side='left')
        self.copy_text_button = button(text_header, '复制正文', self.copy_text, variant='primary', small=True)
        self.copy_text_button.pack(side='right')
        self.body = tk.Text(written, bg=T.SOFT, fg=T.INK, wrap='word', font=(FONT, 10), height=16, width=40,
                            padx=app.px(9), pady=app.px(8), spacing3=app.px(3), relief='flat',
                            highlightbackground=T.BORDER, highlightthickness=1)
        self.body.pack(fill='both', expand=True)
        self.files = files = tk.Frame(content, bg=T.PAPER)
        files.grid(row=0, column=1, sticky='nsew', padx=(app.px(8), 0))
        file_header = tk.Frame(files, bg=T.PAPER)
        file_header.pack(fill='x', pady=(0, app.px(5)))
        label(file_header, '图片与附件', bold=True).pack(side='left')
        self.copy_images_button = button(file_header, '复制图片', self.copy_images, variant='primary', small=True)
        self.copy_images_button.pack(side='right')
        self.output_controls = tk.Frame(files, bg=T.PAPER)
        label(self.output_controls, '组图输出', size=9).pack(side='left')
        self.group_output = ttk.Combobox(self.output_controls, state='readonly', width=10,
                                         values=tuple(tr(mode) for mode in ('自动', '单张', '整图', '两者')))
        self.group_output.current(0)
        self.group_output.pack(side='left', padx=(app.px(6), 0))
        self.group_output.bind('<<ComboboxSelected>>', lambda _event: self.refresh())
        files_list = tk.Frame(files, bg=T.PAPER)
        files_list.pack(fill='both', expand=True)
        style = ttk.Style(self)
        style.configure('Submission.Treeview', rowheight=app.px(40), font=(FONT, 9), background=T.SOFT,
                        fieldbackground=T.SOFT, foreground=T.INK)
        style.map('Submission.Treeview', foreground=[('selected', T.INK)], background=[('selected', T.SELECTED)])
        self.attachments = ttk.Treeview(files_list, style='Submission.Treeview', selectmode='extended',
                                        columns=('copied',), height=6)
        self.attachments.heading('#0', text=tr('附件'))
        self.attachments.heading('copied', text=tr('复制状态'))
        self.attachments.column('#0', width=app.px(160), minwidth=app.px(105))
        self.attachments.column('copied', width=app.px(72), minwidth=app.px(64), anchor='center', stretch=False)
        self.attachments.pack(side='left', fill='both', expand=True)
        scroll = ttk.Scrollbar(files_list, orient='vertical', command=self.attachments.yview)
        scroll.pack(side='right', fill='y')
        self.attachment_scroll = scroll
        self.attachments.configure(yscrollcommand=self.attachments_scrolled)
        self.attachments.bind('<<TreeviewSelect>>', lambda _event: self.update_copy_actions())
        self.attachments.bind('<Configure>', lambda _event: self.schedule_thumbnail_refresh())
        self.attachments.bind('<Double-Button-1>', self.copy_attachment_row)
        self.info = tk.StringVar()
        row = tk.Frame(self, bg=T.PAPER)
        row.pack(side='bottom', fill='x', pady=(app.px(3), 0), before=content)
        self.folder_button = button(row, '打开附件文件夹', self.open_attachment_folder, variant='white', small=True)
        self.folder_button.pack(side='right')
        self.remaining_button = button(row, '复制剩余附件', self.copy_remaining, small=True)
        self.remaining_button.pack(side='right', padx=app.px(5))
        self.progress = label(row, foreground=T.MUTED, size=9)
        self.progress.pack(side='left')
        controls = tk.Frame(self, bg=T.PAPER)
        controls.pack(side='bottom', fill='x', before=content)
        label(self, textvariable=self.info, foreground=T.MUTED, size=9).pack(
            side='bottom', anchor='w', pady=(app.px(3), app.px(2)), before=content)
        self.remove_prompts = button(controls, '清空本批提示词', self.clear_prompts, variant='white', small=True)
        self.remove_prompts.pack(side='left')
        self.archive_button = button(controls, '确认发送后归档', self.archive, variant='quiet', small=True)
        self.archive_button.pack(side='left', padx=app.px(5))
        self.copy_files_button = button(controls, '复制附件文件', self.copy_attachments, small=True)
        self.copy_files_button.pack(side='right')
        self.zip_button = button(controls, '导出 ZIP', self.export, small=True)
        self.zip_button.pack(side='right', padx=app.px(5))
        self.bind('<Configure>', self.fit_preview_labels, add='+')
        self.reload_selection()
        self.update_idletasks()
        screen_left, screen_top, screen_right, screen_bottom = work_area()
        width = min(app.px(905), screen_right - screen_left - app.px(38))
        height = min(app.px(590), screen_bottom - screen_top - app.px(40))
        self.geometry(f'{width}x{height}+{screen_left+(screen_right-screen_left-width)//2}+{screen_top+(screen_bottom-screen_top-height)//2}')
        self.deiconify()
        apply_window_chrome(self)
        self.attributes('-topmost', app.pin)

    def current_scope(self):
        return (self.app.active_batch_id, self.app.batch_title, self.app.batch_target,
                tuple(self.app.batch_prompts), self.app.batch_target_url)

    def open_target(self):
        if self.check_snapshot(require_revision=False):
            self.app.open_batch_target(parent=self)

    def set_preview_label(self, widget, text):
        self.full_labels[widget] = text
        self.fit_preview_labels()

    def fit_preview_labels(self, event=None):
        if event is not None and event.widget is not self:
            return
        width = self.winfo_width()
        if width < 10:
            width = self.app.px(905)
        px = self.app.px
        tight = 10 < self.winfo_height() < px(390)
        if tight != getattr(self, '_tight', False):
            self._tight = tight
            self.configure(pady=0 if tight else px(5))
            self.revision_notice.configure(pady=0 if tight else px(5))
            for action in (self.open_target_button, self.revision_save, self.revision_accept,
                           self.copy_text_button, self.copy_images_button, self.folder_button,
                           self.remaining_button, self.remove_prompts, self.archive_button,
                           self.copy_files_button, self.zip_button):
                if not hasattr(action, '_original_padding'):
                    action._original_padding = action.cget('pady')
                action.configure(pady=0 if tight else action._original_padding)
        wrap = max(px(150), width - px(30))
        if int(self.safety.cget('wraplength')) != wrap:
            self.safety.configure(wraplength=wrap)
        for widget, text in self.full_labels.items():
            budget = width - px(50)
            if widget is self.destination and self.scope and self.scope[4]:
                budget -= self.open_target_button.winfo_reqwidth()
            caption = text.split('\n', 1)[0] + (' …' if '\n' in text else '')
            caption = elide(caption, font.Font(root=self, font=widget['font']), budget)
            if getattr(widget, '_display_value', None) == (caption, text):
                continue
            widget._display_value = (caption, text)
            clipped = caption != text
            widget.configure(text=caption, cursor='hand2' if clipped else '', wraplength=0)
            widget.unbind('<Button-1>')
            if clipped:
                widget.bind('<Button-1>', lambda _e, value=text:
                            messagebox.showinfo(self.title(), value, parent=self))

    def preview_selection(self):
        # Keep the originally selected IDs when a saved edit stops matching the same filter.
        # A new filter, batch or an explicit uncheck always wins.
        token = self.app.active_batch_id, self.app.only_missing_notes.get(), self.app.search_query.get()
        if token != self.selection_filter:
            self.selection_filter = token
            self.retained.clear()
        visible_ids = {item['id'] for item in self.app.selected()}
        rows = [item for item in self.app.pending() if item['selected'] and issue_has_content(item)
                and (item['id'] in self.retained or item['id'] in visible_ids)]
        if self.oldest_first.get():
            rows.reverse()
        return rows

    def reload_selection(self):
        scope = self.current_scope()
        if self.scope and scope[0] != self.scope[0]:
            self.group_output.current(0)
        self.issues = deepcopy(self.preview_selection())
        self.retained = {item['id'] for item in self.issues}
        self.scope = scope
        self.accepted_revisions = None
        self.refresh()
        if scope[4]:
            self.open_target_button.pack(side='right', before=self.destination, padx=(self.app.px(6), 0))
        else:
            self.open_target_button.pack_forget()
        self.update_revision_notice()

    def refresh(self):
        _, name, target, prompts, target_url = self.scope
        if any(has_group_output(issue) for issue in self.issues):
            self.output_controls.pack(fill='x', pady=(0, self.app.px(5)), after=self.copy_images_button.master)
        else:
            self.output_controls.pack_forget()
            self.group_output.current(0)
        output = ('auto', 'single', 'whole', 'both')[max(0, self.group_output.current())]
        self.output_error = ''
        warning = ''
        try:
            self.text, entries = make_submission(self.issues, prompts if self.issues else (), group_output=output,
                                                 protection=Protection.workspace(self.store, self.app.current))
        except ValueError as error:
            self.output_error = str(error)
            self.text, entries = '', []
            warning = self.output_error
        else:
            if any(masked_group(issue) for issue in self.issues):
                warning = tr('整图打码的记录只输出合成图，已排除单图和原文件。请核对遮挡位置。')
            if any(f.get('document_id') and has_mosaic(f.get('marks')) for issue in self.issues for f in issue['files']):
                warning += '  ' + tr('已排除打码页对应的原文档。')
            if any(solid_masks(row.get('composition_marks')) or
                   any(solid_masks(f.get('marks')) for f in row['files']) for row in self.issues):
                warning += '  ' + tr('实心遮挡已用于提交图。工作区备份仍含原件，请勿发送备份。')
        if warning:
            self.safety.configure(text=warning.strip())
            self.safety.pack(fill='x', pady=(self.app.px(4), 0))
        else:
            self.safety.pack_forget()
        self.zip_button.configure(state='normal' if self.issues and not self.output_error else 'disabled')
        if entries != self.entries or not self.attachments.get_children():
            self.refresh_attachment_rows(entries)
        self.count.configure(text=tr(f'{len(self.issues)} 条记录 · {len(self.entries)} 个附件'))
        target_text = target or (tr('已添加链接') if target_url else tr('未填写'))
        self.set_preview_label(self.destination, tr('批次 {name}　目标对话 {target}').format(name=name, target=target_text)
                                   if name else '')
        self.archive_button.configure(text=tr('确认归档（{count} 条）').format(count=len(self.issues)),
                                      state='normal' if self.issues and not self.output_error else 'disabled')
        if self.text:
            self.written.grid()
            self.files.grid_configure(column=1, columnspan=1, padx=(self.app.px(8), 0))
        else:
            self.written.grid_remove()
            self.files.grid_configure(column=0, columnspan=2, padx=0)
        self.body.configure(state='normal')
        self.body.delete('1.0', 'end')
        self.body.insert('1.0', self.text)
        self.body.configure(state='disabled')
        self.update_copy_actions()
        self.folder_button.configure(state='normal' if self.entries else 'disabled')
        have_pictures = any(self.is_picture(entry) for entry in self.entries)
        self.info.set(tr('可选中附件单独复制。复制状态记录当前预览中的操作。' if have_pictures else
                      '将发送正文和对应附件放入同一条对话消息。'))
        self.remove_prompts.configure(state='normal' if self.issues and prompts else 'disabled')

    def refresh_attachment_rows(self, entries):
        self.entries = entries
        self.staged = None
        self.staging.clear()
        self.attachments.delete(*self.attachments.get_children())
        self.attachment_thumbnails.clear()
        for index, entry in enumerate(entries):
            context = ' · ' + entry['context'] if entry['context'] else ''
            self.attachments.insert('', 'end', iid=str(index), text=entry['name'] + context,
                                    values=(tr('未复制'),))
        if not entries:
            self.attachments.insert('', 'end', iid='empty', text=tr('这批问题没有附件。'))
        self.attachments.yview_moveto(0)
        self.schedule_thumbnail_refresh()

    def attachments_scrolled(self, first, last):
        self.attachment_scroll.set(first, last)
        self.schedule_thumbnail_refresh()

    def schedule_thumbnail_refresh(self):
        if self.thumbnail_job is None:
            self.thumbnail_job = self.after_idle(self.refresh_thumbnails)

    def refresh_thumbnails(self):
        self.thumbnail_job = None
        start, end = self.attachments.yview()
        count = len(self.entries)
        for index in range(int(start * count), min(count, math.ceil(end * count))):
            iid = str(index)
            if iid in self.attachment_thumbnails or not self.is_picture(self.entries[index]):
                continue
            try:
                photo = self.attachment_thumbnail(self.entries[index])
            except (OSError, ValueError, tk.TclError):
                photo = None
            self.attachment_thumbnails[iid] = photo
            if photo is not None:
                self.attachments.item(iid, image=photo)
        while len(self.attachment_thumbnails) > 96:
            iid, photo = self.attachment_thumbnails.popitem(last=False)
            if photo is not None:
                self.attachments.item(iid, image='')

    def attachment_thumbnail(self, entry):
        size = self.app.px(35)
        if 'composition' in entry:
            with BytesIO() as output:
                render_group(entry['composition'], composition_images(self.store, entry['files']), output,
                             marks=entry.get('marks'), mark_frame=entry.get('mark_frame'), max_edge=size)
                output.seek(0)
                with Image.open(output) as image:
                    return ImageTk.PhotoImage(image, master=self)
        attachment = entry['attachment']
        with Image.open(self.store.path_for(attachment)) as source, ImageOps.exif_transpose(source) as oriented:
            if entry['rendered'] and (masks := solid_masks(attachment.get('marks'))):
                # Match the final image path, including indexed and transparent sources.
                with oriented.convert('RGB') as safe:
                    paint_solid(safe, masks)
                    safe.thumbnail((size, size), Image.Resampling.LANCZOS)
                    with _draw_marks(safe, attachment['marks']) as marked:
                        return ImageTk.PhotoImage(marked, master=self)
            oriented.thumbnail((size, size), Image.Resampling.LANCZOS)
            with oriented.convert('RGB') as image:
                if entry['rendered']:
                    with _draw_marks(image, attachment['marks']) as marked:
                        return ImageTk.PhotoImage(marked, master=self)
                return ImageTk.PhotoImage(image, master=self)

    def attachment_selection(self):
        return sorted(int(iid) for iid in self.attachments.selection() if iid.isdecimal())

    def update_copy_actions(self):
        selected = self.attachment_selection()
        indices = selected or range(len(self.entries))
        self.copy_images_button.configure(text=tr('复制所选图片' if selected else '复制全部图片'),
                                          state='normal' if any(self.is_picture(self.entries[index]) for index in indices) else 'disabled')
        self.copy_files_button.configure(text=tr('复制所选附件' if selected else '复制全部附件'),
                                         state='normal' if self.entries else 'disabled')
        self.update_progress()

    def remaining_indices(self):
        return [n for n in range(len(self.entries)) if self.attachments.set(str(n), 'copied') != tr('已复制')]

    def update_progress(self):
        remaining = self.remaining_indices()
        total = len(self.entries)
        self.progress.configure(text=tr('已复制 {done}/{total} 个附件').format(done=total-len(remaining), total=total)
                                if total else '')
        self.remaining_button.configure(state='normal' if remaining else 'disabled')

    def copy_remaining(self):
        if self.check_snapshot():
            remaining = self.remaining_indices()
            if remaining:
                self.copy_attachments(remaining)

    def copy_attachment_row(self, event):
        row = self.attachments.identify_row(event.y)
        if row.isdecimal():
            self.attachments.selection_set(row)
            (self.copy_images if self.is_picture(self.entries[int(row)]) else self.copy_attachments)()

    def mark_attachments_copied(self, indices):
        for index in indices:
            self.attachments.set(str(index), 'copied', tr('已复制'))
        self.update_progress()

    def destroy(self):
        if self.thumbnail_job is not None:
            self.after_cancel(self.thumbnail_job)
            self.thumbnail_job = None
        super().destroy()

    def update_revision_notice(self):
        pending = self.app.pending_preview_revisions(self.issues)
        if not pending:
            self.accepted_revisions = None
            self.revision_notice.pack_forget()
            return pending
        names = '、'.join(' '.join(issue_title(issue).split())[:32]
                         for issue in self.issues if issue['id'] in pending)
        if len(names) > 100:
            names = names[:99] + '…'
        summary = tr('{count} 条记录有未保存改动。当前预览显示上次保存的版本。').format(count=len(pending))
        saveable = sum(issue_has_content(issue) for issue in pending.values())
        if saveable != len(pending):
            summary += ' ' + tr('已清空的记录需补充内容后才能保存。')
        if names:
            summary += '\n' + names
        self.set_preview_label(self.revision_summary, summary)
        self.revision_save.configure(state='normal' if saveable else 'disabled')
        self.revision_accept.configure(state='disabled' if self.output_error or pending == self.accepted_revisions else 'normal')
        if not self.revision_notice.winfo_manager():
            self.revision_notice.pack(fill='x', pady=(self.app.px(6), 0))
        return pending

    def accept_saved_revisions(self):
        if self.check_snapshot(require_revision=False) and not self.output_error:
            self.accepted_revisions = deepcopy(self.update_revision_notice())
            self.update_revision_notice()
            self.info.set(tr('本次预览将使用已保存版本。'))

    def save_revisions(self):
        if not self.check_snapshot(require_revision=False):
            return
        revisions = [issue for issue in self.update_revision_notice().values() if issue_has_content(issue)]
        if not revisions:
            return
        try:
            self.app.save_preview_revisions(revisions)
        except (OSError, ValueError) as error:
            self.app.report_save_error(error)
            self.info.set(tr(f'保存失败：{error}'))
            return
        self.reload_selection()
        self.info.set(tr('已保存改动并刷新预览。'))

    def check_snapshot(self, *, require_revision=True):
        if not self.winfo_exists() or self.app.archives:
            return False
        if self.issues and self.issues == self.preview_selection() and self.scope == self.current_scope():
            pending = self.update_revision_notice()
            if require_revision:
                if self.output_error:
                    self.refresh()
                    self.info.set(self.output_error or tr('附件发生变化，请重新核对后再复制。'))
                    return False
                try:
                    Protection.workspace(self.store, self.app.current).check_entries(self.entries)
                except ValueError as error:
                    self.refresh()
                    self.info.set(str(error))
                    return False
            if require_revision and pending and pending != self.accepted_revisions:
                self.info.set(tr('请先保存改动，或确认本次使用已保存版本。'))
                return False
            return True
        self.reload_selection()
        self.info.set(tr('勾选或批次内容已变化，预览已刷新，请核对后重试。' if self.issues else '请先在操作台勾选要提交的记录。'))
        return False

    def clear_prompts(self):
        if not self.check_snapshot(require_revision=False):
            return
        previous = self.app.batch_prompts[:]
        self.app.batch_prompts.clear()
        if not self.app.persist():
            self.app.batch_prompts[:] = previous
            return
        self.app.refresh_selection()
        self.reload_selection()
        self.info.set(tr('本批提示词已清空。'))

    def copy_text(self):
        if not self.check_snapshot() or not self.text:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self.text)
            self.update_idletasks()
            self.info.set(tr('正文已复制。粘贴后，可以回来复制图片。'))
        except tk.TclError as error:
            self.info.set(tr(f'未能复制正文：{error}'))

    def staged_paths(self, indices=None):
        requested = self.entries if indices is None else [self.entries[index] for index in indices]
        try:
            paths, changed = self.staging.prepare(self.entries, requested, lambda missing, folder:
                                                  stage_submission(self.store, missing, folder, flatten))
            self.staged = self.staging.folder
            self.rebuilt_copies = changed
        except (OSError, ValueError):
            self.staging.clear()
            self.staged = None
            self.reset_copy_status()
            raise
        if changed:
            self.reset_copy_status()
        return paths

    def copy_feedback(self, text):
        if self.rebuilt_copies:
            text = tr('附件已重新生成，请重新核对复制进度。') + ' ' + text
        self.info.set(text)

    def reset_copy_status(self):
        for iid in self.attachments.get_children():
            self.attachments.set(iid, 'copied', tr('未复制'))
            self.attachments.item(iid, image='')
        self.attachment_thumbnails.clear()
        self.schedule_thumbnail_refresh()
        self.update_progress()

    def copy_attachments(self, indices=None):
        if not self.check_snapshot() or not self.entries:
            return
        try:
            if indices is None:
                indices = self.attachment_selection() or range(len(self.entries))
            # The preview can close on restore. Keep the Win32 clipboard owner alive.
            copy_files(self.app.root, self.staged_paths(indices))
            self.mark_attachments_copied(indices)
            self.copy_feedback(tr('附件已复制。切回对话粘贴，也可以打开附件文件夹集中拖入。'))
        except (OSError, ValueError, tk.TclError) as error:
            self.info.set(tr(f'未能复制附件：{error}'))

    @staticmethod
    def is_picture(entry):
        return 'composition' in entry or entry['attachment']['kind'] == 'image'

    def copy_images(self):
        if not self.check_snapshot():
            return
        requested = self.attachment_selection() or range(len(self.entries))
        indices = [index for index in requested if index < len(self.entries) and self.is_picture(self.entries[index])]
        if not indices:
            self.info.set(tr('请选择要复制的图片。'))
            return
        try:
            paths = self.staged_paths(indices)
            if len(paths) == 1:
                with Image.open(paths[0]) as picture:
                    with ImageOps.exif_transpose(picture).convert('RGBA') as normalized:
                        copy_image(self.app.root, normalized)
                self.copy_feedback(tr('已复制 1 张图片，可以直接粘贴。'))
            else:
                copy_files(self.app.root, paths)
                self.copy_feedback(tr(f'已复制 {len(paths)} 个独立图片文件。'))
            self.mark_attachments_copied(indices)
        except (OSError, ValueError, tk.TclError) as error:
            self.info.set(tr(f'未能复制图片：{error}'))

    def open_attachment_folder(self):
        if not self.check_snapshot():
            return
        try:
            paths = self.staged_paths()
            if paths:
                os.startfile(paths[0].parent)
        except (OSError, ValueError) as error:
            self.info.set(tr(f'未能打开附件文件夹：{error}'))

    def export(self):
        if not self.check_snapshot():
            return
        target = filedialog.asksaveasfilename(parent=self, title=tr('导出提交包'), defaultextension='.zip',
                                              filetypes=[('ZIP 压缩文件', '*.zip')], initialfile='问题提交包.zip')
        if not target or not self.check_snapshot():
            return
        try:
            write_submission_zip(self.text, self.staged_paths(), target)
            self.copy_feedback(tr('已导出 ZIP，包含发送正文和对应附件。'))
        except (OSError, ValueError) as error:
            messagebox.showerror(tr('导出提交包失败'), str(error), parent=self)

    def confirm_archive(self):
        self.clear_when_archived = False
        completed = (self.app.batch_prompts and len(self.issues) == len(self.app.pending())
                     and not any(self.app.in_active_batch(draft) and issue_has_content(draft)
                                 for draft in self.store.drafts.values())
                     and not self.app.new_draft_rows())
        names = [f'{index}. {issue_title(issue)}' for index, issue in enumerate(self.issues, 1)]
        title = tr('确认归档')
        if len(names) <= 6 and not completed:
            prompt = tr('确认归档以下 {count} 条记录？\n\n{names}').format(count=len(names), names='\n'.join(names))
            return messagebox.askyesno(title, prompt, parent=self, default=messagebox.NO)

        dialog = tk.Toplevel(self)
        dialog.title(title)
        dialog.transient(self)
        dialog.configure(bg=T.PAPER, padx=self.app.px(12), pady=self.app.px(12))
        label(dialog, tr('确认归档以下 {count} 条记录？').format(count=len(names)), localize=False).pack(anchor='w')
        listing = tk.Frame(dialog, bg=T.PAPER)
        listing.pack(fill='both', expand=True, pady=self.app.px(8))
        records = tk.Text(listing, width=48, height=11, wrap='word', font=(FONT, 9), bg=T.SOFT, fg=T.INK)
        scroll = ttk.Scrollbar(listing, orient='vertical', command=records.yview)
        records.configure(yscrollcommand=scroll.set)
        records.insert('1.0', '\n'.join(names))
        records.configure(state='disabled')
        scroll.pack(side='right', fill='y')
        records.pack(side='left', fill='both', expand=True)
        clear = tk.BooleanVar(dialog, False)
        if completed:
            tk.Checkbutton(dialog, text=tr('同时清空本批提示词'), variable=clear, bg=T.PAPER, fg=T.INK,
                           activebackground=T.PAPER, activeforeground=T.INK,
                           selectcolor=T.SELECTED, bd=0).pack(anchor='w', pady=self.app.px(5))
        actions = tk.Frame(dialog, bg=T.PAPER)
        actions.pack(fill='x')
        approved = False

        def confirm():
            nonlocal approved
            self.clear_when_archived = clear.get()
            approved = True
            dialog.destroy()

        button(actions, '确认归档', confirm, variant='primary').pack(side='right')
        cancel = button(actions, '取消', dialog.destroy)
        cancel.pack(side='right')
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        apply_window_chrome(dialog)
        if not dialog.winfo_viewable():
            dialog.wait_visibility()
        dialog.grab_set()
        cancel.focus_set()
        self.wait_window(dialog)
        return approved

    def archive(self):
        if (self.check_snapshot() and self.confirm_archive() and self.check_snapshot()
                and self.app.archive(self.issues, clear_prompts=self.clear_when_archived)):
            self.destroy()


def run():
    enable_dpi_awareness()
    directory = data_directory()
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    digest = hashlib.sha256(os.path.normcase(str(directory.resolve())).encode('utf-8')).hexdigest()[:24]
    mutex = kernel.CreateMutexW(None, False, f'Local\\IssueWorkbench-{digest}')
    existing = mutex and ctypes.get_last_error() == 183
    icon_path = Path(__file__).with_name('问题收集台.ico')
    resume_view = None
    while True:
        root = tk.Tk()
        root.withdraw()
        if icon_path.is_file():
            root.iconbitmap(default=str(icon_path))
        if existing:
            messagebox.showinfo(tr('问题收集台'), tr('已经打开。可从任务栏或悬浮小窗回到收集台。'), parent=root)
            root.destroy()
            return

        def report(exception_type, exception, trace):
            try:
                directory.mkdir(parents=True, exist_ok=True)
                with (directory / '运行日志.txt').open('a', encoding='utf-8') as log:
                    traceback.print_exception(exception_type, exception, trace, file=log)
            except OSError:
                pass
            messagebox.showerror(tr('问题收集台'), str(exception), parent=root)

        root.report_callback_exception = report
        try:
            app = Workbench(root, directory)
            app.resume_view = resume_view
        except Exception as error:
            report(type(error), error, error.__traceback__)
            root.destroy()
            return
        root.mainloop()
        if not app.reopen:
            return
        resume_view = app.resume_view


def check_package():
    """Smoke-test the actual embedded runtime without opening the GUI or a workspace."""
    here = Path(__file__).resolve().parent
    for name in ('annotation', 'group_canvas', 'storage', 'submission_guard', 'workspace_backup'):
        if Path(sys.modules[name].__file__).resolve().parent != here:
            return 4
    if not VERSION or TAG != f'V{VERSION}':
        return 5
    with Image.new('RGB', (8, 8), 'red') as src:
        mark = dict(type='mosaic', solid=True, x=.25, y=.25, w=.5, h=.5)
        with _draw_marks(src, [mark]) as out:
            if out.crop((2, 2, 6, 6)).getextrema() != ((0, 0),) * 3 or out.getpixel((0, 0)) != (255, 0, 0):
                return 6
    return 0


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        sys.exit(check_package())
    run()
