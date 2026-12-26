"""Inspect the bytes of masked and normal submissions with isolated, synthetic inputs only."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import os
import sys
import tempfile
from zipfile import ZipFile

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
from annotation import flatten
from clipboard_cache import ClipboardCache
from documents import prepare_document, render_page
from group_canvas import normalize_layout, group_mark_frame
from storage import Store, composition_images, make_submission, stage_submission, export_zip, remove_attachment
from submission_guard import Protection, Staging

mask = dict(type='mosaic', x=.11, y=.2, w=.6, h=.45, block=.12)


def reject(fn):
    try:
        fn()
    except (ValueError, OSError):
        return
    raise AssertionError('A protected original was accepted')


def check_bundle(store, cases, mode, folder):
    text, entries = make_submission(cases, ['测试'], group_output=mode, protection=Protection.workspace(store))
    paths = stage_submission(store, entries, folder / 'loose', flatten)
    target = folder / 'delivery.zip'
    export_zip(store, text, entries, target, flatten)
    with ZipFile(target) as z:
        assert z.testzip() is None
        assert z.namelist() == ['提交说明.txt', *[e['name'] for e in entries]]
        assert z.read('提交说明.txt').decode('utf-8-sig') == text
        for path in paths:
            assert z.read(path.name) == path.read_bytes()
    return text, entries, paths


def test_files(workspace):
    store = Store(workspace / 'store')
    src = workspace / 'striped.png'
    with Image.new('RGB', (720, 400), 'white') as image:
        draw = ImageDraw.Draw(image)
        for x in range(0, image.width, 2):
            draw.line((x, 0, x, image.height), fill='black')
        image.save(src)
    sample = workspace / 'extra.txt'
    sample.write_bytes(b'no raw text in a masked group')
    second_src = workspace / 'different.png'
    with Image.new('RGB', (307, 71), 'purple') as im:
        im.save(second_src)
    first, second, attachment = map(store.add_path, [src, second_src, sample])
    pdf = workspace / 'two.pdf'
    if '--word' in sys.argv:
        from docx import Document
        pdf = workspace / 'two.docx'
        doc = Document()
        doc.add_paragraph('Synthetic document, page one')
        doc.add_page_break()
        doc.add_paragraph('PRIVATE: only a masked raster is allowed to leave.')
        doc.save(pdf)
    else:
        with Image.new('RGB', (400, 500), 'white') as page, Image.new('RGB', (400, 500), 'blue') as other:
            ImageDraw.Draw(page).text((50, 110), 'PRIVATE document source', fill='black')
            page.save(pdf, save_all=True, append_images=[other], resolution=120)
    converted, pages, cache = prepare_document(pdf, workspace / 'pages')
    assert pages == 2
    parent = store.add_path(pdf)
    page, page2 = [store.add_path(render_page(converted, i, cache), display_name=f'page-{i}.png',
                                  document_id=parent['id'], document_storage=parent['storage'], page=i)
                   for i in [1, 2]]
    page2['description'] = '独立页面说明'
    files = [first, second, attachment, parent, page, page2]
    issue = store.new_draft(files)
    layout = normalize_layout({}, composition_images(store, files))
    issue['composition'] = layout
    store.save_draft(issue)
    plain = deepcopy(issue)
    for mode in ('single', 'whole', 'both', 'auto'):
        _, entries, paths = check_bundle(store, [plain], mode, workspace / ('plain-'+mode))
        assert pdf.read_bytes() in [p.read_bytes() for p in paths]
        assert sample.read_bytes() in [p.read_bytes() for p in paths]
        assert len(entries) == {'whole': 5, 'both': 7}.get(mode, 6), (mode, len(entries))
        if mode == 'single':
            assert paths[0].read_bytes() == src.read_bytes()
            assert paths[1].read_bytes() == second_src.read_bytes()
    print('PASS', pdf.suffix, 'no masks: all four modes preserve normal images and originals')
    protected = deepcopy(plain)
    protected['files'][5]['marks'] = [mask]
    protected['files'][0]['marks'] = [mask]
    store.save_draft(protected)
    for mode in ('auto', 'single', 'both', 'whole'):
        text, entries, paths = check_bundle(store, [protected], mode, workspace / ('page-'+mode))
        assert text.count('独立页面说明') == 1
        assert all(p.suffix != pdf.suffix and p.read_bytes() != pdf.read_bytes() for p in paths)
        assert paths[-1].name.endswith('2-标注.png')
        assert sample.read_bytes() in [p.read_bytes() for p in paths]
        if mode == 'single':
            with Image.open(paths[0]) as result:
                low, high = result.crop((170, 130, 400, 200)).getextrema()[0]
                assert 100 <= low <= high <= 160, (low, high)
                assert result.crop((0, 0, 50, 50)).getextrema()[0] == (0, 255)
    print('PASS page mask excludes source, single mask pixel coverage, unrelated files retained')
    for duplicate in (src, pdf):
        shadow = store.new_draft([store.add_path(duplicate)])
        reject(lambda: make_submission([protected, shadow], (), group_output='single'))
        old, other = deepcopy(protected), deepcopy(shadow)
        for f in [*old['files'], *other['files']]:
            f.pop('sha256', None)
            f.pop('document_sha256', None)
        _, legacy = make_submission([old, other], (), group_output='single')
        reject(lambda: stage_submission(store, legacy, workspace / 'no-legacy', flatten))
        assert not (workspace / 'no-legacy').exists()
    print('PASS duplicate reimports, including legacy submissions with missing digests')
    old_original = make_submission([plain], (), group_output='single')[1]
    reject(lambda: stage_submission(store, old_original, workspace / 'leak', flatten))
    assert not (workspace / 'leak').exists()
    alias = store.new_draft([dict(page2, id='old-page', storage='other-page-render.png', document_id='other-doc'),
                             dict(parent, id='other-doc')])
    reject(lambda: make_submission([alias], (), protection=Protection.workspace(store)))
    alias['files'].pop()
    reject(lambda: make_submission([alias], (), protection=Protection.workspace(store)))
    individual = deepcopy(protected['files'][0])
    reject(lambda: stage_submission(store, [dict(name='raw.png', attachment=individual, rendered=False)],
                                    workspace / 'wrongrender', flatten))
    marked = deepcopy(plain)
    marked.update(composition_marks=[mask], composition_mark_frame=group_mark_frame(layout))
    store.save_draft(marked)
    unrelated = store.new_draft([store.add_path(sample)])
    for mode in ('auto', 'single', 'both', 'whole'):
        text, entries, paths = check_bundle(store, [marked, unrelated], mode, workspace / ('group-'+mode))
        assert len(paths) == 2 and 'composition' in entries[0] and paths[0].suffix == '.png'
        assert paths[0].read_bytes() != src.read_bytes() and paths[1].read_bytes() == sample.read_bytes()
        assert text.count('独立页面说明') == 1
    print('PASS group mask suppresses source images, excluded files, document + pages in four modes')
    for raw in [dict(first, id='alias1'), dict(parent, id='alias2'), dict(page, id='alias3')]:
        reject(lambda: make_submission([store.new_draft([raw])], (), protection=Protection.workspace(store)))
    other = deepcopy(marked)
    other['id'] = 'alias'
    other['composition_marks'] = [dict(mask, x=.84, w=.05)]
    reject(lambda: make_submission([other], (), protection=Protection.workspace(store)))
    reject(lambda: make_submission([marked], (), protection=Protection.workspace(store, other)))
    single_alias = store.new_draft([dict(first, id='alias1', marks=[dict(mask, x=.9)])])
    reject(lambda: make_submission([single_alias], (), protection=Protection.workspace(store)))
    for a in list(marked['files']):
        if a['kind'] == 'image':
            remove_attachment(marked, a['id'])
    reject(lambda: make_submission([marked], ()))
    print('PASS raw alias, separate page render, other mosaic, stale revision, empty masked layout blocked')
    stage = Staging(store, ClipboardCache(store.directory))
    _, entries = make_submission([unrelated], ())
    def prepare():
        return stage.prepare(entries, entries, lambda batch, folder: stage_submission(store, batch, folder, flatten))
    (one,), change = prepare()
    assert not change
    (same,), change = prepare()
    assert one == same and not change
    raw = store.path_for(unrelated['files'][0])
    stat = raw.stat()
    raw.write_bytes(b'x' * stat.st_size)
    os.utime(raw, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    (two,), change = prepare()
    assert change and one != two and one.read_bytes() == sample.read_bytes() and two.read_bytes() == raw.read_bytes()
    two.write_bytes(b'tampered')
    (three,), change = prepare()
    assert change and three.read_bytes() == raw.read_bytes() and three != two
    (three.parent / 'unexpected.txt').write_bytes(b'unrelated')
    (four,), change = prepare()
    assert change and four != three and list(four.parent.iterdir()) == [four]
    print('PASS immutable staging on same-size/time edit, tamper and unexpected file')


with tempfile.TemporaryDirectory(dir=Path(__file__).parent, prefix='v12-release-check-') as folder:
    test_files(Path(folder))
