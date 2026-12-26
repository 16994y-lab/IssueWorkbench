"""Round-trip an isolated workspace. Optional hidden UI with all OS integration stubbed."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from PIL import Image


HERE = Path(__file__).resolve().parent
APP = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith('--') else (
    HERE.parent)
sys.path.insert(0, str(APP))
import workspace_backup as backup
from group_canvas import group_mark_frame, normalize_layout
from prompts import _read_records, _write_records
from storage import Store, composition_images


def require_failure(action, *args):
    try:
        action(*args)
    except (OSError, ValueError):
        return
    raise AssertionError(f'{action.__name__} unexpectedly succeeded')


def snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def synthetic_workspace(folder):
    store = Store(folder / 'source')
    store.state.update(batch_prompts=['default'], active_batch_id='b',
                       collection_batches={'b': {'name': '演示批次', 'target': '合成记录',
                                                  'prompts': ['请逐条检查。']}})
    with Image.new('RGB', (320, 144), 'red') as image:
        screenshot = store.add_image(image)
        image.save(folder / 'example.pdf', 'PDF')
    document = store.add_path(folder / 'example.pdf')
    with Image.new('RGB', (240, 300), 'white') as image:
        page = store.add_image(image)
    page.update(document_id=document['id'], page=1, description='第一页')
    issue = store.new_draft([screenshot, document, page])
    layout = normalize_layout(None, composition_images(store, issue['files']))
    issue.update(title='整图', description='合成说明', batch_id='b', composition=layout,
                 composition_mark_frame=group_mark_frame(layout),
                 composition_marks=[dict(type='mosaic', x=.12, y=.24, w=.24, h=.18, block=.08)])
    saved = store.commit_draft(issue)
    (folder / 'extra.txt').write_text('test', encoding='utf-8')
    extra = store.add_path(folder / 'extra.txt')
    archived = store.new_issue([extra])
    archived['archived'] = True
    draft = store.new_draft(store.reuse_attachments([(archived, extra)]))
    with Image.new('RGB', (15, 15), 'cyan') as image:
        draft['files'].append(store.add_image(image))
    draft['description'] = '独立草稿'
    store.stage_draft(draft)
    revised = deepcopy(saved)
    revised['files'][0]['description'] = '新说明'
    store.stage_draft(revised)
    store.save()
    _write_records(store.directory / backup.PROMPTS,
                   [dict(id='template1', title='模板', body='按照标记处理', scope='issue')])
    for ignored in ('已复制的附件', '本次运行-abcd'):
        subdir = store.directory / ignored
        subdir.mkdir()
        (subdir / 'omitted.png').write_bytes(b'not a backup payload')
    (store.assets / ('f' * 32 + '.bin')).write_bytes(b'orphan')
    return store


def malformed_archives(folder, archive):
    with ZipFile(archive) as z:
        payload = {n: z.read(n) for n in z.namelist()}
    first = next(n for n in payload if n.startswith(backup.ASSETS + '/'))
    failed = folder / 'corrupt.zip'
    count = 0

    def reject(name, data, *, recheck=True, symlink=False):
        nonlocal count
        contents = payload.copy()
        if data is None:
            contents.pop(name)
        else:
            contents[name] = data
        if recheck:
            hashes = {n: dict(bytes=len(s), sha256=sha256(s).hexdigest())
                      for n, s in contents.items() if n != backup.INDEX}
            contents[backup.INDEX] = json.dumps(dict(format=backup.FORMAT, files=hashes)).encode()
        with ZipFile(failed, 'w') as z:
            for key, body in contents.items():
                info = ZipInfo(key)
                if symlink and key == name:
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                z.writestr(info, body)
        require_failure(backup.restore_copy, failed, folder / 'rejected')
        assert not (folder / 'rejected').exists() and not list(folder.glob('恢复-*'))
        count += 1

    reject(first, b'!' + payload[first][1:], recheck=False)
    reject(first, payload[first], symlink=True)
    reject(first, None)
    reject('../escape', b'not allowed')
    reject(backup.ASSETS + '/' + 'f' * 32 + '.bin', b'orphan')
    reject(backup.INDEX, b'{}', recheck=False)
    reject(backup.PROMPTS, b'{}')
    state = json.loads(payload[backup.STATE])
    state['issues'][0]['files'][0]['storage'] = '../escape'
    reject(backup.STATE, json.dumps(state).encode())
    failed.write_bytes(archive.read_bytes()[:-15])
    require_failure(backup.restore_copy, failed, folder / 'rejected')
    assert not (folder / 'escape').exists() and not (folder / 'rejected').exists()
    print('PASS: invalid archives refused without publishing or escaping', count + 1)


def run(folder):
    empty = Store(folder / 'blank')
    empty_copy = backup.restore_copy(backup.create_backup(empty, folder / 'blank.zip'), folder / 'blank-restored')
    assert Store(empty_copy).state == empty.state and not empty.path.exists()
    store = synthetic_workspace(folder)
    before, original = snapshot(store.directory), deepcopy(store.state)
    archive = backup.create_backup(store, folder / 'private.zip')
    good_bytes = archive.read_bytes()
    restored = Store(backup.restore_copy(archive, folder / 'restored'))
    assert restored.state == original
    assert _read_records(restored.directory / backup.PROMPTS) == _read_records(store.directory / backup.PROMPTS)
    names = {a['storage'] for row in (*store.issues, *store.drafts.values()) for a in row['files']}
    assert len(names) == 5
    assert names == {p.name for p in restored.assets.iterdir()}
    for name in names:
        assert (restored.assets / name).read_bytes() == (store.assets / name).read_bytes()
    assert set(p.name for p in restored.directory.iterdir()) == {backup.STATE, backup.PROMPTS, backup.ASSETS}
    with ZipFile(archive) as z:
        assert set(z.namelist()) == {backup.STATE, backup.PROMPTS, backup.INDEX} | {
            backup.ASSETS + '/' + name for name in names}
    print('PASS: blank and complete backups, 2 saved (including archived), 2 drafts, 5 original payloads, prompts')
    require_failure(backup.create_backup, store, store.assets / 'invalid.zip')
    require_failure(backup.restore_copy, archive, restored.directory)
    require_failure(backup.restore_copy, archive, store.directory / 'nested')
    with patch.object(backup.os, 'replace', side_effect=OSError('simulated publish error')):
        require_failure(backup.create_backup, store, archive)
    with patch.object(backup, 'Store', side_effect=OSError('simulated readback error')):
        require_failure(backup.restore_copy, archive, folder / 'rejected')
    bad_copy = Store(folder / 'missing')
    bad_copy.state = deepcopy(store.state)
    require_failure(backup.create_backup, bad_copy, archive)
    with patch.object(backup.shutil, 'disk_usage', return_value=type('Capacity', (), {'free': 0})):
        require_failure(backup.restore_copy, archive, folder / 'rejected')
    malformed_archives(folder, archive)
    assert not list(folder.glob('备份-*')) and not list(folder.glob('恢复-*'))
    assert archive.read_bytes() == good_bytes
    assert store.state == original and snapshot(store.directory) == before
    assert snapshot(restored.directory)[Path(backup.PROMPTS)] == before[Path(backup.PROMPTS)]
    print('PASS: paths, missing files, simulated disk/readback/publish failures, source and prior ZIP unchanged')


def hidden_ui(folder):
    import tkinter as tk
    from smoke import load_app

    folder.mkdir()
    main = load_app(APP)
    store = synthetic_workspace(folder)
    store.state.update(walkthrough_seen=True, pin=False, language='zh')
    store.save()
    archive = folder / 'ui.zip'
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    errors = []
    root.report_callback_exception = lambda _, error, trace: errors.append(error)
    with (patch.object(main.ClipboardCache, 'cleanup', return_value=(0, False)),
          patch.object(main.Workbench, 'show_main'), patch.object(main, 'CaptionPin'),
          patch.object(main, 'GlobalCaptureHotkey'), patch.object(main, 'messagebox') as dialogs,
          patch.object(main, 'filedialog') as picker, patch.object(main.subprocess, 'Popen') as launch,
          patch.object(main.os, 'environ', {'ISSUE_DESK_DATA': str(store.directory)})):
        app = main.Workbench(root, store.directory)
        try:
            root.update()
            dialogs.askokcancel.return_value = False
            picker.asksaveasfilename.return_value = str(archive)
            app.backup_workspace()
            warning = dialogs.askokcancel.call_args.args[1]
            assert '打码前' in warning and '未加密' in warning and '提交包' in warning
            assert not picker.asksaveasfilename.called and not archive.exists()
            dialogs.askokcancel.return_value = True
            with patch.object(app, 'persist', return_value=False):
                app.backup_workspace()
                assert not archive.exists() and not dialogs.showinfo.called
            app.title_var.set('正在编辑')
            editing = app.current['id']
            app.backup_workspace()
            assert dialogs.showinfo.called and archive.is_file() and not dialogs.showerror.called
            state = deepcopy(app.store.state)
            original = snapshot(store.directory)
            picker.askopenfilename.return_value = str(archive)
            picker.askdirectory.return_value = str(store.directory)
            app.restore_workspace()
            assert dialogs.showerror.called and not launch.called
            dialogs.reset_mock()
            picker.askdirectory.return_value = str(folder)
            dialogs.askyesno.return_value = False
            app.restore_workspace()
            copy, = folder.glob('问题收集台-恢复副本-*')
            assert not launch.called and not dialogs.showerror.called
            recovered = Store(copy)
            assert recovered.state == state and recovered.drafts[editing]['title'] == '正在编辑'
            picker.askdirectory.return_value = str(copy)
            app.open_workspace_copy()
            assert launch.call_count == 1
            assert Path(launch.call_args.args[0][-1]) == APP / 'main.pyw'
            assert launch.call_args.kwargs['env'] == {'ISSUE_DESK_DATA': str(copy), 'ISSUE_DESK_RECOVERED': '1'}
            dialogs.askyesno.return_value = True
            picker.askdirectory.return_value = str(folder)
            app.restore_workspace()
            assert launch.call_count == 2 and not dialogs.showerror.called
            second = Path(launch.call_args.kwargs['env']['ISSUE_DESK_DATA'])
            assert second != copy and second.parent == folder and Store(second).state == state
            app.open_workspace_copy(store.directory)
            assert dialogs.showerror.called and launch.call_count == 2
            assert snapshot(store.directory) == original and app.store.state == state
            assert not errors, errors
        finally:
            app.close(saved=True)
    print('PASS: hidden backup/restore controls, cancel, failed persist, pending edits, two new copies, stub launch')


if __name__ == '__main__':
    with TemporaryDirectory(dir=HERE, prefix='v12-backup-') as temporary:
        run(Path(temporary))
        if '--ui' in sys.argv:
            hidden_ui(Path(temporary) / 'ui')
