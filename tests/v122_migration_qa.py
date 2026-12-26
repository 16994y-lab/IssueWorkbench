"""Synthetic migration checks. Run python -B tests/v122_migration_qa.py [app-directory]."""
from copy import deepcopy
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from zipfile import ZipFile

from PIL import Image

APP = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import workspace_backup as backup
from annotation import flatten
from group_canvas import group_mark_frame, normalize_layout
from storage import Store, composition_images, export_zip, make_submission, stage_submission
from submission_guard import Staging

PIXEL = dict(type='mosaic', x=.04, y=.04, w=.14, h=.12, block=.14)
SOLID = dict(type='mosaic', x=.25, y=.25, w=.35, h=.4, block=.1, solid=True, color='#000000')


def synthetic(folder):
    store = Store(folder)
    with Image.new('RGB', (320, 160), 'skyblue') as image:
        # Ordinary pixelation preserves this uniform color, solid redaction must not.
        image.paste((230, 110, 42), (80, 40, 192, 104))
        photo = store.add_image(image)
    photo['marks'] = [PIXEL, SOLID]
    store.save_draft(store.new_draft([photo]))
    files = []
    for color in ('teal', 'navy'):
        with Image.new('RGB', (140, 140), color) as image:
            files.append(store.add_image(image))
    layout = normalize_layout({}, composition_images(store, files))
    draft = store.new_draft(files)
    draft.update(composition=layout, composition_mark_frame=group_mark_frame(layout),
                 composition_marks=[PIXEL, SOLID])
    store.stage_draft(draft)
    store.state['batch_prompts'] = ['Synthetic batch']
    store.save()
    return store


def convert(source, dest, case):
    """Simulate a converter that recalculates file checksums, even for inconsistent state."""
    with ZipFile(source) as archive:
        data = {name: archive.read(name) for name in archive.namelist()}
    index = json.loads(data[backup.INDEX])
    state = json.loads(data[backup.STATE])
    marks = state['issues'][0]['files'][0]['marks']
    group = next(iter(state['editor_drafts'].values()))['composition_marks']
    if case == 'legacy':
        assert index.pop('solid_slots') == [[0, 1, 1], [1, 0, 1]]
    elif case == 'lost_all':
        marks[1].pop('solid')
        group[1].pop('solid')
    elif case == 'wrong_format':
        index['format'] = backup.FORMAT
    elif case == 'invalid_flag':
        marks[1]['solid'] = 0
    elif case == 'lost_image':
        marks[1].pop('solid')
    elif case == 'lost_group':
        group[1].pop('solid')
    elif case == 'moved_flag':
        marks[0]['solid'] = marks[1].pop('solid')
    else:
        raise AssertionError(case)
    payload = data[backup.STATE] = json.dumps(state, ensure_ascii=False).encode()
    index['files'][backup.STATE] = dict(bytes=len(payload), sha256=sha256(payload).hexdigest())
    data[backup.INDEX] = json.dumps(index).encode()
    with ZipFile(dest, 'x') as archive:
        for name, content in data.items():
            archive.writestr(name, content)
    return dest


def check_submission(store, group):
    rows = list(store.drafts.values()) if group else store.issues
    text, entries = make_submission(rows, store.state['batch_prompts'])
    assert len(entries) == 1 and ('composition' in entries[0]) == group
    name = 'group' if group else 'single'
    cache = Mock()
    cache.begin.return_value = store.directory / name
    paths, invalid = Staging(store, cache).prepare(
        entries, entries, lambda batch, folder: stage_submission(store, batch, folder, flatten))
    assert not invalid and len(paths) == 1
    path = paths[0]
    bundle = store.directory / f'{name}.zip'
    export_zip(store, text, entries, bundle, flatten)
    with ZipFile(bundle) as archive:
        assert archive.namelist() == ['提交说明.txt', path.name]
        assert archive.read(path.name) == path.read_bytes()
    with Image.open(path) as image:
        assert image.format == 'PNG' and image.mode == 'RGB'
        box = (math.floor(.25 * image.width), math.floor(.25 * image.height),
               math.ceil(.60 * image.width), math.ceil(.65 * image.height))
        assert image.crop(box).getextrema() == ((0, 0),) * 3
        assert image.getpixel((image.width - 1, image.height - 1)) != (0, 0, 0)


def snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob('*') if p.is_file()}


def run(folder):
    source = synthetic(folder / 'synthetic')
    indexed = backup.create_backup(source, folder / 'indexed.zip')
    legacy = convert(indexed, folder / 'legacy.zip', 'legacy')
    for path in (indexed, legacy):
        active = Store(backup.restore_copy(path, folder / path.stem))
        assert active.state == source.state
        check_submission(active, False)
        check_submission(active, True)
    print('PASS indexed and unindexed restores, mixed masks, single/group staged PNG = ZIP PNG')

    ordinary = Store(folder / 'ordinary')
    with Image.new('RGB', (80, 80), 'cyan') as image:
        item = ordinary.add_image(image)
    item['marks'] = [PIXEL]
    ordinary.save_draft(ordinary.new_draft([item]))
    plain = backup.create_backup(ordinary, folder / 'plain.zip')
    with ZipFile(plain) as archive:
        manifest = json.loads(archive.read(backup.INDEX))
        assert set(manifest) == {'files', 'format'} and manifest['format'] == backup.FORMAT
    assert Store(backup.restore_copy(plain, folder / 'plain')).state == ordinary.state
    print('PASS ordinary pixelation retains the original manifest format')

    before, files = deepcopy(active.state), snapshot(active.directory)
    for case in ('lost_all', 'wrong_format', 'invalid_flag', 'lost_image', 'lost_group', 'moved_flag'):
        original = legacy if case in ('lost_all', 'wrong_format', 'invalid_flag') else indexed
        bad = convert(original, folder / f'{case}.zip', case)
        target = folder / 'rejected'
        try:
            backup.restore_copy(bad, target)
        except ValueError:
            pass
        else:
            raise AssertionError(f'Accepted inconsistent backup: {case}')
        assert not target.exists() and not list(folder.glob('恢复-*'))
        assert snapshot(active.directory) == files
        assert active.state == before == Store(active.directory).state
        print('PASS rejected', case, 'without changing the active workspace or staged files')


if __name__ == '__main__':
    with TemporaryDirectory() as temp:
        run(Path(temp))
