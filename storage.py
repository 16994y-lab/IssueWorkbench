from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from batches import DEFAULT_BATCH_ID, batch_prompts, valid_batch_id
from i18n import tr
from submission_guard import Protection, check_duplicate_sources, has_mosaic, masked_group


IMAGE_TYPES = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.gif', '.tif', '.tiff', '.ico', '.avif'}
DOCUMENT_TYPES = {'.doc', '.docx', '.docm', '.pdf'}
ASSET_NAME = re.compile(r'[a-f0-9]{32}(?:\.[^\\/:*?"<>|\x00-\x1f]+)?\Z', re.IGNORECASE)


def data_directory():
    configured = os.environ.get('ISSUE_DESK_DATA')
    return Path(configured) if configured else Path(os.environ['LOCALAPPDATA']) / '问题收集台'


def clean_filename(value):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', value).strip('. ') or '附件'


def issue_title(issue):
    explicit = issue['title'].strip()
    if explicit:
        return explicit
    description = issue['description'].strip().splitlines()
    if description:
        return description[0][:45]
    composition = issue.get('composition') or {}
    if composition.get('items'):
        return tr(composition_title(composition))
    files = issue['files']
    return files[0]['name'] if files else tr('空草稿')


def composition_title(layout):
    return '流程图' if composition_is_flow(layout) else '截图组图'


def composition_is_flow(layout):
    return bool(layout.get('links') or any(item['kind'] != 'image' for item in layout.get('items', [])))


def issue_has_content(issue):
    return bool(issue['title'].strip() or issue['description'].strip() or issue['files']
                or (issue.get('composition') or {}).get('items'))


def _clear_composition(issue):
    for key in ('composition', 'composition_marks', 'composition_mark_frame'):
        issue.pop(key, None)


def clear_attachments(issue):
    """Clear the attachment side of the working editor without deleting stored files."""
    issue['files'] = []
    _clear_composition(issue)


