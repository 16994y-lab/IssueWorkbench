"""Local PDF/Word page preview for the Windows workbench."""

from contextlib import suppress
import hashlib
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Lock, Thread
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

from PIL import Image, ImageTk

from caption_pin import apply_window_chrome
from i18n import tr
from theme import action_button, palette as T


DOCUMENT_TYPES = {".doc", ".docx", ".docm", ".pdf"}
PAGE_DPI = 145
WORD_TIMEOUT = 90
PDF_LOCK = Lock()
WORD_LOCK = Lock()

FONT = ("Microsoft YaHei UI", 10)


class PreviewError(Exception):
    """A document could not be converted or previewed."""


def _export_with_word(source, target):
    """Run in an isolated worker because Word operations may show a dialog."""
    try:
        import pythoncom
        from win32com.client import DispatchEx
    except ImportError as error:
        raise PreviewError(tr("当前程序缺少 Word 预览组件。可以将文档另存为 PDF 再预览。")) from error

    pythoncom.CoInitialize()
    word = None
    document = None
    options = None
    saved_options = {}
    security = None
    try:
        try:
            word = DispatchEx("Word.Application")
        except Exception as error:
            raise PreviewError(tr("无法启动 Microsoft Word。请检查 Word 能否正常打开，或将文档另存为 PDF。")) from error

        word.Visible = False
        word.DisplayAlerts = 0
        security = word.AutomationSecurity
        word.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
        options = word.Options
        for name in ("UpdateLinksAtOpen", "UpdateLinksAtPrint", "UpdateFieldsAtPrint"):
            saved_options[name] = getattr(options, name)
            setattr(options, name, False)
        try:
            document = word.Documents.Open(
                FileName=str(source),
                ConfirmConversions=False,
                ReadOnly=True,
                AddToRecentFiles=False,
                Visible=False,
                OpenAndRepair=False,
                NoEncodingDialog=True,
                PasswordDocument=" ",
            )
            document.ExportAsFixedFormat(str(target), 17, OpenAfterExport=False)
        except Exception as error:
            raise PreviewError(tr("Word 无法预览这个文件。请确认文件可以正常打开，然后另存为 PDF 再试。")) from error
    finally:
        if document is not None:
            with suppress(Exception):
                document.Close(0)  # wdDoNotSaveChanges
        if options is not None:
            for name, previous in saved_options.items():
                with suppress(Exception):
                    setattr(options, name, previous)
        if word is not None:
            if security is not None:
                with suppress(Exception):
                    word.AutomationSecurity = security
            with suppress(Exception):
                word.Quit(0)
        pythoncom.CoUninitialize()


def _convert_word(source, destination):
    job = uuid4().hex
    pending = destination.with_name(f"正在转换-{job}.pdf")
    report = destination.with_name(f"转换状态-{job}.txt")
    with WORD_LOCK:
        if destination.is_file():
            return
        try:
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--word-pdf",
                 str(source), str(pending), str(report)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
                timeout=WORD_TIMEOUT,
            )
            if completed.returncode or not pending.is_file() or pending.stat().st_size == 0:
                detail = report.read_text(encoding="utf-8").strip() if report.is_file() else ""
                raise PreviewError(tr(detail or "Word 未能生成预览。可以将文档另存为 PDF 再试。"))
            pending.replace(destination)
        except subprocess.TimeoutExpired as error:
            raise PreviewError(tr(f"Word 在 {WORD_TIMEOUT} 秒内未返回预览。可以打开文档并另存为 PDF。")) from error
        finally:
            for temporary_file in (pending, report):
                with suppress(OSError):
                    temporary_file.unlink(missing_ok=True)


def _pdfium():
    try:
        import pypdfium2
    except ImportError as error:
        raise PreviewError(tr("当前程序缺少 PDF 页面渲染组件。")) from error
    return pypdfium2


