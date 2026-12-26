"""Synthetic privacy regression. python -B -X utf8 v121_solid_qa.py <candidate/app> [--ui]"""
import math
import os
import sys
import subprocess
import tempfile
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile
from PIL import Image, ImageDraw, ImageOps, ImageChops

APP = Path(sys.argv[1]).resolve()
OLD = os.environ.get('ISSUE_DESK_V12_APP')
sys.path.insert(0, str(APP))
import annotation as a
from group_canvas import (group_mark_frame, normalize_layout, project_group_marks,
                          reanchor_group_mosaics, render_group)
from storage import Store, stage_submission, export_zip, make_submission, composition_images
from workspace_backup import restore_copy, create_backup
from documents import prepare_document, render_page

MASK = dict(type='mosaic', x=.216, y=.211, w=.352, h=.446, block=.13, solid=True, color='#000000')
PIXEL = dict(type='mosaic', x=.148, y=.348, w=.66, h=.22, block=.15)
LINE = dict(type='line', x=0, y=.51, x2=1, y2=.51, color='#ffeedd', stroke=.018)
BLACK = ((0, 0),) * 3


def box(mark, size):
    w, h = size
    return (max(0, math.floor(w*mark['x'])), max(0, math.floor(h*mark['y'])),
            min(w, math.ceil(w*(mark['x']+mark['w']))), min(h, math.ceil(h*(mark['y']+mark['h']))))


def verify(data, rect=None, mark=MASK):
    with Image.open(BytesIO(data)) as out:
        assert out.mode == 'RGB' and out.format == 'PNG' and not out.info, (out.mode, out.info.keys())
        rect = rect or box(mark, out.size)
        assert rect[2] > rect[0] and rect[3] > rect[1], rect
        assert out.crop(rect).getextrema() == BLACK, (out.size, rect, out.crop(rect).getextrema())
        assert any(out.getpixel(p) != (0, 0, 0) for p in ((0, 0), (out.width-1, out.height-1)))
        return out.size


def synthetic(path, secret, code=1, alpha=False):
    # The input encodes one of two visibly distinct secrets, with identical exterior.
    size = (813, 457)
    with Image.new('RGBA' if alpha else 'RGB', size, (209, 235, 171)) as im:
        im.paste(secret, box(MASK, size))
        xform = {1:None, 2:0, 3:3, 4:1, 5:5, 6:2, 7:6, 8:4}[code]
        raw = im.copy() if xform is None else im.transpose(Image.Transpose(xform))
        with raw:
            exif = Image.Exif()
            exif[274] = code
            exif[270] = 'PRIVATE-METADATA'
            raw.save(path, exif=exif)
    with Image.open(path) as raw, ImageOps.exif_transpose(raw) as oriented:
        assert oriented.size == size and oriented.getpixel((300, 175))[:3] == secret[:3]
    return path


def flat(path, marks):
    output = BytesIO()
    a.flatten(path, marks, output)
    return output.getvalue()


def compose(layout, images, marks, frame=None, **opts):
    output = BytesIO()
    render_group(layout, images, output, marks=marks, mark_frame=frame, **opts)
    return output.getvalue()