def remove_attachment(issue, attachment_id):
    """Remove one attachment and its canvas placement from the working editor."""
    attachments = issue['files']
    kept = [attachment for attachment in attachments if attachment['id'] != attachment_id]
    if len(kept) == len(attachments):
        return False
    for item in kept:
        if item.get('document_id') == attachment_id:
            parent = next(f for f in attachments if f['id'] == attachment_id)
            item['document_storage'] = parent['storage']
    issue['files'] = kept
    layout = issue.get('composition') or {}
    items = [item for item in layout.get('items', []) if item.get('file_id') != attachment_id]
    if not items and not (kept and masked_group(issue)):
        _clear_composition(issue)
    else:
        ids = {item['id'] for item in items}
        layout['items'] = items
        layout['links'] = [link for link in layout.get('links', []) if link['from'] in ids and link['to'] in ids]
        layout['excluded'] = [file_id for file_id in layout.get('excluded', []) if file_id != attachment_id]
    return True


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.assets = self.directory / '附件'
        self.assets.mkdir(exist_ok=True)
        self.path = self.directory / '工作草稿.json'
        self.state = self.load()

    def load(self):
        if not self.path.exists():
            return {'issues': [], 'batch_prompts': [], 'pin': True, 'editor_drafts': {}, 'editor_active': None}
        try:
            with self.path.open(encoding='utf-8-sig') as file:
                loaded = json.load(file)
            if not isinstance(loaded, dict) or not isinstance(loaded.get('issues'), list):
                raise ValueError('issues')
            loaded.setdefault('batch_prompts', [])
            loaded.setdefault('pin', True)
            batches = loaded.get('collection_batches', {})
            if not isinstance(batches, dict) or any(not isinstance(batch, dict) for batch in batches.values()):
                raise ValueError('collection_batches')
            for prompts in (loaded['batch_prompts'], *(batch.get('prompts', []) for batch in batches.values())):
                if not isinstance(prompts, list) or not all(isinstance(p, str) for p in prompts):
                    raise ValueError('batch_prompts')
            drafts = loaded.setdefault('editor_drafts', {})
            if not isinstance(drafts, dict) or any(k != draft['id'] for k, draft in drafts.items()):
                raise ValueError('editor_drafts')
            # Cleanup runs after the atomic replace. A malformed queue must
            # never produce an apparent write failure after changes committed.
            cleanup = loaded.get('archive_asset_cleanup', [])
            if not isinstance(cleanup, list) or not all(isinstance(name, str) for name in cleanup):
                raise ValueError('archive_asset_cleanup')
            if len({row['id'] for row in loaded['issues']}) != len(loaded['issues']):
                raise ValueError('duplicate issue ID')
            records = (*loaded['issues'], *drafts.values())
            # A v1.1 draft may already have dropped its original document. The
            # saved record can still supply the source ID for a protected page.
            parents = {}
            for record in records:
                if not isinstance(record['files'], list):
                    raise ValueError('files')
                for item in record['files']:
                    if not ASSET_NAME.fullmatch(item['storage']):
                        raise ValueError('invalid attachment path')
                    for field in ('sha256', 'document_sha256'):
                        if field in item and not re.fullmatch(r'[0-9a-f]{64}', item[field]):
                            raise ValueError('invalid attachment digest')
                    if item['kind'] == 'document':
                        parents[item['id']] = item
                        parents[item['storage'].casefold()] = item
                        # A reused document got a new ID, while the physical
                        # filename still starts with the original attachment ID.
                        parents.setdefault(Path(item['storage']).stem, item)
            for record in records:
                self.bind_page_sources(record['files'], parents)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            # Never replace damaged work with an empty workspace on the next autosave.
            raise OSError(tr('无法读取工作草稿，已保留文件。请检查或从备份恢复：{path}').format(path=self.path)) from error
        return loaded

    def save(self, *, working=None):
        fd, pending = tempfile.mkstemp(dir=self.directory, prefix='草稿-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                try:
                    json.dump(self.state, file, ensure_ascii=False, indent=2, allow_nan=False)
                except (ValueError, TypeError) as error:
                    raise OSError(tr('草稿包含无法保存的内容，已保留原文件。')) from error
                file.write('\n')
            os.replace(pending, self.path)
        finally:
            if os.path.exists(pending):
                os.unlink(pending)
        return self._cleanup_deleted_assets(working=working)

    @staticmethod
    def _attachment_names(records):
        return {name.casefold() for issue in records for attachment in issue.get('files', ())
                if isinstance(name := attachment.get('storage'), str)}

    def schedule_attachment_cleanup(self, attachments, *, retained=()):
        candidates = {name for attachment in attachments
                      if isinstance(name := attachment.get('storage'), str) and ASSET_NAME.fullmatch(name)
                      and name.casefold() not in retained}
        if candidates:
            scheduled = self.state.get('archive_asset_cleanup') or ()
            self.state['archive_asset_cleanup'] = sorted(set(scheduled) | candidates)

    def _restore_cleanup_queue(self, previous):
        if previous is None:
            self.state.pop('archive_asset_cleanup', None)
        else:
            self.state['archive_asset_cleanup'] = previous

    def _cleanup_deleted_assets(self, *, working=None):
        scheduled = self.state.get('archive_asset_cleanup') or []
        if not scheduled:
            return 0
        try:
            root = self.assets.resolve()
            safe_root = root == self.directory.resolve() / self.assets.name
        except (OSError, RuntimeError):
            return len(scheduled)
        references = self._attachment_names([*self.issues, *self.drafts.values()])
        live_references = self._attachment_names([working]) if working else set()
        blocked = []
        deferred = []
        for filename in scheduled:
            if (not isinstance(filename, str) or not ASSET_NAME.fullmatch(filename)
                    or filename.casefold() in references):
                continue
            if filename.casefold() in live_references:
                deferred.append(filename)
                continue
            target = self.assets / filename
            try:
                if safe_root and not target.is_symlink() and target.resolve().parent == root:
                    target.unlink(missing_ok=True)
                else:
                    blocked.append(filename)
            except (OSError, RuntimeError):
                blocked.append(filename)
        self.state['archive_asset_cleanup'] = [*blocked, *deferred]
        return len(blocked)

    @staticmethod
    def bind_page_sources(files, known=None):
        """Remember source identity across removal and across issue-local attachment IDs."""
        parents = {item['id']: item for item in files if item['kind'] == 'document'}
        by_storage = {item['storage'].casefold(): item for item in parents.values()}
        for item in files:
            if 'page' not in item:
                continue
            identifier = item.get('document_id')
            storage = item.get('document_storage', '').casefold()
            parent = parents.get(identifier) or by_storage.get(storage)
            if parent:
                # An original removed and then reused has a new local ID.
                item['document_id'] = parent['id']
            elif known:
                # A parent in a different issue can only supply provenance.
                parent = known.get(storage) or known.get(identifier)
            if parent:
                item['document_storage'] = parent['storage']
                if parent.get('sha256'):
                    item['document_sha256'] = parent['sha256']

    @staticmethod
    def new_draft(attachments=()):
        files = deepcopy(list(attachments))
        Store.bind_page_sources(files)
        return {'id': uuid4().hex, 'title': '', 'description': '', 'files': files,
                'selected': False, 'archived': False}

    def new_issue(self, attachments=()):
        issue = self.new_draft(attachments)
        self.issues.insert(0, issue)
        return issue

    def saved_issue(self, issue_id):
        return next((issue for issue in self.issues if issue['id'] == issue_id), None)

    @staticmethod
    def _editor_snapshot(draft, saved):
        snapshot = deepcopy(draft)
        Store.bind_page_sources(snapshot['files'])
        # Queue state belongs to the saved record. A delayed editor snapshot must
        # not undo an explicit batch move or change a checkbox.
        snapshot['selected'] = saved['selected'] if saved is not None else False
        if saved is not None:
            if 'batch_id' in saved:
                snapshot['batch_id'] = saved['batch_id']
            else:
                snapshot.pop('batch_id', None)
        return snapshot

    def working_copy(self, record):
        saved = self.saved_issue(record['id'])
        if saved is None:
            return deepcopy(self.drafts.get(record['id'], record))
        if saved['archived']:
            return deepcopy(saved)
        return self._editor_snapshot(self.drafts.get(saved['id'], saved), saved)

    def stage_draft(self, draft):
        issue_id = draft['id']
        saved = self.saved_issue(issue_id)
        if draft['archived'] or (saved is not None and saved['archived']):
            return
        staged = self._editor_snapshot(draft, saved)
        if staged == saved:
            self.discard_draft(issue_id)
            return
        previous = self.drafts.get(issue_id)
        if previous:
            self.schedule_attachment_cleanup(previous['files'], retained=self._attachment_names([staged]))
        self.drafts[issue_id] = staged

    def commit_draft(self, draft):
        """Take an independent snapshot for the pending submission list."""
        issue_id = draft['id']
        saved = self.saved_issue(issue_id)
        if draft['archived'] or (saved is not None and saved['archived']):
            raise ValueError('请先将已归档的问题恢复到待提交。')
        if not issue_has_content(draft):
            raise ValueError('写一段说明或添加一个附件即可保存。')
        snapshot = self._editor_snapshot(draft, saved)
        if saved is None:
            saved = snapshot
            self.issues.insert(0, saved)
        else:
            self.schedule_attachment_cleanup(saved['files'], retained=self._attachment_names([snapshot]))
            saved.clear()
            saved.update(snapshot)
        self.discard_draft(issue_id)
        return saved

    def discard_draft(self, issue_id):
        previous = self.drafts.pop(issue_id, None)
        if previous:
            self.schedule_attachment_cleanup(previous['files'])

    def unsaved_edits(self):
        edits = []
        for draft in self.drafts.values():
            saved = self.saved_issue(draft['id'])
            if draft['archived'] or (saved and saved['archived']):
                continue
            if saved:
                if dict(draft, selected=saved['selected']) != saved:
                    edits.append(draft)
            elif issue_has_content(draft):
                edits.append(draft)
        return edits

    def discard_drafts(self, ids):
        """Remove the given draft overlays and reclaim only their unreferenced private files."""
        return self._finish_drafts(set(ids))

    def save_draft(self, draft):
        """Commit this editor revision and its asset-cleanup journal together."""
        self.save_drafts((draft,))

    def save_drafts(self, drafts):
        """Commit the requested revisions together, leaving other drafts intact."""
        drafts = tuple(drafts)
        self._finish_drafts({draft['id'] for draft in drafts}, edits=drafts, keep_editor=True)

    def finish_editor_session(self, *, save_edits):
        edits = [draft for draft in self.unsaved_edits() if issue_has_content(draft)] if save_edits else ()
        return self._finish_drafts(set(self.drafts), edits=edits, reset_editor=True)

    def _finish_drafts(self, ids, *, edits=(), reset_editor=False, keep_editor=False):
        discarded = [draft for identifier, draft in self.drafts.items() if identifier in ids]
        if not discarded and not edits and not reset_editor:
            return 0, 0
        previous_drafts = self.drafts.copy()
        previous_records = self.issues[:]
        edited_records = [(record, deepcopy(record)) for draft in edits
                          if (record := self.saved_issue(draft['id'])) is not None]
        settings = ('editor_active', 'mode', 'archive_asset_cleanup')
        previous_settings = {key: self.state[key] for key in settings if key in self.state}
        try:
            for draft in edits:
                self.commit_draft(draft)
            for draft in discarded:
                self.discard_draft(draft['id'])
            if reset_editor or (not keep_editor and self.state.get('editor_active') in ids):
                self.state['editor_active'] = None
            if reset_editor:
                self.state['mode'] = 'full'
            blocked = self.save()
        except (OSError, ValueError):
            self.issues[:] = previous_records
            for record, previous in edited_records:
                record.clear()
                record.update(previous)
            self.drafts.clear()
            self.drafts.update(previous_drafts)
            for key in settings:
                self.state.pop(key, None)
            self.state.update(previous_settings)
            raise
        return len(discarded), blocked

    def detach_draft(self, draft):
        """Start a new editing group using the working content of a saved group."""
        if self.saved_issue(draft['id']) is None:
            return draft
        self.discard_draft(draft['id'])
        detached = deepcopy(draft)
        detached.update(id=uuid4().hex, selected=False, archived=False)
        return detached

    def _keep_detached_edits(self, issues):
        for issue in issues:
            draft = self.drafts.get(issue['id'])
            if draft and issue_has_content(draft):
                self.stage_draft(self.detach_draft(draft))
            else:
                self.discard_draft(issue['id'])

    def _finished_batch_prompts(self, archived_records):
        """Only a batch whose last pending item AND last draft have left can be cleared."""
        completed = {valid_batch_id(self.state, issue.get('batch_id')) for issue in archived_records}
        for issue in self.issues:
            if not issue['archived']:
                completed.discard(valid_batch_id(self.state, issue.get('batch_id')))
        for draft in self.drafts.values():
            if not draft['archived'] and issue_has_content(draft):
                completed.discard(valid_batch_id(self.state, draft.get('batch_id')))
        # Do not create an empty prompts key on a batch during a failed write.
        batches = self.state.get('collection_batches', {})
        for batch in completed:
            if batch == DEFAULT_BATCH_ID or batches[batch].get('prompts'):
                yield batch_prompts(self.state, batch)

    def _set_archive_state(self, ids, archived, clear_prompts=False, batch_id=None):
        selected_ids = set(ids)
        records = [issue for issue in self.issues if issue['id'] in selected_ids and issue['archived'] != archived]
        if batch_id is not None:
            records = [issue for issue in records if valid_batch_id(self.state, issue.get('batch_id')) == batch_id]
        if not records:
            return []
        selection = [(issue, issue['selected']) for issue in records]
        drafts = self.drafts.copy()
        previous_cleanup = self.state.get('archive_asset_cleanup')
        cleared = []
        if archived:
            self._keep_detached_edits(records)
        for issue in records:
            issue['archived'] = archived
            issue['selected'] = False
        if archived and clear_prompts:
            for prompts in self._finished_batch_prompts(records):
                cleared.append((prompts, prompts[:]))
                prompts.clear()
        try:
            self.save()
        except OSError:
            for issue, selected in selection:
                issue['archived'] = not archived
                issue['selected'] = selected
            self.drafts.clear()
            self.drafts.update(drafts)
            self._restore_cleanup_queue(previous_cleanup)
            for prompts, previous in cleared:
                prompts[:] = previous
            raise
        return records

    def archive_issues(self, ids, *, clear_prompts=False, batch_id=None):
        return self._set_archive_state(ids, True, clear_prompts=clear_prompts, batch_id=batch_id)

    def restore_issues(self, ids):
        return self._set_archive_state(ids, False)

    def move_issues(self, ids, *, source, target, archived, working=None):
        """Move saved issues and their unsaved edits without changing archive state."""
        if source == target or valid_batch_id(self.state, target) != target:
            return []
        selected_ids = set(ids)
        records = [issue for issue in self.issues if issue['id'] in selected_ids and issue['archived'] == archived
                   and valid_batch_id(self.state, issue.get('batch_id')) == source]
        if not records:
            return []
        drafts = [draft for issue in records if (draft := self.drafts.get(issue['id'])) is not None]
        previous = [(item, item.get('batch_id'), item['selected']) for item in records + drafts]
        previous_editor = self.state.get('editor_active')
        moved_ids = {issue['id'] for issue in records}
        for item, _, _ in previous:
            if target == DEFAULT_BATCH_ID:
                item.pop('batch_id', None)
            else:
                item['batch_id'] = target
            item['selected'] = False
        if previous_editor in moved_ids:
            self.state['editor_active'] = None
        try:
            self.save(working=working)
        except OSError:
            for item, prior_batch, selected in previous:
                if prior_batch is None:
                    item.pop('batch_id', None)
                else:
                    item['batch_id'] = prior_batch
                item['selected'] = selected
            if previous_editor in moved_ids:
                self.state['editor_active'] = previous_editor
            raise
        return records

    def delete_archived(self, ids, *, working=None):
        """Commit removal of selected archived records before reclaiming their private asset copies."""
        selected_ids = set(ids)
        records = [issue for issue in self.issues if issue['archived'] and issue['id'] in selected_ids]
        if not records:
            return 0, 0
        archived_ids = {issue['id'] for issue in records}
        previous_records = self.issues[:]
        previous_drafts = self.drafts.copy()
        previous_cleanup = self.state.get('archive_asset_cleanup')
        self._keep_detached_edits(records)
        self.issues[:] = [issue for issue in self.issues if issue['id'] not in archived_ids]
        self.schedule_attachment_cleanup(attachment for issue in records for attachment in issue['files'])
        try:
            blocked = self.save(working=working if working and not working['archived'] else None)
        except OSError:
            self.issues[:] = previous_records
            self.drafts.clear()
            self.drafts.update(previous_drafts)
            self._restore_cleanup_queue(previous_cleanup)
            raise
        return len(records), blocked

    def _record_digest(self, attachment):
        """Fingerprint newly imported bytes once. Opening older work never scans the asset library."""
        from submission_guard import digest
        attachment['sha256'] = digest(self.path_for(attachment)).hex()

    def add_path(self, path, *, display_name=None, document_id=None, page=None, document_storage=None,
                 document_sha256=None):
        source = Path(path)
        if not source.is_file():
            raise OSError(f'找不到文件：{source.name}')
        suffix = source.suffix.lower()
        kind = 'image' if suffix in IMAGE_TYPES else 'document' if suffix in DOCUMENT_TYPES else 'file'
        attachment = self.new_attachment(display_name or source.name, suffix, kind)
        try:
            shutil.copyfile(source, self.path_for(attachment))
            self._record_digest(attachment)
        except OSError:
            self.schedule_attachment_cleanup((attachment,))
            raise
        if document_id:
            attachment.update(document_id=document_id, page=page)
            if document_storage:
                attachment['document_storage'] = document_storage
            if document_sha256:
                attachment['document_sha256'] = document_sha256
        return attachment

    def reuse_attachments(self, selections, *, destination=()):
        """Reuse stored originals with fresh, issue-local attachment identities."""
        selections = list(selections)
        destination = list(destination)
        origins = {id(issue): issue for issue, _ in selections}
        protection = Protection([*self.issues, *self.drafts.values(), *origins.values(), {'files': destination}])
        by_storage = {item['storage'].casefold(): item for item in destination}
        additions = {}
        requested = {}

        def reuse(original, siblings):
            storage = original['storage']
            key = storage.casefold()
            if key in by_storage:
                return by_storage[key]
            if has_mosaic(original.get('marks')) or protection.protected(original, siblings):
                raise OSError(tr('「{name}」存在打码，请复用已遮挡的图片，不能直接复用原件。').format(name=original['name']))
            path = self.path_for(original)
            if (not ASSET_NAME.fullmatch(storage) or path.is_symlink() or not path.is_file()
                    or path.resolve().parent != self.directory.resolve() / self.assets.name):
                raise OSError(tr('这份本地附件已不可用：{name}').format(name=original['name']))
            item = self.new_attachment(original['name'], '', original['kind'])
            item['storage'] = storage
            for field in ('sha256', 'document_sha256'):
                if original.get(field):
                    item[field] = original[field]
            by_storage[key] = additions[key] = item
            return item

        for issue, original in selections:
            key = original['storage'].casefold()
            if key in requested or (key in by_storage and key not in additions):
                continue
            requested[key] = item = reuse(original, issue['files'])
            if 'page' not in original:
                continue
            document = next((file for file in issue['files']
                             if file['id'] == original.get('document_id') and file['kind'] == 'document'), None)
            if document is not None:
                parent = reuse(document, issue['files'])
                item.update(document_id=parent['id'], document_storage=parent['storage'], page=original['page'])
            elif original.get('document_storage'):
                # Do not silently reattach a removed original.
                item.update(document_storage=original['document_storage'], page=original['page'])
        # Attach retained pages to originals already in the destination without
        # changing the destination itself until the entire selection succeeds.
        parents = [item for item in destination if item['kind'] == 'document']
        self.bind_page_sources([*parents, *additions.values()])
        # The files explicitly picked should stay first, even when a page needs its source document.
        return [*requested.values(), *(item for key, item in additions.items() if key not in requested)]

    def add_image(self, image):
        stamp = datetime.now().strftime('%m%d-%H%M%S')
        attachment = self.new_attachment(f'截图-{stamp}.png', '.png', 'image')
        try:
            image.save(self.path_for(attachment), format='PNG')
            self._record_digest(attachment)
        except OSError:
            self.schedule_attachment_cleanup((attachment,))
            raise
        return attachment

    @staticmethod
    def new_attachment(name, suffix, kind):
        asset_id = uuid4().hex
        return {'id': asset_id, 'name': name, 'storage': asset_id + suffix, 'kind': kind, 'marks': []}

    def path_for(self, attachment):
        return self.assets / attachment['storage']

    @property
    def issues(self):
        return self.state['issues']

    @property
    def drafts(self):
        return self.state['editor_drafts']


def has_group_output(issue):
    layout = issue.get('composition') or {}
    items = layout.get('items', ())
    return bool(items and (len(items) > 1 or issue.get('composition_marks') or composition_is_flow(layout)))


def make_submission(issues, prompts, *, merge_groups=False, separate_marked_groups=False, group_output='auto',
                    protection=None):
    issues = list(issues)
    protection = protection or Protection(issues)
    entries = []
    sections = []
    has_notes = False
    for issue_index, issue in enumerate(issues, 1):
        files_by_id = {item['id']: item for item in issue['files']}
        first = len(entries)
        layout = issue.get('composition') or {}
        marks = issue.get('composition_marks') or []
        include_group = (composition_is_flow(layout) or (bool(marks) and not separate_marked_groups)
                         or (merge_groups and not marks and len(layout.get('items', [])) > 1))
        if group_output != 'auto':
            include_group = has_group_output(issue) and (group_output in ('whole', 'both')
                            or not any(file['kind'] == 'image' for file in issue['files']))
        # A mosaic on the composition lives in canvas coordinates, never on its source files.
        # Neither an output-mode override nor a document-page exception can undo it.
        private = masked_group(issue)
        if private:
            if not layout.get('items'):
                raise ValueError(tr('打码组图已没有可输出的画布内容，请先检查组图。'))
            include_group = True
        protected_parents = {item['document_id'] for item in issue['files']
                             if item.get('document_id') and has_mosaic(item.get('marks'))}
        grouped = set()
        if layout.get('items') and include_group:
            grouped = {item.get('file_id') for item in layout['items'] if item['kind'] == 'image'}
            suffix = '-整图标注' if marks else ''
            entries.append({'name': f'{first + 1:02d}-{composition_title(layout)}{suffix}.png',
                            'composition': layout, 'files': issue['files'], 'context': '',
                            'marks': marks, 'mark_frame': issue.get('composition_mark_frame')})
        for attachment in issue['files']:
            if private or attachment['id'] in protected_parents:
                continue
            if group_output != 'both' and attachment['id'] in grouped and not attachment.get('document_id'):
                continue
            number = len(entries) + 1
            name = Path(clean_filename(attachment['name']))
            rendered = attachment['kind'] == 'image' and bool(attachment['marks'])
            # Limit the stem so export works in nested Windows folders as well.
            name = (name.stem[:85] + '-标注.png') if rendered else (name.stem[:85] + name.suffix)
            name = f'{number:02d}-{name}'
            original = files_by_id.get(attachment.get('document_id'))
            context = (tr('《{name}》第 {page} 页').format(name=original['name'], page=attachment['page'])
                       if original else '')
            entry = {'name': name, 'attachment': attachment, 'rendered': rendered, 'context': context}
            if attachment.get('document_id'):
                entry['siblings'] = issue['files']
            entries.append(entry)
        refs = []
        notes = []
        for number, entry in enumerate(entries[first:], first + 1):
            reference = tr('附件 {number}「{name}」').format(number=number, name=entry['name'])
            refs.append(tr('{reference}（{context}）').format(reference=reference, context=entry['context'])
                        if entry['context'] else reference)
            if 'attachment' in entry:
                description = entry['attachment'].get('description', '').strip()
                if description:
                    notes.append(tr('{reference} 的说明：').format(reference=reference) + '\n' + description)
            elif grouped and (private or group_output != 'both'):
                notes.extend(group_attachment_notes(reference, layout, files_by_id, include_pages=private))
        lines = [text.strip() for text in (issue['title'], issue['description']) if text.strip()]
        has_notes = has_notes or bool(lines or notes or any(file['kind'] != 'image' for file in issue['files']))
        if refs:
            lines.append(tr('对应附件：') + tr('、').join(refs))
        lines.extend(notes)
        if lines:
            sections.append(f'{issue_index}. ' + '\n'.join(lines))
    protection.check_entries(entries)
    if protection.rules or any(masked_group(issue) for issue in issues):
        Protection(issues, by_digest=True).check_entries(entries)
    head = '\n'.join(prompts).strip()
    if not head and not has_notes:
        return '', entries
    return '\n\n'.join([head or tr('请按下面的问题逐条处理。'), *sections]), entries


def group_attachment_notes(reference, layout, files_by_id, *, include_pages=False):
    sources = []
    for item in layout['items']:
        attachment = files_by_id.get(item.get('file_id'))
        # Document pages retain a separate entry, so their note appears with that entry.
        if item['kind'] == 'image' and attachment and (include_pages or not attachment.get('document_id')):
            description = attachment.get('description', '').strip()
            if description:
                sources.append((item, attachment['name'], description))
    if not sources:
        return []
    from group_canvas import group_mark_frame
    left, top, width, height = group_mark_frame(layout)
    notes = []
    for item, name, description in sources:
        x = round(100 * (item['x'] + item['w'] / 2 - left) / width)
        y = round(100 * (item['y'] + item['h'] / 2 - top) / height)
        label = tr('{reference} 内的「{name}」（中心约在横向 {x}%、纵向 {y}%）：').format(
            reference=reference, name=name, x=x, y=y)
        notes.append(label + '\n' + description)
    return notes


def composition_images(store, attachments):
    return {attachment['id']: (store.path_for(attachment), attachment['marks'])
            for attachment in attachments if attachment['kind'] == 'image'}


def stage_submission(store, entries, folder, flatten):
    Protection.workspace(store).check_entries(entries)
    check_duplicate_sources(store, entries)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    created = []
    for entry in entries:
        target = folder / entry['name']
        if 'composition' in entry:
            from group_canvas import render_group
            render_group(entry['composition'], composition_images(store, entry['files']), target,
                         marks=entry.get('marks'), mark_frame=entry.get('mark_frame'))
        else:
            attachment = entry['attachment']
            source = store.path_for(attachment)
            if entry['rendered']:
                flatten(source, attachment['marks'], target)
            else:
                shutil.copyfile(source, target)
        created.append(target)
    return created


def export_zip(store, text, entries, target, flatten):
    target = Path(target)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='提交包-') as scratch:
        staged = stage_submission(store, entries, Path(scratch) / 'attachments', flatten)
        write_submission_zip(text, staged, target)


def write_submission_zip(text, staged, target):
    """Package precisely the same verified files that are offered for copying."""
    target = Path(target)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix='导出-') as scratch:
        pending = Path(scratch) / 'draft.zip'
        with ZipFile(pending, 'w', compression=ZIP_DEFLATED) as bundle:
            if text.strip():
                bundle.writestr('提交说明.txt', text.encode('utf-8-sig'))
            for path in staged:
                bundle.write(path, path.name)
        os.replace(pending, target)
