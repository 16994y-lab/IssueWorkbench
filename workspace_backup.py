"""Private, editable ZIP snapshots. Never use the submission or clipboard pipeline."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, LargeZipFile, ZipFile, ZIP_STORED, ZIP_DEFLATED
import zlib

from i18n import tr
from prompts import _read_records
from storage import ASSET_NAME, Store


FORMAT = 'issue-desk-workspace-v1'
SOLID_FORMAT = 'issue-desk-workspace-v1-solid'
INDEX = 'manifest.json'
STATE = '工作草稿.json'
PROMPTS = '常用提示词.json'
ASSETS = '附件'
MAX_INDEX = 8 * 1024 ** 2
MAX_JSON = 64 * 1024 ** 2


def _require(ok):
    if not ok:
        raise ValueError(tr('工作区备份格式错误或校验失败。'))


def _solid_slots(state):
    """Index solid masks without duplicating source data. Layer 0 is the group."""
    slots = []
    drafts = state.get('editor_drafts', {})
    rows = (*state['issues'], *(drafts[key] for key in sorted(drafts)))
    for row_no, row in enumerate(rows):
        layers = [row.get('composition_marks'), *(f.get('marks') for f in row['files'])]
        for layer_no, marks in enumerate(layers):
            for mark_no, mark in enumerate(marks or ()):
                _require(isinstance(mark, dict))
                if 'solid' in mark:
                    _require(mark.get('type') == 'mosaic' and type(mark['solid']) is bool)
                    if mark['solid']:
                        slots.append([row_no, layer_no, mark_no])
    return slots


def _check_masks(manifest, state):
    slots = _solid_slots(state)
    # Older solid snapshots only declared the format, without a per-mask index.
    _require(manifest['format'] == (SOLID_FORMAT if slots else FORMAT))
    if 'solid_slots' in manifest:
        _require(manifest['solid_slots'] == slots)


def _payloads(state):
    """Only actual attachment references count. A detached page's lineage is not a file."""
    names = set()
    for row in (*state['issues'], *state.get('editor_drafts', {}).values()):
        for item in row['files']:
            name = item['storage']
            _require(ASSET_NAME.fullmatch(name) and name == name.rstrip(' .'))
            names.add(f'{ASSETS}/{name}')
    _require(len({n.casefold() for n in names}) == len(names))
    return names


def _transfer(source, sink=None):
    checksum = sha256()
    length = 0
    while block := source.read(1024 * 1024):
        if sink is not None and sink.write(block) != len(block):
            raise OSError(tr('工作区备份写入不完整。'))
        checksum.update(block)
        length += len(block)
    return {'bytes': length, 'sha256': checksum.hexdigest()}


def _entry_map(bundle):
    entries = {}
    for info in bundle.infolist():
        name = info.filename
        _require(name == info.orig_filename and name not in entries and not info.is_dir()
                 and not info.flag_bits & 1 and not info.external_attr & 0x400
                 and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG))
        if name in (STATE, PROMPTS, INDEX):
            _require(info.file_size <= (MAX_INDEX if name == INDEX else MAX_JSON)
                     and info.compress_type in (ZIP_STORED, ZIP_DEFLATED))
        else:
            # Media is stored directly. Reject compressed payloads of arbitrary expansion.
            _require(name.startswith(ASSETS + '/') and ASSET_NAME.fullmatch(name.split('/', 1)[1])
                     and name == name.rstrip(' .') and info.compress_type == ZIP_STORED
                     and info.compress_size == info.file_size)
        entries[name] = info
    _require(INDEX in entries and STATE in entries)
    manifest = json.loads(bundle.read(entries.pop(INDEX)))
    _require(manifest['format'] in (FORMAT, SOLID_FORMAT) and entries.keys() == manifest['files'].keys())
    for name, info in entries.items():
        _require(manifest['files'][name]['bytes'] == info.file_size)
    return manifest


