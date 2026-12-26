"""Offline render and history checks. No user workspace, clipboard or screen capture."""

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageDraw

HERE = Path(__file__).resolve().parent
APP = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else (
    HERE.parent)
sys.path.insert(0, str(APP))
from annotation import AnnotationCanvas, _draw_marks, _draw_text, flatten
from group_canvas import (GroupCanvas, group_mark_frame, normalize_layout, project_group_marks,
                          reanchor_group_mosaics, render_group)


def stripes(path, size, stripe, step=0):
    with Image.new('RGB', size, 'white') as image:
        draw = ImageDraw.Draw(image)
        for left in range(step, size[0], stripe * 2):
            draw.rectangle((left, 0, left + stripe - 1, size[1] - 1), fill='black')
        image.save(path)


def render(issue, images, **options):
    with BytesIO() as output:
        render_group(issue['composition'], images, output, marks=issue.get('composition_marks', []),
                     mark_frame=issue.get('composition_mark_frame'), **options)
        output.seek(0)
        with Image.open(output) as result:
            return result.copy()


def place(issue, layout):
    reanchor_group_mosaics(issue, layout)
    issue['composition'] = layout


def covered(image, layout, index, region=(.15, .25, .65, .65)):
    x, y, w, h = group_mark_frame(layout)
    item = layout['items'][index]
    l, t, r, b = region
    rect = (round((item['x'] + item['w'] * l - x) * image.width / w),
            round((item['y'] + item['h'] * t - y) * image.height / h),
            round((item['x'] + item['w'] * r - x) * image.width / w),
            round((item['y'] + item['h'] * b - y) * image.height / h))
    low, high = image.crop(rect).getextrema()[0]
    assert 80 <= low <= high <= 180, (rect, low, high)
    return low, high


def export_checks(folder):
    path = folder / '条纹.png'
    stripes(path, (2560, 1440), 16)
    images = {'A': (path, []), 'B': (path, [])}
    original = normalize_layout(None, images)
    frame = group_mark_frame(original)
    mask = dict(type='mosaic', x=.05, y=.2, w=.32, h=.5, block=.18)
    arrow = dict(type='arrow', x=.2, y=.97, x2=.8, y2=.97, color='#991122')
    issue = dict(composition=original, composition_marks=[mask, arrow], composition_mark_frame=frame)
    with render(issue, images, high_resolution=False) as editor:
        assert editor.size == (1116, 340)
        covered(editor, original, 0)
    with render(issue, images, max_edge=35) as thumbnail:
        assert max(thumbnail.size) == 35
    with render(issue, images) as export:
        assert export.width > 5120 and export.height > 1440, export.size
        assert export.crop((round(export.width * .6), 500, round(export.width * .95), 1000)).getextrema()[0] == (0, 255)
        print('HD', export.size, 'masked range', covered(export, original, 0))
    moved = deepcopy(original)
    moved['items'][0]['y'] = 420
    place(issue, moved)
    with render(issue, images) as exported:
        assert exported.width * exported.height <= 16_000_000
        print('moved', exported.size, 'masked range', covered(exported, moved, 0))
    reduced = deepcopy(moved)
    reduced['items'][0].update(x=-750, y=-140, w=260, h=146)
    place(issue, reduced)
    with render(issue, images, high_resolution=False) as edited:
        covered(edited, reduced, 0)
    place(issue, original)
    issue = json.loads(json.dumps(issue))
    with render(issue, images) as restored:
        covered(restored, original, 0)
    assert issue['composition_marks'][1] == arrow
    assert mask.get('group_anchor') is None
    # Never bind an existing mask to a second item that crosses it later.
    crossing = deepcopy(original)
    crossing['items'][1]['x'] = crossing['items'][0]['x']
    issue['composition_marks'] = [mask]
    place(issue, crossing)
    place(issue, original)
    assert len(issue['composition_marks']) == 1
    assert issue['composition_marks'][0]['group_anchor'] == original['items'][0]['id']
    # A single mask spanning two images must protect both after they separate.
    issue['composition_marks'] = [dict(mask, w=.88)]
    place(issue, moved)
    assert len(issue['composition_marks']) == 2
    with render(issue, images, high_resolution=False) as output:
        covered(output, moved, 0)
        covered(output, moved, 1)
    overlap = deepcopy(original)
    overlap['items'][0]['x'] = overlap['items'][1]['x']
    for layout in (overlap, moved, original, moved):
        place(issue, layout)
        assert len(issue['composition_marks']) == 2
    with render(issue, images, high_resolution=False) as output:
        covered(output, moved, 0)
        covered(output, moved, 1)
    # Removing a canvas item must not silently drop its mask, including the last item.
    place(issue, {'items': [], 'links': [], 'excluded': ['A', 'B']})
    assert len(issue['composition_marks']) == 2
    place(issue, moved)
    with render(issue, images, high_resolution=False) as output:
        covered(output, moved, 0)
        covered(output, moved, 1)
    manual = AnnotationCanvas._move_mark(issue['composition_marks'][0], .005, .005)
    assert 'group_anchor' not in manual
    print('PASS: original detail, editor and thumbnail dimensions, moving, resizing, overlapping, splitting masks')


