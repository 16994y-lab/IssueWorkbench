"""Run with python -B v12_queue_qa.py <desktop app source or extracted app directory>."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import tkinter as tk
from unittest.mock import patch

from PIL import Image
from smoke import load_app, pump


def check_preview_filters(main, directory):
    """Saving in a preview may keep a row; a fresh workbench selection must not."""
    store = main.Store(directory)
    store.state.update(walkthrough_seen=True, pin=False, batch_prompts=['First prompt'],
                       collection_batches={'spare': {'name': 'Second', 'prompts': ['Second prompt']}})
    with Image.new('RGB', (256, 125), '#539371') as sample:
        for title in ('A', 'B', 'C'):
            issue = store.new_issue([store.add_image(sample)])
            issue.update(title=title, description='Original-' + title, selected=title != 'B')
            if title == 'C':
                issue['batch_id'] = 'spare'
    store.save()
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)

    class HiddenPreview(main.SubmitPreview):
        def deiconify(self):
            self.attributes('-alpha', 0)
            return super().deiconify()

    with patch.object(main.ClipboardCache, 'cleanup', return_value=(0, False)):
        app = main.Workbench(root, directory)
    try:
        pump(root, app.queue_panel.winfo_viewable)
        second, first = app.pending()
        app.only_missing_notes.set(True)
        app.select_issue(first)
        with patch.object(main, 'SubmitPreview', HiddenPreview):
            app.open_preview()
            preview = app.preview
            assert preview.issues == [first]
            app.toggle_note_scope()
            app.description.insert('end-1c', 'Added A note')
            preview.save_revisions()
            assert preview.issues == [first] and 'Added A note' in preview.text
            assert app.queue_view.records == [second] and app.selected() == []
            app.queue_view.rows[second['id']].check.invoke()
            assert app.selected() == [second]
            app.preview_button.invoke()
            assert preview.issues == [second] and 'Added A note' not in preview.text
            assert preview.check_snapshot()
            app.select_issue(second)
            app.toggle_note_scope()
            app.description.insert('end-1c', 'Added B note')
            preview.save_revisions()
            assert preview.issues == [second] and 'Added B note' in preview.text
            assert not app.queue_view.records and not app.selected()
            app.only_missing_notes.set(False)
            app.render_queue()
            app.only_missing_notes.set(True)
            app.render_queue()
            assert not preview.check_snapshot() and not preview.issues
            app.only_missing_notes.set(False)
            app.search_query.set('Original-A')
            app.preview_button.invoke()
            assert preview.issues == [first]
            app.select_issue(first)
            app.description.delete('1.0', 'end')
            app.description.insert('1.0', 'Revised text')
            preview.save_revisions()
            assert preview.issues == [first] and not app.selected()
            app.search_query.set('Original-B')
            app.search_query.set('Original-A')
            assert not preview.check_snapshot() and not preview.issues
            app.search_query.set('')
            app.preview_button.invoke()
            assert preview.issues == [second, first]
            app.switch_batch('spare')
            assert not preview.winfo_exists() and not app.search_query.get()
            app.preview_button.invoke()
            preview = app.preview
            assert [r['title'] for r in preview.issues] == ['C']
            assert 'Second prompt' in preview.text and 'First prompt' not in preview.text
            app.archive_tab.invoke()
            assert not preview.winfo_exists() and not app.archived_records()
        assert not errors, errors
        print('PASS: filter-preserving preview save, explicit re-open, query and filter reset, '
              'batch isolation and archive tab.', flush=True)
    finally:
        app.close(saved=True)


def check_scale(main, directory, scale, language):
    """Tk scaling on one Windows monitor, not a physical multi-monitor DPI transition."""
    store = main.Store(directory)
    store.state.update(walkthrough_seen=True, pin=False, language=language, collection_batches={
        'default': {'name': '非常长的批次名称 Long batch title ' * 3}, 'spare': {'name': 'spare'}
    })
    with Image.new('RGB', (256, 125), '#539371') as sample:
        for index in range(8):
            issue = store.new_issue([store.add_image(sample)])
            issue.update(title=f'Sample-{index}-待修改图文' * 6, description='长正文 long note ' * 8, selected=True)
    draft = store.working_copy(issue)
    draft['description'] = 'updated'
    store.stage_draft(draft)
    store.save()
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    root.tk.call('tk', 'scaling', scale * 96 / 72)
    with patch.object(main.ClipboardCache, 'cleanup', return_value=(0, False)):
        app = main.Workbench(root, directory)
    view = app.queue_view

    def settle():
        pump(root, lambda: view.repaint is None and view.decode is None and app.size_timer is None, seconds=8)
        if errors:
            _, value, trace = errors[0]
            raise value.with_traceback(trace)

    def check_controls():
        settle()
        assert app.queue_canvas.winfo_viewable()
        assert app.queue_canvas.winfo_height() >= view.height, (app.queue_canvas.winfo_height(), view.height)
        actions = ([app.restore_button, app.delete_archived_button] if app.archives else
                   [app.preview_button, app.archive_selected_button])
        for w in [*app.batch_picker.master.winfo_children(), *app.archive_tab.master.winfo_children(),
                  *actions, app.select_all]:
            assert w.winfo_viewable() and w.winfo_width() >= w.winfo_reqwidth() - 1, (
                w, language, scale, w.winfo_width(), w.winfo_reqwidth())
        if not app.archives:
            row = view.rows[issue['id']]
            assert row.name.winfo_viewable() and row.name.winfo_width() >= app.px(80)
            assert row.discard.winfo_viewable() and row.discard.winfo_width() == row.discard.winfo_reqwidth()
            assert row.check.winfo_viewable() and row.check.winfo_width() == row.check.winfo_reqwidth()

    try:
        pump(root, app.queue_panel.winfo_viewable)
        check_controls()
        root.geometry(f'{app.px(890)}x{app.px(470)}+4+4')
        pump(root, lambda: root.winfo_width() == app.px(890))
        app.change_split('bottom', app.px(275))
        app.change_split('left', app.px(385))
        check_controls()
        app.archive_tab.invoke()
        check_controls()
        app.pending_tab.invoke()
        check_controls()
        view.search.insert(0, 'Sample-7-')
        settle()
        assert [r['id'] for r in view.records] == [issue['id']]
        view.search.delete(0, 'end')
        settle()
        assert len(view.records) == 8
        app.open_compact()
        pump(root, lambda: not app.queue_panel.winfo_viewable())
        app.show_main()
        pump(root, app.queue_panel.winfo_viewable)
        check_controls()
        print(f'PASS: {language}, {scale:.0%} Tk scaling, toolbar and row actions, search, tabs and compact.',
              flush=True)
    finally:
        app.close(saved=True)


def run(source):
    main = load_app(source)
    from queue_view import filter_records
    main.enable_dpi_awareness()
    errors = []
    with TemporaryDirectory(prefix='v12-queue-', dir=Path(__file__).parent) as scratch:
        data = Path(scratch) / 'fixture'
        store = main.Store(data)
        store.state.update(pin=False, walkthrough_seen=True, collection_batches={'spare': {'name': 'spare'}})
        store.save()

        def launch():
            root = tk.Tk()
            root.withdraw()
            root.attributes('-alpha', 0)
            root.report_callback_exception = lambda *args: errors.append(args)
            with patch.object(main.ClipboardCache, 'cleanup', return_value=(0, False)):
                app = main.Workbench(root, data)
            pump(root, lambda: app.queue_panel.winfo_viewable() and app.queue_canvas.winfo_height() > 1)
            return root, app

        def settle():
            pump(root, lambda: view.repaint is None and view.decode is None, seconds=12)
            if errors:
                _, value, trace = errors[0]
                raise value.with_traceback(trace)

        def load(count):
            while len(app.store.issues) < count:
                i = len(app.store.issues)
                attachment = app.store.add_path(sample, display_name=f'测试图-{i:04d}.png')
                if i % 2:
                    attachment['description'] = f'适合演示-{i:04d}'
                record = app.store.new_draft([attachment])
                record.update(title=f'样例 Sample-{i:04d}', description=f'提交正文 Body-{i:04d}')
                app.store.issues.append(record)
            app.store.save()

        def assert_bounded():
            max_rows = 4 + app.queue_canvas.winfo_height() // view.height
            assert 0 < len(view.rows) <= max_rows, (len(view.rows), max_rows)
            assert len(app.queue_rows.winfo_children()) == 2 * len(view.rows)
            return max_rows

        sample = Path(scratch) / 'sample.png'
        with Image.new('RGB', (800, 450), '#c1d2ff') as im:
            im.save(sample)
        root, app = launch()
        try:
            view = app.queue_view
            for size in (96, 97, 106, 500):
                load(size)
                app.queue_thumbnails.clear()
                with patch.object(Image, 'open', wraps=Image.open) as opened:
                    app.render_queue()
                    settle()
                    first_reads = opened.call_count
                    visible_limit = assert_bounded()
                    assert 0 < first_reads <= visible_limit, first_reads
                    first_widgets = {key: row.frame for key, row in view.rows.items()}
                    opened.reset_mock()
                    start = time.perf_counter()
                    app.render_queue()
                    settle()
                    elapsed = round((time.perf_counter() - start) * 1000, 1)
                    assert opened.call_count == 0, opened.call_count
                    assert first_widgets == {key: row.frame for key, row in view.rows.items()}
                    print(f'{size} records, {len(view.rows)} materialized, {first_reads} initial image reads, '
                          f'{opened.call_count} repeat reads, {elapsed} ms warm refresh', flush=True)
            first, second, *_, last = app.pending()
            assert len(filter_records(app.pending(), 'sample-0001 适合演示-0001 正文 测试图-0001.PNG')) == 1
            assert filter_records(app.pending(), '不存在') == []
            assert filter_records(app.pending(), ' 正文 ', True) == app.pending()[::2]
            old_frame = view.rows[first['id']].frame
            first['description'] = '更新第一条说明'
            app.render_queue()
            settle()
            assert old_frame is view.rows[first['id']].frame
            assert view.rows[first['id']].detail['text'] == first['description']
            assert view.rows[first['id']].count.winfo_viewable()
            assert view.rows[first['id']].name.winfo_viewable()
            view.rows[first['id']].check.invoke()
            assert first['selected'] and len(app.selected()) == 1
            app.queue_canvas.yview_moveto(1.0)
            settle()
            assert_bounded()
            assert last['id'] in view.rows and first['id'] not in view.rows
            assert view.rows[last['id']].photo is not None
            last_row = view.rows[last['id']]
            assert last_row.frame.winfo_rooty() + last_row.frame.winfo_height() <= (
                app.queue_canvas.winfo_rooty() + app.queue_canvas.winfo_height() + 1)
            last_row.check.invoke()
            assert last['selected']
            last_row.name.event_generate('<Button-1>', x=3, y=3)
            settle()
            assert app.current['id'] == last['id']
            assert view.rows[last['id']].frame['bg'] == main.T.SELECTED
            app.queue_canvas.yview_moveto(0)
            settle()
            assert view.rows[first['id']].checked.get()
            app.only_missing_notes.set(True)
            app.render_queue()
            settle()
            assert len(view.records) == 250
            assert first['id'] in view.rows and second['id'] not in view.rows
            app.all_var.set(True)
            app.toggle_all()
            assert all(issue['selected'] for issue in app.pending()[::2])
            assert not second['selected']
            assert_bounded()
            app.all_var.set(False)
            app.toggle_all()
            app.only_missing_notes.set(False)
            app.render_queue()
            settle()
            assert last['selected']
            app.queue_canvas.yview_moveto(.76)
            app.render_queue()
            app.queue_canvas.yview_moveto(.34)
            app.switch_batch('spare')
            settle()
            assert not view.rows and view.empty is not None
            assert not app.pending()
            app.switch_batch(main.DEFAULT_BATCH_ID)
            settle()
            assert len(view.records) == 500 and first['id'] in view.rows
            assert view.rows[first['id']].photo is not None
            old_photo = view.rows[first['id']].photo
            with Image.new('RGB', (128, 250), '#ef7751') as changed:
                changed.save(app.store.path_for(first['files'][0]))
            app.render_queue()
            settle()
            assert view.rows[first['id']].photo is not old_photo
            first['composition_marks'] = [{'type': 'mosaic', 'x': .1, 'y': .1, 'w': .2, 'h': .2}]
            app.render_queue()
            settle()
            assert view.rows[first['id']].photo is None
            first.pop('composition_marks')
            reuse = app.store.new_draft(app.store.reuse_attachments([(first, first['files'][0])]))
            reuse['batch_id'] = 'spare'
            reuse['files'][0]['marks'] = [{'type': 'mosaic', 'x': .1, 'y': .1, 'w': .2, 'h': .2}]
            app.store.stage_draft(reuse)
            app.render_queue()
            settle()
            assert view.rows[first['id']].photo is None
            app.store.discard_draft(reuse['id'])
            app.render_queue()
            settle()
            assert view.rows[first['id']].photo is not None
            app.open_compact()
            pump(root, lambda: not app.queue_panel.winfo_viewable())
            app.show_main()
            pump(root, app.queue_panel.winfo_viewable)
            settle()
            assert_bounded()
            app.description.insert('end-1c', '暂存内容')
            app.persist()
            draft_id = app.current['id']
            settle()
            assert view.rows[draft_id].check['state'] == 'disabled'
            with patch.object(main.messagebox, 'askyesno', return_value=True):
                view.rows[draft_id].discard.invoke()
            assert draft_id not in app.store.drafts and draft_id not in view.rows
            app.change_queue(True)
            settle()
            assert not view.rows
            app.change_queue(False)
            settle()
            app.archive_selected()
            app.change_queue(True)
            settle()
            assert len(view.records) == 1 and last['id'] in view.rows
            view.rows[last['id']].check.invoke()
            with patch.object(main.messagebox, 'askyesno', return_value=True):
                app.permanently_delete_selected()
            settle()
            assert not app.store.saved_issue(last['id'])
            assert not view.rows and view.empty is not None
        finally:
            app.close(saved=True)
        saved = main.Store(data)
        saved.state.update(theme='dark', language='en')
        saved.save()
        root, app = launch()
        try:
            view = app.queue_view
            settle()
            assert_bounded()
            row = view.rows[first['id']]
            assert row.frame['bg'] == main.T.PAPER and main.get_theme() == 'dark'
            assert 'file' in str(row.count['text']).lower(), row.count['text']
            app.queue_canvas.yview_moveto(1.0)
            # Close with a queued callback. No stale callbacks should survive destruction.
            app.render_queue()
        finally:
            app.close(saved=True)
        assert not errors, errors
        check_preview_filters(main, data.parent / 'preview-filters')
        for scale in (1.0, 1.5):
            for language in ('zh', 'en'):
                check_scale(main, data.parent / f'scale-{scale}-{language}', scale, language)
    print('PASS: virtualized issue list, scrolling, bounded images, filtering, batch isolation, '
          'selection, draft removal, archive deletion, compact, English/dark, and shutdown.')


if __name__ == '__main__':
    run(Path(sys.argv[1]).resolve())
