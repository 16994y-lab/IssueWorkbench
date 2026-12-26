"""Keep redaction decisions and copy staging consistent across all output paths."""

from copy import deepcopy
import hashlib
from pathlib import Path

from i18n import tr


def has_mosaic(marks):
    return any(mark.get('type') == 'mosaic' for mark in marks or ())


def masked_group(issue):
    return has_mosaic(issue.get('composition_marks'))


def image_members(layout):
    return {item['file_id'] for item in layout.get('items', ()) if item['kind'] == 'image'}


def key(attachment):
    return attachment.get('storage', attachment['id']).casefold()


def masks(marks):
    return [m for m in marks or () if m.get('type') == 'mosaic']


def page_key(attachment, siblings, by_digest=False):
    if not (attachment.get('document_id') or attachment.get('document_storage')):
        return None
    if by_digest and attachment.get('document_sha256'):
        return attachment['document_sha256'], attachment.get('page')
    parent = next((f for f in siblings if f['id'] == attachment.get('document_id')), None)
    source = key(parent) if parent else (attachment.get('document_storage') or '').casefold()
    if by_digest and parent and parent.get('sha256'):
        source = parent['sha256']
    return (source, attachment.get('page')) if source else None


def group_mask(layout, marks, frame):
    return (layout, masks(marks), tuple(frame or ())) if has_mosaic(marks) else None


def covers(layer, required, group, individual):
    if layer == 'group':
        if group is None or group[0] != required[0] or group[2] != required[2]:
            return False
        return all(mark in group[1] for mark in required[1])
    return all(mark in individual for mark in required)


class Protection:
    """Require the actual masking layers on all references to a shared asset or page."""

    def source(self, a):
        return (a.get('sha256') if self.by_digest else None) or key(a)

    def __init__(self, records, *, by_digest=False):
        self.by_digest = by_digest
        self.rules = {}
        self.documents = set()
        for issue in records:
            group = group_mask(issue.get('composition'), issue.get('composition_marks'),
                               issue.get('composition_mark_frame'))
            files = issue.get('files', ())
            for a in files:
                individual = masks(a.get('marks'))
                if a['kind'] != 'image' or not (group or individual):
                    continue
                page = page_key(a, files, self.by_digest)
                if page:
                    self.documents.add(page[0])
                for source in (self.source(a), page) if page else (self.source(a),):
                    constraints = self.rules.setdefault(source, {})
                    # A draft with a revised mask supersedes the earlier version of that
                    # layer. Omitting the layer cannot unlock a saved protected original.
                    if group:
                        constraints[(issue.get('id'), a['id'], 'group')] = group
                    if individual:
                        constraints[(issue.get('id'), a['id'], 'image')] = individual

    @classmethod
    def workspace(cls, store, current=None):
        return cls([*store.issues, *store.drafts.values(), *([current] if current else [])])

    def protected(self, attachment, siblings):
        return (self.source(attachment) in self.documents or self.source(attachment) in self.rules
                or page_key(attachment, siblings, self.by_digest) in self.rules)

    def check_entries(self, entries):
        for entry in entries:
            group = None
            if 'composition' in entry:
                group = group_mask(entry['composition'], entry.get('marks'), entry.get('mark_frame'))
                members = image_members(entry['composition'])
                files = entry['files']
                inputs = [a for a in files if a['id'] in members]
            else:
                inputs = [entry['attachment']]
                files = entry.get('siblings', inputs)
            for a in inputs:
                required = [rule for source in (self.source(a), page_key(a, files, self.by_digest))
                            for rule in self.rules.get(source, {}).items()]
                individual = masks(a.get('marks')) if entry.get('rendered', True) else []
                if (self.source(a) in self.documents or
                        any(not covers(layer, value, group, individual)
                            for (_, _, layer), value in required)):
                    raise ValueError(tr('「{name}」在其他版本或组图中有打码，请取消勾选原件或复用打码结果。').format(name=a['name']))


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def source_versions(store, entries):
    sources = {}
    for entry in entries:
        if 'composition' in entry:
            ids = image_members(entry['composition'])
            files = (a for a in entry['files'] if a['id'] in ids)
        else:
            files = (entry['attachment'],)
        for item in files:
            path = store.path_for(item)
            if path not in sources:
                sources[path] = digest(path)
    return sources