def crop_and_metadata_checks(folder):
    path = folder / 'grid.png'
    stripes(path, (600, 240), 2)
    with Image.open(path) as source:
        photo = source.crop((120, 80, 430, 230))
    crop = (120, 80, 310, 150)
    original = (60, 20, 300, 180)
    mask = dict(type='mosaic', x=.08, y=.1, w=.5, h=.6, block=.3)
    projected = project_group_marks([mask], original, crop)
    assert projected[0]['x'] < 0 and projected[0]['y'] < 0
    with _draw_marks(photo, projected) as marked:
        low, high = marked.crop((0, 0, 94, 64)).getextrema()[0]
        assert 95 <= low <= high <= 160
        assert marked.crop((98, 0, 200, 64)).getextrema()[0] == (0, 255)
    assert photo.getextrema()[0] == (0, 255)
    source = folder / 'rotated.jpg'
    target = folder / 'rotated.png'
    metadata = Image.Exif()
    metadata[274] = 6
    metadata[270] = 'synthetic test, do not copy'
    with Image.new('RGB', (220, 110), 'red') as image:
        image.save(source, exif=metadata)
    flatten(source, [mask], target)
    with Image.open(target) as result:
        assert result.size == (110, 220) and not result.getexif()
    print('PASS: clipping preserves remaining mask, unchanged source, orientation and metadata removal')


def fractional_edge_check(folder):
    path = folder / 'fractional.png'
    stripes(path, (1080, 607), 4)
    images = {'A': (path, [])}
    layout = normalize_layout(None, images)
    layout['items'][0].update(x=155.25, y=0, w=171.03, h=96.2)
    for x in (0, 502):
        layout['items'].append(dict(id=str(x), kind='text', x=x, y=0, w=50, h=86, text=''))
    mask = dict(type='mosaic', x=(179.25 + 17.103) / 600, y=.2, w=171.03 * .6 / 600, h=.6, block=.2)
    issue = dict(composition=layout, composition_marks=[mask])
    with render(issue, images) as out:
        # 6x output places the tile at x=1076..2102, so the protected 70% edge
        # is x=1794.2. The original floating-point projection left x=1794 exposed.
        assert out.size == (3600, 865)
        low, high = out.crop((1178, 200, 1795, 650)).getextrema()[0]
        assert 90 <= low <= high <= 165, (low, high)
        print('PASS: subpixel resize at 6x, final protected column', out.getpixel((1794, 400))[0])


def text_checks():
    from unittest.mock import patch

    # The visible clip must match rendering the same label on a larger image.
    for italic in (False, True):
        mark = dict(type='text', text='组图 123456789ABC' * 2 + '\n标注 text\nthird',
                    color='#901120', italic=italic, bold=True, outline=True, size=.12)
        with Image.new('RGB', (1300, 420), 'white') as reference:
            _draw_text(reference, mark, (10, 10), 250)
            for x, y in ((0, 0), (44, 0), (0, 32), (140, 44)):
                with Image.new('RGB', (245, 61), 'white') as tile:
                    _draw_text(tile, mark, (10 - x, 10 - y), 250)
                    expected = reference.crop((x, y, x + tile.width, y + tile.height))
                    diff = ImageChops.difference(tile, expected)
                    # Bicubic sampling after a translated shear can round a channel differently.
                    tolerance = 3 if italic else 0
                    assert max(high for _, high in diff.getextrema()) <= tolerance, (italic, x, y, diff.getextrema())

    original = Image.new
    allocations = []

    def track(mode, size, *a, **kw):
        if mode == 'RGBA':
            assert size[0] * size[1] <= 900 * 500, size
            allocations.append(size)
        return original(mode, size, *a, **kw)

    with Image.new('RGB', (900, 500), 'white') as output, patch.object(Image, 'new', side_effect=track):
        _draw_text(output, dict(text='图' * 240 + '\n文' * 125, size=.16), (0, 0), 500)
        assert allocations and output.getextrema()[1][0] < 255
    print('PASS: normal and italic text clipping, 490-character multiline tile limited to', allocations)