def _verify(archive, stage, *, restore):
    """Verify in a disposable directory. Never extract untrusted paths from the ZIP."""
    try:
        with ZipFile(archive) as bundle:
            manifest = _entry_map(bundle)
            entries = manifest['files']
            needed = sum(item['bytes'] for item in entries.values()) if restore else 0
            if needed > shutil.disk_usage(stage).free:
                raise OSError(tr('恢复位置的可用空间不足。'))
            for name in (STATE, PROMPTS):
                if name in entries:
                    with bundle.open(name) as data, (stage / name).open('xb') as sink:
                        _require(_transfer(data, sink) == entries[name])
            # Reject missing or unreferenced files before writing any attachment.
            snapshot = json.loads((stage / STATE).read_bytes())
            _check_masks(manifest, snapshot)
            assets = _payloads(snapshot)
            del snapshot
            _require(assets == entries.keys() - {STATE, PROMPTS})
            for name in assets:
                with bundle.open(name) as data:
                    if restore:
                        with (stage / name).open('xb') as sink:
                            _require(_transfer(data, sink) == entries[name])
                    else:
                        _require(_transfer(data) == entries[name])
            if restore:
                # Check the materialized bytes again before exposing the new directory.
                for name, check in entries.items():
                    with (stage / name).open('rb') as written:
                        _require(_transfer(written) == check)
            if PROMPTS in entries:
                _read_records(stage / PROMPTS)
            restored = Store(stage).state
            _require(_payloads(restored) == assets)
            _check_masks(manifest, restored)
    except (BadZipFile, LargeZipFile, zlib.error, EOFError, RuntimeError, KeyError,
            TypeError, AttributeError, OverflowError, ValueError) as error:
        raise ValueError(tr('工作区备份格式错误或校验失败。')) from error


def _destination(path):
    path = Path(path)
    _require(path.name and path.name not in ('.', '..') and ':' not in path.name
             and path.name == path.name.rstrip(' .') and not path.is_reserved())
    return path.parent.resolve(strict=True) / path.name


def create_backup(store, target):
    """Snapshot current staged state without calling Store.save or cleaning live assets."""
    target = _destination(target)
    root = store.directory.resolve(strict=True)
    if target.is_relative_to(root) or target.is_symlink() or target.is_junction():
        raise ValueError(tr('请在工作区目录外保存备份。'))
    _require(target.suffix.lower() == '.zip' and store.assets.resolve(strict=True) == root / ASSETS)
    state = json.dumps(store.state, ensure_ascii=False, allow_nan=False).encode('utf-8')
    _require(len(state) <= MAX_JSON)
    snapshot = json.loads(state)
    paths = _payloads(snapshot)
    if os.path.lexists(root / PROMPTS):
        paths.add(PROMPTS)
    records = {}
    with TemporaryDirectory(dir=target.parent, prefix='备份-') as temporary:
        stage = Path(temporary)
        pending = stage / 'workspace.zip'
        with ZipFile(pending, 'x') as bundle:
            bundle.writestr(STATE, state, compress_type=ZIP_DEFLATED)
            records[STATE] = _transfer(BytesIO(state))
            for name in sorted(paths):
                path = root / name
                if path.is_symlink() or path.is_junction() or not path.is_file() or path.resolve() != path:
                    raise OSError(tr('备份所需的文件缺失或路径异常。'))
                before = path.stat()
                _require(name != PROMPTS or before.st_size <= MAX_JSON)
                with path.open('rb') as data, bundle.open(name, 'w', force_zip64=True) as sink:
                    records[name] = _transfer(data, sink)
                after = path.stat()
                if (not before.st_size == after.st_size == records[name]['bytes']
                        or before.st_ino != after.st_ino or before.st_mtime_ns != after.st_mtime_ns):
                    raise OSError(tr('备份期间文件发生变化，请重新备份。'))
            slots = _solid_slots(snapshot)
            manifest = {'format': SOLID_FORMAT if slots else FORMAT, 'files': records}
            if slots:
                manifest['solid_slots'] = slots
            index = json.dumps(manifest, ensure_ascii=False).encode('utf-8')
            _require(len(index) <= MAX_INDEX)
            bundle.writestr(INDEX, index, compress_type=ZIP_DEFLATED)
        _verify(pending, stage, restore=False)
        os.replace(pending, target)
    return target


def restore_copy(archive, destination):
    """Publish a new sibling on the same volume only after validation and Store readback."""
    target = _destination(destination)
    if os.path.lexists(target) or any((parent / STATE).is_file() for parent in target.parents):
        raise ValueError(tr('请选择工作区以外尚不存在的新目录。'))
    with TemporaryDirectory(dir=target.parent, prefix='恢复-') as temporary:
        stage = Path(temporary) / 'workspace'
        (stage / ASSETS).mkdir(parents=True)
        _verify(archive, stage, restore=True)
        if os.path.lexists(target):
            raise FileExistsError(target)
        stage.rename(target)
    return target