def prepare_document(source_path, cache_dir):
    """Return the converted PDF path, page count and a cache folder."""
    source = Path(source_path).resolve(strict=True)
    suffix = source.suffix.lower()
    if suffix not in DOCUMENT_TYPES:
        raise PreviewError(tr("可以预览 Word 文档和 PDF 文件。"))
    info = source.stat()
    identity = f"{source}|{info.st_size}|{info.st_mtime_ns}"
    folder = Path(cache_dir).resolve() / hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = source
    if suffix != ".pdf":
        pdf_path = folder / "文档预览.pdf"
        _convert_word(source, pdf_path)

    pdfium = _pdfium()
    with PDF_LOCK:
        try:
            with pdfium.PdfDocument(str(pdf_path)) as pdf:
                page_count = len(pdf)
        except pdfium.PdfiumError as error:
            raise PreviewError(tr("无法读取 PDF 页面。请检查文件是否正常或受密码保护。")) from error
    if page_count < 1:
        raise PreviewError(tr("这个文档没有可预览的页面。"))
    return pdf_path, page_count, folder


def render_page(pdf_path, page_number, folder):
    """Render one 1-based page and return the file that will become an attachment."""
    if page_number < 1:
        raise PreviewError(tr("页码必须从 1 开始。"))
    destination = Path(folder) / f"第{page_number:04d}页.png"
    pending = destination.with_name(f"第{page_number:04d}页-{uuid4().hex}.partial.png")
    with PDF_LOCK:
        if destination.is_file():
            return destination
        pdfium = _pdfium()
        try:
            with pdfium.PdfDocument(str(pdf_path)) as pdf:
                page = pdf[page_number - 1]
                try:
                    width, height = page.get_size()
                    scale = min(PAGE_DPI / 72, 4200 / max(width, height))
                    bitmap = page.render(scale=scale)
                    try:
                        bitmap.to_pil().save(pending, format="PNG")
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            pending.replace(destination)
        except (IndexError, ValueError, pdfium.PdfiumError) as error:
            raise PreviewError(tr(f"无法预览第 {page_number} 页。")) from error
        finally:
            pending.unlink(missing_ok=True)
    return destination


