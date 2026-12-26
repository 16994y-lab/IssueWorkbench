"""Exercise Tk + Win32 in a disposable window station with its own real clipboard.

Run as a separate process on Windows. Never fall back to the interactive clipboard.
"""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import sys
from uuid import uuid4


def isolate():
    user = c.WinDLL('user32', use_last_error=True)
    def call(name, result, types, *values):
        fn = getattr(user, name)
        fn.argtypes = types
        fn.restype = result
        value = fn(*values)
        if not value:
            raise c.WinError(c.get_last_error())
        return value

    def station():
        handle = call('GetProcessWindowStation', w.HANDLE, [])
        text = c.create_unicode_buffer(256)
        needed = w.DWORD()
        call('GetUserObjectInformationW', w.BOOL,
             [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)],
             handle, 2, text, c.sizeof(text), c.byref(needed))
        return text.value

    original = station()
    handle = call('CreateWindowStationW', w.HANDLE, [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p],
                  None, 0, 0x02000000, None)
    call('SetProcessWindowStation', w.BOOL, [w.HANDLE], handle)
    desktop = call('CreateDesktopW', w.HANDLE,
                   [w.LPCWSTR, w.LPCWSTR, c.c_void_p, w.DWORD, w.DWORD, c.c_void_p],
                   'IssueWorkbench_' + uuid4().hex, None, None, 0, 0x02000000, None)
    call('SetThreadDesktop', w.BOOL, [w.HANDLE], desktop)
    if station().lower() in (original.lower(), 'winsta0'):
        raise RuntimeError('Test station not isolated')
    # Windows may retain only CF_LOCALE after a previous Tk process exits.
    if not user.OpenClipboard(None):
        raise c.WinError(c.get_last_error())
    try:
        if user.CountClipboardFormats() and not (user.CountClipboardFormats() == 1
                                                  and user.EnumClipboardFormats(0) == 16):
            raise RuntimeError('Non-empty test clipboard')
    finally:
        user.CloseClipboard()
    print('PASS isolated Win32 station and desktop', flush=True)
    return user