def histories(folder):
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors = []
    root.report_callback_exception = lambda _, error, trace: errors.append(error)
    path = folder / 'shared.png'
    stripes(path, (360, 200), 2)
    images = {'A': (path, []), 'B': (path, [])}
    layout = normalize_layout(None, images)
    issue = dict(composition=layout, composition_marks=[dict(type='mosaic', x=.05, y=.2, w=.32, h=.5, block=.24)])
    try:
        group = GroupCanvas(root, on_change=lambda after: place(issue, after), on_annotate_group=lambda: None)
        group.load('issue-1', layout, images)
        assert not group.annotate_button.winfo_manager()
        group.set_compact(True, group.local_toolbar_host)
        assert group.annotate_button.winfo_manager() == 'pack'
        group.set_compact(False)
        assert not group.annotate_button.winfo_manager()
        moved = deepcopy(layout)
        moved['items'][0]['x'] = -250
        group._commit(moved)
        group.load('issue-2', moved, images)
        assert not group.past and not group.future
        group.load('issue-1', moved, images)
        group.undo()
        assert issue['composition'] == layout
        with render(issue, images) as output:
            covered(output, layout, 0)
        group.redo()
        assert issue['composition'] == moved
        group.selection = ('item', moved['items'][0]['id'])
        group.preview = moved['items'][0]
        group.drag = {'mode': 'move'}
        group.delete_selection()
        assert group.drag is None and group.preview is None
        group._release(SimpleNamespace(x=0, y=0))
        group.undo()
        with render(issue, images) as output:
            covered(output, moved, 0)
        group.redo()
        remaining = {'B': images['B']}
        group.load('issue-1', group.get_layout(), remaining)
        assert not group.past and not group.future
        group.undo()
        assert all(item['file_id'] == 'B' for item in group.layout['items'])
        canvas = AnnotationCanvas(root)
        key = ('issue-1', 'A')
        canvas.load(path, [], history_key=key)
        mask = dict(type='mosaic', x=.2, y=.2, w=.5, h=.5, block=.05)
        canvas._commit([mask])
        canvas.undo()
        canvas.load(path, [], history_key=('issue-2', 'A'))
        assert not canvas.future and not canvas.past
        canvas.load(path, [], history_key=key)
        canvas.redo()
        assert canvas.get_marks() == [mask]
        canvas.gesture = dict(kind='resize')
        canvas.selected = 0
        canvas._delete_selection(None)
        assert not canvas.get_marks() and not canvas.gesture
        canvas.undo()
        canvas.load(path, [mask], editable=False, history_key=key)
        canvas._commit([])
        assert canvas.get_marks() == [mask]
        # A revision can have the same marks/layout as its saved version but a
        # non-empty Redo stack. Explicit discard must invalidate that stack too.
        canvas.load(path, [mask], history_key=key)
        canvas.undo()
        assert canvas.future
        canvas.load(path, [], history_key=('issue-1', 'composition'))
        canvas._commit([mask])
        canvas.undo()
        canvas.load(path, [], history_key=('issue-2', 'A'))
        canvas._commit([mask])
        canvas.undo()
        canvas.forget_history('issue-1')
        assert canvas.future
        for suffix in ('composition', 'A'):
            canvas.load(path, [], history_key=('issue-1', suffix))
            canvas.redo()
            assert not canvas.get_marks() and not canvas.future
        canvas.load(path, [], history_key=('issue-2', 'A'))
        assert canvas.future
        canvas.forget_history('issue-2')
        assert not canvas.future and not canvas.timelines
        keep = group.get_layout()
        after = deepcopy(keep)
        after['items'][0]['x'] += 30
        group._commit(after)
        group.undo()
        group.load('issue-2', keep, remaining)
        group._commit(after)
        group.undo()
        group.forget_history('issue-1')
        assert group.future and 'issue-1' not in group.timelines
        group.forget_history('issue-2')
        group.load('issue-1', keep, remaining)
        assert not group.future and not group.timelines
        # A path replaced by another source must invalidate the cached pixels and Undo.
        assert group._source('B').size == (360, 200)
        stripes(path, (420, 203), 3)
        group.load('issue-1', group.get_layout(), remaining)
        assert group._source('B').size == (420, 203)
        canvas.load(path, [mask], history_key=key)
        assert canvas.source.size == (420, 203) and not canvas.past and not canvas.future
        root.update()
        assert not errors, errors
    finally:
        root.destroy()
    print('PASS: Tk group Undo/Redo across issues, deletion during drag, shared file and replacement isolation')


