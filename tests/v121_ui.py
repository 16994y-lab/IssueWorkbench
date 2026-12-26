"""Run with v121_solid_qa.py --ui. No system clipboard, hotkeys or real workspaces."""
from io import BytesIO
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
import tkinter as tk
from PIL import Image
from smoke import load_app, pump


def check(folder, app_path):
    m = load_app(app_path)
    m.enable_dpi_awareness()
    store = m.Store(folder/'workspace')
    store.state.update(walkthrough_seen=True, pin=False)
    for i in range(2):
        source = folder/f'photo-{i}.png'
        with Image.new('RGB', (432, 302), (210, 81, i*110)) as im:
            exif = Image.Exif()
            exif[274] = 6
            exif[270] = 'SIMULATED'
            im.save(source, exif=exif)
        item = store.add_path(source)
        if i:
            item['marks'] = [dict(type='mosaic', solid=True, x=.13,y=.1,w=.35,h=.5)]
        row = store.new_draft([item])
        row['title'] = f'synthetic {i}'
        store.save_draft(row)
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors, pixels, staged = [], [], []
    root.report_callback_exception = lambda *args: errors.append(args)
    with (patch.object(m.ClipboardCache, 'cleanup', return_value=(0, False)),
          patch.object(m, 'GlobalCaptureHotkey'), patch.object(m, 'CaptionPin'),
          patch.object(m, 'messagebox') as dialogs, patch.object(m, 'filedialog') as dialog,
          patch.object(m, 'copy_image', side_effect=lambda _, im: pixels.append(im.convert('RGB').tobytes())),
          patch.object(m, 'copy_files', side_effect=lambda _, files: staged.append([(p.name, p.read_bytes()) for p in files])),
          patch.object(tk.Misc, 'clipboard_clear', side_effect=AssertionError),
          patch.object(tk.Misc, 'clipboard_get', side_effect=AssertionError),
          patch.object(tk.Misc, 'clipboard_append', side_effect=AssertionError),
          patch.object(m.ImageGrab, 'grabclipboard', side_effect=AssertionError)):
        app = m.Workbench(root, store.directory)
        try:
            pump(root, root.winfo_viewable)
            from app_version import DISPLAY_NAME
            assert root.title() == DISPLAY_NAME, (root.title(), DISPLAY_NAME)
            print('PASS window title:', root.title())
            rows = sorted(app.pending(), key=lambda r:r['title'])
            app.select_issue(rows[0])
            board = app.board
            pump(root, lambda: board.source is not None and board.draw_size[0] > 50)
            board.tool_buttons['mosaic'].invoke()
            board.mask_buttons[True].invoke()
            board._set_zoom(1.5)
            pump(root)
            assert board.solid.get() and not board.block_entry.winfo_manager()
            assert board.solid_hint.winfo_ismapped()
            assert board.source.size == (302,432)
            # Feed pointer coordinates through the production view-to-source transform.
            w,h = board.draw_size
            x,y = board.origin
            def point(u, v):
                return SimpleNamespace(x=round(x+w*u-board.canvas.canvasx(0)),
                                       y=round(y+h*v-board.canvas.canvasy(0)))
            board._start(point(.28, .31))
            board._drag(point(.63, .58))
            board._finish(point(.63, .58))
            mask, = board.get_marks()
            assert mask['solid'] and mask['type'] == 'mosaic'
            board.undo()
            assert not board.get_marks()
            board.redo()
            assert board.get_marks() == [mask]
            board.mask_buttons[False].invoke()
            assert not board.solid.get() and board.block_entry.winfo_manager() and board.get_marks() == [mask]
            app.copy_current_image()
            assert len(pixels) == 1
            app.save_issue()
            assert m.Store(store.directory).saved_issue(rows[0]['id'])['files'][0]['marks'] == [mask]
            print('PASS UI mask button, zoom + EXIF 90, pointer drag, undo / redo, pixelate left existing mask intact, save + restart')
            for row in app.pending():
                app.set_selected(row,row['title']=='synthetic 0')
            app.open_preview()
            p = app.preview
            p.attributes('-alpha', 0)
            pump(root)
            assert '仍含原件' in p.safety.cget('text')
            assert len(p.entries) == 1
            p.copy_images()
            p.copy_attachments()
            assert len(pixels) == 2 and pixels[0] == pixels[1]
            assert len(staged[-1]) == 1
            with Image.open(BytesIO(staged[-1][0][1])) as im:
                assert im.mode == 'RGB' and im.tobytes() == pixels[0] and not im.info
                x,y,r,b = mask['x'],mask['y'],mask['x']+mask['w'],mask['y']+mask['h']
                rect=(math.floor(x*302),math.floor(y*432),math.ceil(r*302),math.ceil(b*432))
                assert im.crop(rect).getextrema() == ((0,0),)*3
            print('PASS editor copy pixels = preview copy pixels = staged single PNG, private backup warning shown')
            for row in app.pending():
                app.set_selected(row,True)
            app.open_preview()
            assert len(p.entries)==2
            p.copy_images()
            p.copy_attachments()
            assert len(staged)==3 and staged[-2]==staged[-1] and len(staged[-1])==2
            target=folder/'send.zip'
            dialog.asksaveasfilename.return_value=str(target)
            p.export()
            with ZipFile(target) as z:
                assert z.namelist()[0]=='提交说明.txt'
                assert [(f,z.read(f)) for f in z.namelist()[1:]]==staged[-1]
            for name,data in staged[-1]:
                assert b'SIMULATED' not in data
                with Image.open(BytesIO(data)) as im:
                    assert im.getpixel((115,187))==(0,0,0)
            p.destroy()
            dialogs.askokcancel.return_value=False
            dialog.reset_mock()
            app.backup_workspace()
            assert '原件' in dialogs.askokcancel.call_args.args[1] and not dialog.asksaveasfilename.called
            assert not errors and not dialogs.showerror.called, (errors, dialogs.showerror.call_args_list)
            print('PASS two simulated clipboard files = attachment bytes = ZIP names/order/bytes, cancel private backup before picker')
        finally:
            app.close(saved=True)