def pair_checks(folder):
    results = []
    for code in range(1, 9):
        paths = [synthetic(folder/f'test{code}_{i}.png', c, code) for i,c in
                 enumerate([(255, 3, 27), (21, 8, 255)])]
        values = [flat(p, [PIXEL, MASK, LINE]) for p in paths]
        assert values[0] == values[1]
        assert verify(values[0]) == (813, 457)
        results.append(values[0])
    assert len(set(results)) == 1
    with Image.new('RGBA', (181, 93), (92, 17, 42, 0)) as trans:
        with a._draw_marks(trans, [MASK]) as marked:
            assert marked.crop(box(MASK, marked.size)).getextrema() == BLACK + ((255, 255),)
    for i, c in enumerate([(255, 11, 18, 75), (4, 11, 254, 173)]):
        src = synthetic(folder/f'alpha{i}.png', c, code=6, alpha=True)
        output = flat(src, [MASK, PIXEL])
        verify(output)
        if i:
            assert output == prior
        prior = output
    print('PASS EXIF 1-8, RGBA, overlapping pixelation and ink, no metadata, exact black, zero outside differences')
    # Arbitrary editor zoom and a second crop project into the same normalized space.
    cropped = project_group_marks([MASK], [0, 0, 813, 457], [218, 110, 424, 345])[0]
    assert cropped['solid'] and cropped['x'] < 0
    recrops = []
    for p in paths:
        with a._read_image(p) as source, source.crop((218, 110, 642, 455)) as cropped_image:
            cropped_image.save(folder/'crop.png')
        recrops.append(flat(folder/'crop.png', [cropped]))
    assert recrops[0] == recrops[1]
    assert verify(recrops[0], mark=cropped) == (424, 345)
    print('PASS partly clipped solid mark after recrop')
    items = [dict(id='i', file_id='a', kind='image', x=18.64, y=-10.6, w=221.4, h=127.3),
             dict(id='j', file_id='b', kind='image', x=311.14, y=-19.3, w=235.1, h=201.8)]
    layout = dict(items=items, links=[])
    other = synthetic(folder/'other.png', (71, 122, 16), code=7)
    frame = group_mark_frame(layout)
    def world(item):
        return [item[k] for k in ('x','y','w','h')]
    overlay = project_group_marks([MASK], world(items[0]), frame)[0]
    count = 0
    for local in [False, True]:
        for opts in [{}, {'high_resolution':False}, {'max_edge':181}, {'max_edge':35}]:
            data = [compose(layout, {'a':(p, [MASK] if local else []), 'b':(other, [])},
                            [] if local else [PIXEL, overlay, LINE], frame, **opts) for p in paths]
            if data[0] != data[1]:
                with Image.open(BytesIO(data[0])) as one, Image.open(BytesIO(data[1])) as two:
                    raise AssertionError((opts, local, ImageChops.difference(one, two).getbbox()))
            with Image.open(BytesIO(data[0])) as im:
                scale = min(1, opts.get('max_edge', 1e6) / max(frame[2:])) if opts else max(
                    max(813/221.4, 457/127.3), max(813/235.1, 457/201.8))
                assert im.size == tuple(round(edge*scale) for edge in frame[2:]), (im.size, scale)
                x,y,w,h = world(items[0])
                x, y = x-frame[0], y-frame[1]
                x0,y0,x1,y1 = [round(v*scale) for v in (x,y,x+w,y+h)]
                l,t,r,b = box(MASK, (x1-x0, y1-y0))
                verify(data[0], (x0+l,y0+t,x0+r,y0+b))
            count += 1
    print('PASS', count, 'local/whole scaled pairs, rotated input, fractional tiles, HD, 1x, 181px and 35px, zero differences')
    # Per-item redactions follow a moved and resized tile, even when crossing another tile.
    issue = dict(composition=deepcopy(layout), composition_marks=[overlay], composition_mark_frame=frame)
    moved = deepcopy(layout)
    moved['items'][0].update(x=-332.4, y=110.7, w=253.91, h=80.61)
    for dest in (moved, layout, moved):
        reanchor_group_mosaics(issue, dest)
        issue['composition'] = dest
        assert issue['composition_marks'][0]['solid']
        mark = project_group_marks(issue['composition_marks'], frame, group_mark_frame(dest))[0]
        pair = [compose(dest, {'a':(p, []), 'b':(other, [])}, issue['composition_marks'], frame) for p in paths]
        assert pair[0] == pair[1]
        verify(pair[0], mark=mark)
    print('PASS layout move, nonuniform resize, undo, redo, exact coverage')


