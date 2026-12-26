"""Keep only managed output copies and protect files named on the clipboard."""

import json
import os
from pathlib import Path
import re
import tempfile
import time

from native import clipboard_file_paths


FOLDER = re.compile(r'issue-desk-[a-z0-9_]{8}')
LIFETIME = 24 * 60 * 60


class ClipboardCache:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.root = self.directory / '已复制的附件'
        self.index = self.directory / '复制暂存索引.json'
        try:
            records = json.loads(self.index.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            records = {}
        self.records = records if isinstance(records, dict) else {}

    @staticmethod
    def valid_name(name):
        return (isinstance(name, str) and name not in ('', '.', '..') and Path(name).name == name
                and not any(char in name for char in '/\\:'))

    def safe_root(self):
        return not (self.root.is_symlink() or self.root.is_junction()) and self.root.resolve() == (
            self.directory.resolve() / self.root.name)

    def persist(self):
        descriptor, temporary = tempfile.mkstemp(dir=self.directory, prefix='.clipboard-', suffix='.tmp')
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                json.dump(self.records, stream, ensure_ascii=False)
            os.replace(temporary, self.index)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def begin(self, names):
        names = list(dict.fromkeys(names))
        if not names or not all(self.valid_name(name) for name in names):
            raise ValueError('Invalid staging filenames')
        self.root.mkdir(exist_ok=True)
        if not self.safe_root():
            raise OSError('The clipboard staging directory is redirected')
        folder = Path(tempfile.mkdtemp(dir=self.root, prefix='issue-desk-'))
        self.records[folder.name] = {'used': time.time(), 'files': names}
        try:
            self.persist()
        except OSError:
            self.records.pop(folder.name, None)
            folder.rmdir()
            raise
        return folder

    def touch(self, folder):
        record = self.records.get(folder.name)
        if record is None or time.time() - record['used'] < 60:
            return
        record['used'] = time.time()
        self.persist()

    def cleanup(self, *, all_unused=False):
        now = time.time()
        if not self.records or not self.safe_root():
            return 0, False
        candidates = []
        for name, record in self.records.items():
            if (not FOLDER.fullmatch(name) or not isinstance(record, dict)
                    or not isinstance(record.get('used'), (float, int)) or not isinstance(record.get('files'), list)):
                continue
            if all_unused or now - record['used'] >= LIFETIME:
                candidates.append((name, record['files']))
        if not candidates:
            return 0, False
        removed = 0
        completed = []
        with clipboard_file_paths() as files:
            if files is None:
                return 0, True
            active = {Path(os.path.normcase(os.path.abspath(name))) for name in files}
            for name, filenames in candidates:
                folder = self.root / name
                if (folder.is_symlink() or folder.is_junction() or folder.resolve().parent != self.root.resolve()
                        or not all(self.valid_name(filename) for filename in filenames)):
                    continue
                paths = [folder / filename for filename in filenames]
                clipboard_folder = Path(os.path.normcase(os.path.abspath(folder)))
                if any(clipboard_folder.is_relative_to(reference) for reference in active):
                    continue
                if any(Path(os.path.normcase(os.path.abspath(path))) in active for path in paths):
                    continue
                retry = False
                for path in paths:
                    try:
                        if path.is_file() and not path.is_symlink() and path.resolve().parent == folder.resolve():
                            path.unlink()
                            removed += 1
                    except OSError:
                        retry = True
                if not retry:
                    try:
                        folder.rmdir()
                    except OSError:
                        pass  # The user may have added other files to this folder.
                    completed.append(name)
        if completed:
            for name in completed:
                self.records.pop(name, None)
            self.persist()
        return removed, False