def workbench(folder):
    """Invisible UI integration. No system hotkeys, clipboard, pinned or visible windows."""
    import tkinter as tk
    from unittest.mock import patch
    from zipfile import ZipFile
    from smoke import load_app
    from storage import export_zip

    main = load_app(APP)
    store = main.Store(folder / 'isolated')
    store.state.update(walkthrough_seen=True, pin=False,
                       collection_batches={'other': {'name': 'test'}})
    paths = [folder / f'stripes-{i}.png' for i in range(2)]
    for i, path in enumerate(paths):
        stripes(path, (1080, 607), 4, i)
    row = store.new_draft([store.add_path(p) for p in paths])
    layout = normalize_layout(None, main.composition_images(store, row['files']))
    row.update(title='test', composition=layout, composition_mark_frame=group_mark_frame(layout),
               composition_marks=[dict(type='mosaic', x=.05, y=.2, w=.32, h=.5, block=.18)])
    store.save_draft(row)
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors = []
    root.report_callback_exception = lambda _, error, trace: errors.append(error)
    with (patch.object(main.ClipboardCache, 'cleanup', return_value=(0, False)),
          patch.object(main.Workbench, 'show_main'), patch.object(main, 'CaptionPin'),
          patch.object(main, 'GlobalCaptureHotkey'), patch.object(main, 'messagebox') as dialogs):
        app = main.Workbench(root, store.directory)
        try:
            root.update()
            dialogs.askyesno.return_value = True
            app.select_issue(app.store.saved_issue(row['id']))
            assert app.composition_markup and app.board.source.size == (1116, 340)
            assert any(widget.cget('text') == '整图标注' for widget in app.file_buttons.winfo_children()
                       if 'text' in widget.keys())

            def check():
                with BytesIO() as data:
                    app.render_current_image(data)
                    data.seek(0)
                    with Image.open(data) as im:
                        covered(im, app.current['composition'], 0)
                    return data.getvalue()

            check()
            app.show_composition()
            group = app.group_board
            moved = group.get_layout()
            moved['items'][0].update(x=-235.43, y=420.56)
            group._commit(moved)
            check()
            resized = group.get_layout()
            resized['items'][0] = group._resize_item(resized['items'][0], 'se', (-20.96, 552.54))
            group._commit(resized)
            assert resized['items'][0]['w'] < 300
            app.show_group_markup()
            expected = check()
            assert app.persist()
            initial = app.active_batch_id
            app.switch_batch('other')
            assert app.active_batch_id == 'other'
            app.show_composition()
            assert not group.past and not group.future
            app.switch_batch(initial)
            app.select_issue(app.store.saved_issue(row['id']))
            assert check() == expected
            app.show_composition()
            group.undo()
            assert app.current['composition'] == moved
            check()
            group.redo()
            assert check() == expected
            app.save_issue()
            saved = main.Store(store.directory).saved_issue(row['id'])
            assert saved['composition'] == resized
            # Verify copied file staging and ZIP bytes match direct output after a reload.
            text, entries = main.make_submission([saved], (), group_output='both')
            assert len(entries) == 1 and 'composition' in entries[0]
            staged, = main.stage_submission(app.store, entries, folder / 'staged', flatten)
            assert staged.read_bytes() == expected
            target = folder / 'result.zip'
            export_zip(app.store, text, entries, target, flatten)
            with ZipFile(target) as bundle:
                assert set(bundle.namelist()) == {staged.name, '提交说明.txt'}
                assert bundle.read(staged.name) == expected
            # Discard a modified description with matching layout and marks but pending Redo.
            group._commit(moved)
            group.undo()
            assert group.future
            app.show_group_markup()
            app.board._commit([])
            app.board.undo()
            assert app.board.future
            app.title_var.set('trial')
            assert app.persist()
            app.discard_queue_draft(app.current)
            assert not app.board.future and not group.future and check() == expected
            assert app.reuse_selected_attachments([(saved, saved['files'][0])], new=True, parent=root)
            file, = app.current['files']
            assert not file['marks'] and app.store.path_for(file).read_bytes() == expected
            root.update()
            assert not dialogs.showerror.called and not errors, (dialogs.showerror.call_args, errors)
        finally:
            app.close(saved=True)
    print('PASS: workbench resize, move, batch return, Undo, save/reload, ZIP, staging, discard and flattened reuse')


if __name__ == '__main__':
    with TemporaryDirectory(dir=HERE, prefix='v12-quality-') as location:
        root_dir = Path(location)
        if '--workbench-only' not in sys.argv:
            export_checks(root_dir)
            crop_and_metadata_checks(root_dir)
            fractional_edge_check(root_dir)
            text_checks()
        if '--ui' in sys.argv:
            histories(root_dir)
        if '--workbench' in sys.argv or '--workbench-only' in sys.argv:
            workbench(root_dir)