def check_duplicate_sources(store, entries):
    """Include legacy files without stored digests in this submission's duplicate check."""
    if not any(has_mosaic(e.get('marks')) or has_mosaic(e.get('attachment', {}).get('marks'))
               or any(has_mosaic(a.get('marks')) for a in e.get('files', ())) for e in entries):
        return
    records, outputs, fingerprints = [], [], {}

    def identify(a):
        name = key(a)
        if name not in fingerprints:
            fingerprints[name] = digest(store.path_for(a)).hex()
        return dict(a, sha256=fingerprints[name])

    for index, entry in enumerate(entries):
        if 'composition' in entry:
            ids = image_members(entry['composition'])
            files = [identify(a) for a in entry['files'] if a['id'] in ids or a['kind'] == 'document']
            records.append(dict(id=index, files=files, composition=entry['composition'],
                                composition_marks=entry['marks'], composition_mark_frame=entry.get('mark_frame')))
            outputs.append(dict(entry, files=files))
        else:
            item = identify(entry['attachment'])
            if item.get('document_id'):
                parent = next((f for f in entry.get('siblings', ()) if f['id'] == item['document_id']), None)
                if parent:
                    item['document_sha256'] = identify(parent)['sha256']
            records.append(dict(id=index, files=[item]))
            outputs.append(dict(entry, attachment=item))
    Protection(records, by_digest=True).check_entries(outputs)


class Staging:
    """Only reuse byte-verified copies. Never mutate a folder the clipboard may still reference."""

    def __init__(self, store, cache):
        self.store, self.cache = store, cache
        self.clear()

    def clear(self):
        self.folder = None
        self.plan = None
        self.versions = {}
        self.written = {}

    def valid(self, versions):
        folder = self.folder
        if (not folder or not folder.is_dir() or folder.is_symlink() or folder.is_junction() or
                not self.cache.safe_root() or folder.name not in self.cache.records or
                self.versions != versions):
            return False
        try:
            if {p.name for p in folder.iterdir()} != self.written.keys():
                return False
            return all(not (folder / name).is_symlink() and digest(folder / name) == value
                       for name, value in self.written.items())
        except OSError:
            return False

    def prepare(self, entries, requested, render):
        entries, requested = list(entries), list(requested)
        if not requested:
            return [], False
        by_name = {e['name']: e for e in entries}
        if len(by_name) != len(entries) or any(by_name.get(e['name']) != e for e in requested):
            raise ValueError(tr('附件发生变化，请重新核对后再复制。'))
        Protection.workspace(self.store).check_entries(entries)
        check_duplicate_sources(self.store, entries)
        # Validate all already-staged sources, even on a partial copy or "copy remaining".
        new_plan = self.plan is not None and self.plan != entries
        previous = [] if new_plan else [e for e in entries if e['name'] in self.written]
        versions = source_versions(self.store, previous)
        invalidated = new_plan or (self.folder is not None and not self.valid(versions))
        if invalidated:
            self.clear()
            previous = []
        if self.folder is None:
            self.folder = self.cache.begin(e['name'] for e in entries)
            self.plan = deepcopy(entries)
        folder = self.folder
        self.cache.touch(folder)
        missing = [e for e in requested if e['name'] not in self.written]
        if missing:
            try:
                before = source_versions(self.store, [*previous, *missing])
                if any(before[p] != v for p, v in self.versions.items()):
                    raise OSError(tr('附件发生变化，请重新核对后再复制。'))
                results = render(missing, folder)
                if before != source_versions(self.store, [*previous, *missing]):
                    raise OSError(tr('附件发生变化，请重新核对后再复制。'))
                self.written.update({p.name: digest(p) for p in results})
                self.versions = before
            except Exception:
                self.clear()
                raise
        return [folder / e['name'] for e in requested], invalidated