def run(app_root, directory, baseline, user):
    import json
    from copy import deepcopy
    from unittest.mock import patch
    from zipfile import ZipFile
    import tkinter as tk
    from PIL import Image, ImageGrab
    from smoke import load_app, pump

    m = load_app(app_root)
    m.enable_dpi_awareness()
    store = m.Store(directory / 'active')
    store.state.update(walkthrough_seen=True, pin=False)
    colors = {'A': (200, 81, 30), 'B': (30, 114, 202), 'C': (27, 135, 80)}
    for key, color in colors.items():
        with Image.new('RGB', (240, 120), color) as im:
            item = store.add_image(im)
        item['name'] = f'{key}.png'
        item['marks'] = [dict(type='mosaic', solid=True, x=.2, y=.2, w=.6, h=.6)]
        row = store.new_draft([item])
        row.update(title='synthetic-' + key, selected=(key == 'A'))
        store.save_draft(row)
    store.save()
    archive = m.create_backup(store, directory/'valid.zip')
    with ZipFile(archive) as src:
        original = {name: src.read(name) for name in src.namelist()}
    for case in ('unsupported', 'missing', 'mismatch'):
        data = original.copy()
        manifest = json.loads(data['manifest.json'])
        if case == 'missing':
            data.pop(next(k for k in data if k.startswith('附件/')))
        elif case == 'unsupported':
            manifest['format'] = 'unsupported-version'
        else:
            manifest['format'] = 'issue-desk-workspace-v1'
        data['manifest.json'] = json.dumps(manifest).encode()
        with ZipFile(directory / (case + '.zip'), 'x') as bad:
            for name, payload in data.items():
                bad.writestr(name, payload)

    root = tk.Tk()
    root.withdraw()
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args[1])
    seq = user.GetClipboardSequenceNumber
    with (patch.object(m, 'filedialog') as pick, patch.object(m, 'messagebox') as dialogs):
        app = m.Workbench(root, store.directory)
        try:
            pump(root)
            assert not errors, errors
            # A non-interactive Windows station can leave top-level windows withdrawn.
            # Exercise the real Tk widgets and their Win32 window handles there.
            assert root.winfo_exists() and user.IsWindow(w.HWND(root.winfo_id()))
            print('PASS Windows Tk workbench', root.title(), root.winfo_geometry(), flush=True)
            menu = tk.Menu(root, tearoff=False)
            app.add_help_entries(menu)
            pick.askdirectory.return_value = str(directory)
            dialogs.askyesno.return_value = False

            def choose(keys):
                for issue in app.pending():
                    app.set_selected(issue, issue['title'][-1] in keys)
                pump(root)

            def preview():
                app.preview_button.invoke()
                pump(root, lambda: app.preview and app.preview.winfo_exists())
                assert user.IsWindow(w.HWND(app.preview.winfo_id())) and not errors, errors
                return app.preview

            def restore(case):
                dialogs.showerror.reset_mock()
                pick.askopenfilename.return_value = str(directory / (case + '.zip'))
                menu.invoke('恢复到新目录…')
                pump(root)
                assert not errors, errors

            def file_drop():
                files = ImageGrab.grabclipboard()
                assert user.IsClipboardFormatAvailable(15) and isinstance(files, list) and files
                paths = [Path(p) for p in files]
                assert all(p.resolve().is_relative_to(directory) and p.is_file() for p in paths)
                return paths

            def pixels(im, key):
                rgb = im.convert('RGB')
                assert rgb.getpixel((0, 0)) == colors[key]
                assert rgb.crop((48, 24, 192, 96)).getextrema() == ((0, 0),) * 3

            choose('A')
            p = preview()
            p.copy_files_button.invoke()
            pump(root)
            files = file_drop()
            assert len(files) == 1
            with Image.open(files[0]) as image:
                pixels(image, 'A')
            pick.askopenfilename.return_value = ''
            menu.invoke('恢复到新目录…')
            assert app.preview is p and p.winfo_exists()
            print('PASS cancel keeps active preview')
            for case in ('unsupported', 'missing', 'mismatch'):
                state = deepcopy(app.store.state)
                start = seq()
                restore(case)
                dialogs.showerror.assert_called_once()
                observed = seq()
                assert file_drop() == files, 'file list changed on restore failure'
                assert start == observed, (case, start, observed, 'clipboard owner/sequence changed')
                assert state == app.store.state and not list(directory.glob('问题收集台-恢复副本-*'))
                root.clipboard_clear()
                root.clipboard_append('external-sentinel')
                pump(root)
                assert root.clipboard_get() == 'external-sentinel'
                start = seq()
                if baseline:
                    assert p.winfo_exists()
                    p.copy_files_button.invoke()
                    pump(root)
                    assert seq() != start and file_drop() == files
                    print('REPRO failed restore left clipboard untouched, old preview could re-copy A')
                    return
                assert '剪贴板' in dialogs.showerror.call_args.args[1]
                assert app.preview is None and not p.winfo_exists()
                pick.asksaveasfilename.reset_mock()
                for callback in (p.copy_text, p.copy_attachments, p.copy_images,
                                 p.copy_remaining, p.open_attachment_folder, p.export):
                    callback()
                pump(root)
                assert not pick.asksaveasfilename.called
                assert seq() == start and root.clipboard_get() == 'external-sentinel'
                print('PASS', case, 'clipboard unchanged, old callbacks blocked; workspace unchanged')
                if case == 'unsupported':
                    dialogs.askyesno.return_value = False
                    app.preview_button.invoke()
                    pump(root)
                    assert app.preview is None and seq() == start
                dialogs.askyesno.return_value = True
                choose('B' if case == 'mismatch' else 'A')
                old_files = files
                p = preview()
                p.copy_files_button.invoke()
                pump(root)
                files = file_drop()
                assert len(files) == 1 and files != old_files and old_files[0].is_file()
                with Image.open(files[0]) as image:
                    pixels(image, 'B' if case == 'mismatch' else 'A')

            p.copy_text_button.invoke()
            pump(root)
            text = root.clipboard_get()
            assert 'synthetic-B' in text and 'synthetic-A' not in text
            assert user.IsClipboardFormatAvailable(13)
            pick.askopenfilenames.return_value = [str(directory/'not-found.png')]
            start = seq()
            app.choose_files()
            pump(root)
            assert app.preview is None and not p.winfo_exists()
            p.copy_attachments()
            assert seq() == start and root.clipboard_get() == text
            print('PASS failed ordinary file import keeps text intact and invalidates old preview')
            p = preview()
            p.copy_images_button.invoke()
            pump(root)
            assert user.IsClipboardFormatAvailable(8)
            with ImageGrab.grabclipboard() as pasted:
                pixels(pasted, 'B')
            print('PASS Unicode text and single-image DIB contain only new selection B')
            with Image.new('RGB', (64, 64), 'navy') as part:
                part.save(directory/'partial.png')
            pick.askopenfilenames.return_value = [str(directory/'partial.png'), str(directory/'absent.png')]
            start = seq()
            app.choose_files()
            pump(root)
            assert app.preview is None and not p.winfo_exists()
            assert [f['name'] for f in app.current['files']] == ['partial.png']
            p.copy_text()
            assert seq() == start
            with ImageGrab.grabclipboard() as pasted:
                pixels(pasted, 'B')
            print('PASS partial import keeps successful item and previous DIB, blocks stale text')
            choose('BC')
            p = preview()
            p.copy_images_button.invoke()
            pump(root)
            paths = file_drop()
            keys = [row['title'][-1] for row in app.selected()]
            assert len(paths) == 2 and set(keys) == {'B', 'C'}
            for path, key in zip(paths, keys):
                with Image.open(path) as image:
                    pixels(image, key)
            pick.asksaveasfilename.return_value = str(directory/'submit.zip')
            p.zip_button.invoke()
            pump(root)
            with ZipFile(directory/'submit.zip') as out:
                assert out.namelist() == ['提交说明.txt', *(p.name for p in paths)]
                assert all(out.read(p.name) == p.read_bytes() for p in paths)
            print('PASS real CF_HDROP two independent PNGs match ZIP in order and bytes')
            dialogs.askyesno.return_value = False
            start = seq()
            restore('valid')
            assert not dialogs.showerror.called and app.preview is None and seq() == start
            dest, = directory.glob('问题收集台-恢复副本-*')
            assert m.Store(dest).state == store.state and file_drop() == paths
            assert not errors, errors
            print('PASS valid restore creates independent workspace without replacing clipboard')
        finally:
            app.close(saved=True)


if __name__ == '__main__':
    from tempfile import TemporaryDirectory
    station_user = isolate()
    with TemporaryDirectory() as scratch:
        directory = Path(scratch).resolve()
        os.environ['ISSUE_DESK_DATA'] = str(directory/'active')
        os.environ.pop('ISSUE_DESK_RECOVERED', None)
        try:
            run(Path(sys.argv[1]).resolve(), directory, '--baseline' in sys.argv, station_user)
        finally:
            if station_user.OpenClipboard(None):
                try:
                    station_user.EmptyClipboard()
                finally:
                    station_user.CloseClipboard()