def submission(folder):
    store = Store(folder/'db')
    src = synthetic(folder/'oriented.png', (247, 1, 34), code=6)
    original = src.read_bytes()
    photo = store.add_path(src)
    pdf = folder/'source.pdf'
    with Image.new('RGB',(188,285),'orange') as paper:
        paper.save(pdf)
    doc = store.add_path(pdf)
    converted, pages, cache = prepare_document(pdf, folder/'pages')
    page = store.add_path(render_page(converted, 1, cache), display_name='page.png',
                          document_id=doc['id'], document_storage=doc['storage'], page=1)
    for item in (page, photo):
        item['marks'] = [MASK]
    row = store.new_draft([photo, doc, page])
    row['title'] = 'synthetic'
    store.save_draft(row)
    row = deepcopy(Store(store.directory).saved_issue(row['id']))
    assert row['files'][0]['marks'][0]['solid']
    private = create_backup(store, folder/'private.zip')
    restored = Store(restore_copy(private, folder/'restored'))
    saved = restored.saved_issue(row['id'])
    assert restored.path_for(saved['files'][0]).read_bytes() == original
    assert restored.path_for(saved['files'][1]).read_bytes() == pdf.read_bytes()
    assert saved['files'][2]['marks'][0]['solid']
    for whole in [False, True]:
        if whole:
            row['composition'] = normalize_layout({}, composition_images(store, row['files']))
            row['composition_mark_frame'] = group_mark_frame(row['composition'])
            row['composition_marks'] = [MASK]
            store.save_draft(row)
        for mode in ('auto', 'whole', 'both', 'single'):
            tmp = folder / f'{whole}-{mode}'
            text, entries = make_submission([row], (), group_output=mode)
            files = stage_submission(store, entries, tmp, a.flatten)
            assert len(files) == (1 if whole else 2)
            export_zip(store, text, entries, tmp/'bundle.zip', a.flatten)
            with ZipFile(tmp/'bundle.zip') as z:
                assert z.namelist() == ['提交说明.txt'] + [p.name for p in files]
                for p in files:
                    png = p.read_bytes()
                    assert z.read(p.name) == png and p.suffix == '.png' and png != original
                    assert original not in png and b'PRIVATE-METADATA' not in png and b'%PDF' not in png
                    verify(png)
    print('PASS 8 ZIP + staging plans with EXIF image and PDF page, zero originals, identical attachments')
    print('PASS private backup restores editable marks and original PNG/PDF bytes')
    plain = Store(folder/'plain-store')
    old_item = plain.add_path(src)
    old_item['marks'] = [PIXEL]
    plain.save_draft(plain.new_draft([old_item]))
    create_backup(plain, folder/'plain-candidate.zip')
    if not OLD:
        print('SKIP legacy cross-version test (set ISSUE_DESK_V12_APP to a v1.2 app directory)')
        return
    assert (Path(OLD)/'storage.py').is_file()
    # Produce a genuine legacy backup, isolated in a separate interpreter.
    subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', """
import sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from storage import Store
from workspace_backup import create_backup, restore_copy
from annotation import flatten
import json
d = Path(sys.argv[2])
st=Store(d/'old')
f=st.add_path(d/'oriented.png')
f['marks']=[json.loads(sys.argv[3])]
st.save_draft(st.new_draft([f]))
create_backup(st,d/'legacy.zip')
try:
    restore_copy(d/'private.zip', d/'must-reject')
except ValueError:
    assert not (d/'must-reject').exists()
else:
    raise AssertionError('v1.2 opened a backup with unsupported masks')
restored=Store(restore_copy(d/'plain-candidate.zip',d/'recovered-plain'))
assert restored.issues[0]['files'][0]['marks'] == [json.loads(sys.argv[3])]
flatten(d/'oriented.png', f['marks'], d/'legacy.png')
flatten(d/'oriented.png', [json.loads(sys.argv[4])], d/'baseline.png')
""", str(OLD), str(folder), __import__('json').dumps(PIXEL), __import__('json').dumps(MASK)], check=True)
    legacy = Store(restore_copy(folder/'legacy.zip', folder/'read-legacy'))
    f = legacy.issues[0]['files'][0]
    assert flat(legacy.path_for(f), f['marks']) == (folder/'legacy.png').read_bytes()
    with Image.open(folder/'baseline.png') as old:
        assert old.crop(box(MASK, old.size)).getextrema() != BLACK
    print('PASS v1.2 plain backup both directions, legacy mosaic bytes unchanged, old v1.2 rejects solid backup')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent, prefix='v121-solid-') as temp:
        folder = Path(temp)
        os.environ['ISSUE_DESK_DATA'] = str(folder/'isolated')
        if '--ui' in sys.argv:
            from v121_ui import check
            check(folder, APP)
        else:
            pair_checks(folder)
            submission(folder)
