"""End-to-end hidden Tk checks with isolated storage and stubbed OS integrations."""
import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from smoke import load_app, pump

m = load_app(Path(sys.argv[1]).resolve())
m.enable_dpi_awareness()


def run(folder):
    store = m.Store(folder / 'db')
    store.state.update(walkthrough_seen=True, pin=False, batch_prompts=['prompt retained'],
                       collection_batches={'other': dict(name='Beta', prompts=['other prompt'])})
    for n in [1, 2, 3]:
        source = folder / f'photo{n}.png'
        with Image.new('RGB', (200, 90), (217, n*50, n*20)) as im:
            im.save(source)
        issue = store.new_draft([store.add_path(source)])
        issue['title'] = f'Issue {n}'
        store.save_draft(issue)

    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    with (patch.object(m.ClipboardCache, 'cleanup', return_value=(0, False)),
          patch.object(m, 'GlobalCaptureHotkey'), patch.object(m, 'CaptionPin'),
          patch.object(m, 'messagebox') as dialogs, patch.object(m, 'copy_image') as copy_image,
          patch.object(m, 'copy_files') as copy_files, patch.object(m, 'filedialog') as dialog,
          patch.object(tk.Misc, 'clipboard_append', side_effect=AssertionError),
          patch.object(tk.Misc, 'clipboard_clear', side_effect=AssertionError)):
        app = m.Workbench(root, store.directory)
        try:
            pump(root, root.winfo_viewable)
            assert not app.compact and not m.issue_has_content(app.current)
            app.all_var.set(True)
            app.toggle_all()
            app.open_preview()
            p = app.preview
            p.attributes('-alpha', 0)
            p.oldest_first.set(True)
            p.reload_selection()
            assert [r['title'] for r in p.issues] == ['Issue 1', 'Issue 2', 'Issue 3']
            copied = []
            copy_files.side_effect = lambda _, paths: copied.extend((path.name, path.read_bytes()) for path in paths)
            p.copy_attachments([0])
            assert p.remaining_indices() == [1, 2]
            p.copy_remaining()
            assert not p.remaining_indices() and len(copied) == 3
            assert [name for name, _ in copied] == [f'0{x}-photo{x}.png' for x in [1,2,3]]
            target = folder / 'delivery.zip'
            dialog.asksaveasfilename.return_value = str(target)
            p.export()
            with ZipFile(target) as z:
                assert [(f, z.read(f)) for f in z.namelist()[1:]] == copied
                assert z.read('提交说明.txt').decode('utf-8-sig') == p.text
            p.attachments.selection_set('1')
            p.copy_images()
            copy_image.assert_called_once()
            p.attachments.selection_remove('1')
            p.copy_images()
            assert copied[3:] == copied[:3]
            stale = p.staged
            (stale / copied[0][0]).write_bytes(b'overwritten')
            p.export()
            assert p.staged != stale and p.remaining_indices() == [0, 1, 2]
            with ZipFile(target) as z:
                assert [(f, z.read(f)) for f in z.namelist()[1:]] == copied[:3]
            print('PASS numbered order, remaining files, mock image and file payloads, ZIP bytes, tamper reset')
            batch = app.active_batch_id
            with patch.object(app.store, 'save', side_effect=OSError('offline-test')):
                app.switch_batch('other')
                assert app.active_batch_id == batch and p.winfo_exists()
            app.switch_batch('other')
            assert not p.winfo_exists() and app.batch_prompts == ['other prompt']
            app.switch_batch(batch)
            assert app.batch_prompts == ['prompt retained']
            app.only_missing_notes.set(True)
            first = app.pending()[0]
            app.select_issue(first)
            app.show_note_scope(first['files'][0]['id'])
            app.description.insert('end-1c', 'new note 3')
            app.open_preview()
            p = app.preview
            p.attributes('-alpha', 0)
            assert len(p.issues) == 3
            p.save_revisions()
            assert len(app.selected()) == 2 and len(p.issues) == 3
            assert p.text.count('new note 3') == 1 and p.check_snapshot()
            app.set_selected(app.selected()[0], False)
            assert not p.check_snapshot()
            assert len(p.issues) == 1
            confirm_id = p.issues[0]['id']
            dialogs.askyesno.return_value = True
            p.archive()
            assert app.store.saved_issue(confirm_id)['archived'] and len(app.pending()) == 2
            assert m.Store(store.directory).state['batch_prompts'] == ['prompt retained']
            print('PASS filter, pending revision, explicit uncheck, partial archive and batch switch rollback')

            app.only_missing_notes.set(False)
            app.new_blank()
            with Image.new('RGB', (103, 77), '#cccc11') as fresh:
                extra = app.store.add_image(fresh)
            with patch.object(m.os, 'replace', side_effect=OSError('write-test')):
                assert not app.add_attachments([extra])
                assert 'write-test' in app.status.get() and app.retry_bar.winfo_manager()
                assert app.current['files'][0]['id'] == extra['id']
                app.set_status('saved?')
                assert 'write-test' in app.status.get()
                assert not app.apply_prompt('retry-prompt', 'batch')
                assert not app.apply_prompt('retry-prompt', 'batch')
                assert not app.saved_notice
            app.retry_save()
            assert not app.save_error and not app.retry_bar.winfo_manager()
            reread = m.Store(store.directory)
            assert reread.drafts[app.current['id']]['files'][0]['id'] == extra['id']
            assert reread.state['batch_prompts'].count('retry-prompt') == 1
            with patch.object(app.store, 'save_draft', side_effect=OSError('commit-test')):
                app.save_issue()
                assert 'commit-test' in app.status.get() and not app.saved_notice
            app.save_issue()
            assert not app.save_error and m.Store(store.directory).saved_issue(app.current['id'])
            print('PASS sticky failed saves, retry writes draft, prompt dedup, commit and restart')

            app.all_var.set(False)
            app.toggle_all()
            saved = app.store.saved_issue(app.current['id'])
            app.set_selected(saved, True)
            app.open_preview()
            p = app.preview
            p.attributes('-alpha', 0)
            p.staged_paths()
            mark = dict(type='mosaic', x=.1, y=.2, w=.5, h=.5, block=.1)
            app.current['files'][0]['marks'] = [mark]
            assert not p.check_snapshot() and p.output_error and not p.entries
            p.accept_saved_revisions()
            assert not p.check_snapshot()
            p.save_revisions()
            assert p.check_snapshot() and p.entries[0]['rendered']
            app.current['files'][0]['marks'].append(dict(mark, x=.68, w=.1))
            assert not p.check_snapshot() and not p.entries
            p.save_revisions()
            assert len(p.entries[0]['attachment']['marks']) == 2 and p.check_snapshot()
            app.change_queue(True)
            assert not p.winfo_exists()
            app.change_queue(False)
            print('PASS newly masked revisions and moved protection cannot export a stale saved version')

            app.switch_batch('other')
            app.description.insert('end-1c', 'Find this unsaved item')
            new_id = app.current['id']
            assert app.persist()
            app.switch_batch(batch)
            app.search_everywhere()
            search = next(w for w in root.winfo_children() if isinstance(w, m.WorkspaceSearch))
            search.attributes('-alpha', 0)
            search.query.set('Beta UNSAVED')
            assert search.rows.get_children() == (new_id,)
            search.open()
            assert app.active_batch_id == 'other' and app.current['id'] == new_id and not app.archives
            app.open_found_issue(confirm_id)
            assert app.current['archived'] and app.archives and app.active_batch_id == batch
            app.search_everywhere()
            search = next(w for w in root.winfo_children() if isinstance(w, m.WorkspaceSearch))
            search.attributes('-alpha', 0)
            search.query.set('note 3 photo3')
            assert search.rows.get_children() == (first['id'],)
            search.open()
            assert app.current['id'] == first['id'] and not app.archives
            assert 'Find this unsaved item' in app.store.drafts[new_id]['description']
            print('PASS cross-batch search across active drafts, page notes and archives')

            def answer(clear):
                dialog = next(w for w in p.winfo_children() if isinstance(w, tk.Toplevel))
                dialog.attributes('-alpha', 0)
                check = next(w for w in dialog.winfo_children() if isinstance(w, tk.Checkbutton))
                if clear:
                    check.invoke()
                confirm = next(w for frame in dialog.winfo_children() for w in frame.winfo_children()
                               if isinstance(w, tk.Button) and '确认归档' in w.cget('text'))
                confirm.invoke()

            for clear in (False, True):
                if not app.pending():
                    app.new_blank()
                    app.description.insert('end-1c', 'Final entry')
                    app.save_issue()
                app.all_var.set(True)
                app.toggle_all()
                app.open_preview()
                p = app.preview
                p.attributes('-alpha', 0)
                root.after(150, answer, clear)
                def safety_timeout():
                    if p.winfo_exists():
                        for child in p.winfo_children():
                            if isinstance(child, tk.Toplevel):
                                child.destroy()
                job = root.after(4000, safety_timeout)
                p.archive()
                root.after_cancel(job)
                assert not app.pending(), (errors, clear, p.info.get(), len(p.issues), len(app.pending()),
                    [r['title'] for r in app.store.drafts.values()], dialogs.askyesno.call_args)
                assert bool(m.Store(store.directory).state['batch_prompts']) != clear
            print('PASS archive final row: prompts preserved by default or explicitly cleared')
            pump(root)
            assert not errors, errors
            assert not dialogs.showerror.called, dialogs.showerror.call_args
        finally:
            app.close(saved=True)


with tempfile.TemporaryDirectory(dir=Path(__file__).parent, prefix='v12-flow-') as tmp:
    run(Path(tmp))