class DocumentPreview(tk.Toplevel):
    def __init__(self, parent, source_path, display_name, cache_dir, on_add_page):
        super().__init__(parent)
        self.title(tr(f"文档预览 · {display_name}"))
        self.configure(background=T.PAPER)
        self.transient(parent)
        self.on_add_page = on_add_page
        self.page_number = 0
        self.page_count = 0
        self.page_path = None
        self.page_image = None
        self.zoom_photo = None
        self.pdf_path = None
        self.folder = None
        self.poll_result = None
        self.resize_task = None
        self.busy = False
        self.bind("<Map>", self._apply_chrome, add="+")
        self.bind("<Destroy>", self._cancel_callbacks, add="+")
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Prior>", lambda _event: self._turn(-1))
        self.bind("<Next>", lambda _event: self._turn(1))
        parent.update_idletasks()
        width = min(920, self.winfo_screenwidth() - 48)
        height = min(790, self.winfo_screenheight() - 96)
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - width) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(min(max(575, round(self.winfo_fpixels('1i') / 96 * 520)), width), min(440, height))
        self._build(display_name)
        self._start(
            lambda: prepare_document(source_path, cache_dir),
            self._prepared,
            "正在准备文档预览…",
        )

    def _apply_chrome(self, event):
        if event.widget is self:
            apply_window_chrome(self)

    def _build(self, name):
        header = tk.Frame(self, bg=T.HEADER, padx=18, pady=13)
        header.pack(fill="x")
        tk.Label(header, text=tr("文档预览"), font=("Microsoft YaHei UI", 13, "bold"),
                 bg=T.HEADER, fg=T.HEADER_INK).pack(anchor="w")
        tk.Label(header, text=name, font=FONT, bg=T.HEADER, fg=T.HEADER_MUTED,
                 wraplength=620, justify="left").pack(anchor="w")

        tools = tk.Frame(self, bg=T.PAPER, padx=14, pady=8)
        tools.pack(fill="x")
        self.prev_button = action_button(tools, text=tr("上一页"), command=lambda: self._turn(-1), width=8,
                                         font=FONT, pady=3)
        self.prev_button.pack(side="left")
        self.number_text = tk.StringVar(value="1")
        page_style = ttk.Style(self)
        page_style.configure('DeskPage.TEntry', fieldbackground=T.SOFT, foreground=T.INK, insertcolor=T.INK)
        page_style.map('DeskPage.TEntry', fieldbackground=[('disabled', T.PAPER)],
                       foreground=[('disabled', T.DISABLED)])
        self.number_entry = ttk.Entry(tools, textvariable=self.number_text, width=5, justify="center",
                                      style='DeskPage.TEntry')
        self.number_entry.pack(side="left", padx=(8, 3))
        self.number_entry.bind("<Return>", self._jump)
        self.page_total = tk.StringVar(value=tr("/ — 页"))
        tk.Label(tools, textvariable=self.page_total, font=FONT, bg=T.PAPER, fg=T.MUTED).pack(side="left")
        self.jump_button = action_button(tools, text=tr("跳转"), command=self._jump, width=5, font=FONT, pady=3)
        self.jump_button.pack(side="left", padx=(5, 8))
        self.next_button = action_button(tools, text=tr("下一页"), command=lambda: self._turn(1), width=8,
                                         font=FONT, pady=3)
        self.next_button.pack(side="left")
        self.zoom_text = tk.StringVar(value=tr("适合页面"))
        self.zoom_box = ttk.Combobox(tools, state="readonly", textvariable=self.zoom_text, width=11,
                                     values=tuple(tr(option) for option in ("适合页面", "适合宽度", "原图尺寸", "放大 150%")))
        self.zoom_box.pack(side="right")
        self.zoom_box.bind("<<ComboboxSelected>>", lambda _event: self._redraw(reset_position=True))

        viewport = tk.Frame(self, bg=T.BORDER, highlightthickness=1, highlightbackground=T.BORDER)
        viewport.pack(fill="both", expand=True, padx=14)
        viewport.rowconfigure(0, weight=1)
        viewport.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(viewport, bg=T.BG, highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(viewport, orient="vertical", command=self.canvas.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(viewport, orient="horizontal", command=self.canvas.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.canvas.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        self.canvas.bind("<Configure>", self._resized)
        self.canvas.bind("<MouseWheel>", self._wheel)

        footer = tk.Frame(self, bg=T.PAPER, padx=14, pady=9)
        footer.pack(side="bottom", fill="x", before=viewport)
        self.status_text = tk.StringVar()
        self.status_label = tk.Label(footer, textvariable=self.status_text, font=FONT, bg=T.PAPER,
                                     fg=T.MUTED, anchor="w", justify="left", wraplength=480)
        self.status_label.pack(side="left", fill="x", expand=True)
        self.add_button = action_button(footer, text=tr("标注本页"), command=self._add_page,
                                        foreground=T.FOCUS, font=("Microsoft YaHei UI", 10, "bold"), padx=17, pady=7)
        if self.on_add_page is not None:
            self.add_button.pack(side="right", padx=(8, 0), before=self.status_label)
            footer.bind('<Configure>', lambda event: self.status_label.configure(wraplength=max(160, event.width - 155)))

    def _start(self, operation, accept, message):
        self.busy = True
        self.status_text.set(tr(message))
        self._update_buttons()
        results = Queue(maxsize=1)

        def worker():
            try:
                results.put((True, operation()))
            except Exception as error:
                results.put((False, error))

        def poll():
            self.poll_result = None
            try:
                success, value = results.get_nowait()
            except Empty:
                self.poll_result = self.after(50, poll)
                return
            self.busy = False
            if success:
                accept(value)
            else:
                detail = str(value) if isinstance(value, PreviewError) else "打开文档失败。请确认附件文件仍可读取。"
                self.status_text.set(tr(detail))
            self._update_buttons()

        Thread(target=worker, daemon=True).start()
        self.poll_result = self.after(50, poll)

    def _prepared(self, data):
        self.pdf_path, self.page_count, self.folder = data
        self.page_total.set(tr(f"/ {self.page_count} 页"))
        self._open_page(1)

    def _open_page(self, number):
        if self.busy or not 1 <= number <= self.page_count or number == self.page_number:
            return

        def accept(result):
            try:
                with Image.open(result) as image:
                    self.page_image = image.copy()
            except (OSError, ValueError):
                self.status_text.set(tr("无法载入这一页的图像。"))
                return
            self.page_path = result
            self.page_number = number
            self.number_text.set(str(number))
            self.status_text.set(tr(f"第 {number} 页 · 可以把这一页加入当前问题并标注"))
            self._redraw(reset_position=True)

        self._start(lambda: render_page(self.pdf_path, number, self.folder), accept, f"正在渲染第 {number} 页…")

    def _turn(self, step):
        self._open_page(max(1, self.page_number) + step)

    def _jump(self, _event=None):
        try:
            number = int(self.number_text.get())
        except ValueError:
            number = 0
        if not 1 <= number <= self.page_count:
            self.status_text.set(tr(f"请输入 1 至 {self.page_count} 之间的页码。"))
            return
        self._open_page(number)

    def _update_buttons(self):
        ready = self.page_count > 0 and not self.busy
        self.prev_button.configure(state="normal" if ready and self.page_number > 1 else "disabled")
        self.next_button.configure(state="normal" if ready and self.page_number < self.page_count else "disabled")
        self.number_entry.configure(state="normal" if ready else "disabled")
        self.jump_button.configure(state="normal" if ready else "disabled")
        self.zoom_box.configure(state="readonly" if self.page_image else "disabled")
        self.add_button.configure(state="normal" if ready and self.page_path else "disabled")

    def _redraw(self, reset_position=False):
        if self.resize_task is not None:
            self.after_cancel(self.resize_task)
            self.resize_task = None
        if self.page_image is None:
            return
        source_width, source_height = self.page_image.size
        view_width = max(self.canvas.winfo_width(), 1)
        view_height = max(self.canvas.winfo_height(), 1)
        mode = self.zoom_text.get()
        fitted_width = max(1, view_width - 32) / source_width
        if mode == tr("适合页面"):
            scale = min(fitted_width, max(1, view_height - 32) / source_height)
        elif mode == tr("适合宽度"):
            scale = fitted_width
        else:
            scale = 1.5 if mode == tr("放大 150%") else 1
        width, height = (max(1, round(size * scale)) for size in self.page_image.size)
        image = self.page_image.resize((width, height), Image.Resampling.LANCZOS)
        self.zoom_photo = ImageTk.PhotoImage(image, master=self)
        x = max(16, (view_width - width) // 2)
        y = max(16, (view_height - height) // 2)
        self.canvas.delete("all")
        self.canvas.create_image(x, y, image=self.zoom_photo, anchor="nw")
        self.canvas.configure(scrollregion=(0, 0, max(view_width, x + width + 16),
                                             max(view_height, y + height + 16)))
        if reset_position:
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)

    def _resized(self, _event):
        if self.resize_task is not None:
            self.after_cancel(self.resize_task)
        self.resize_task = self.after(45, self._redraw)

    def _wheel(self, event):
        self.canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _add_page(self):
        if self.page_path is None or self.busy:
            return
        try:
            self.on_add_page(self.page_path, self.page_number)
        except (OSError, ValueError) as error:
            messagebox.showerror(tr("无法添加页面"), str(error), parent=self)
            return
        self.destroy()

    def _cancel_callbacks(self, event):
        if event.widget is self:
            for job in (self.poll_result, self.resize_task):
                if job is not None:
                    self.after_cancel(job)


def open_document_preview(parent, source_path, display_name, cache_dir, on_add_page):
    return DocumentPreview(parent, source_path, display_name, cache_dir, on_add_page)


if __name__ == "__main__" and len(sys.argv) == 5 and sys.argv[1] == "--word-pdf":
    _, _, source_arg, target_arg, report_arg = sys.argv
    try:
        _export_with_word(Path(source_arg), Path(target_arg))
    except Exception as error:
        message = str(error) if isinstance(error, PreviewError) else tr("Word 预览暂时不可用。可以将文档另存为 PDF。")
        Path(report_arg).write_text(message, encoding="utf-8")
        sys.exit(1)
