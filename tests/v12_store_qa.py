"""Exercise storage contracts with disposable records only. No desktop or clipboard."""

from copy import deepcopy
import hashlib
from io import BytesIO
import json
from pathlib import Path
from random import Random
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SOURCE = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else (
    HERE.parent)
sys.path.insert(0, str(SOURCE))

from annotation import flatten
from clipboard_cache import ClipboardCache
from documents import prepare_document, render_page
from storage import Store, export_zip, make_submission, remove_attachment, stage_submission
from submission_guard import Protection, Staging

Workbench = runpy.run_path(str(SOURCE / 'main.pyw'), run_name='isolated_qa')['Workbench']
MASK = dict(type='mosaic', x=.1, y=.3, w=.35, h=.4, block=.05)


def striped():
    image = Image.new('RGB', (400, 200), 'white')
    draw = ImageDraw.Draw(image)
    for x in range(44, 174, 4):
        draw.rectangle((x, 65, x + 1, 130), fill='black')
    return image


def stripe_pixels(raw):
    with Image.open(BytesIO(raw)) as image:
        width, height = image.size
        box = (round(width * .12), round(height * .36), round(width * .42), round(height * .63))
        return image.convert('RGB').crop(box).tobytes()


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(dir=HERE, prefix='v12-store-')
        self.addCleanup(self.scratch.cleanup)
        self.folder = Path(self.scratch.name)
        self.store = Store(self.folder / 'test-data')
        self.store.state.update(batch_prompts=['default prompt'], collection_batches={
            'one': {'name': 'A', 'prompts': ['first']},
            'two': {'name': 'B', 'prompts': ['second']},
            'empty': {'name': 'C'},
        })
        self.batches = self.store.state['collection_batches']

    def issue(self, batch='one', files=()):
        item = self.store.new_issue(files)
        item.update(title='synthetic issue', selected=True)
        if batch:
            item['batch_id'] = batch
        return item

    def photo(self):
        with Image.new('RGB', (64, 48), '#fe9348') as image:
            return self.store.add_image(image)

    def reload(self):
        return Store(self.store.directory)

    def submission(self, issue):
        return make_submission([deepcopy(issue)], [], protection=Protection.workspace(self.store))

    def zip_contents(self, issue):
        target = self.folder / 'check.zip'
        text, entries = self.submission(issue)
        export_zip(self.store, text, entries, target, flatten)
        with ZipFile(target) as archive:
            return {name: archive.read(name) for name in archive.namelist() if not name.endswith('.txt')}

    def failed_write(self, action):
        before = deepcopy(self.store.state)
        original = self.store.path.read_bytes()
        with patch('storage.os.replace', side_effect=PermissionError('fixture')):
            with self.assertRaises(OSError):
                action()
        self.assertEqual(self.store.state, before)
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertFalse(list(self.store.directory.glob('*.tmp')))

    def test_archive_scope_and_repeat(self):
        a, b = self.issue(), self.issue()
        other = self.issue('two')
        self.store.save()
        self.store.archive_issues([a['id'], other['id']], batch_id='one', clear_prompts=True)
        self.assertFalse(other['archived'])
        self.assertEqual(self.batches['one']['prompts'], ['first'])
        self.assertEqual(self.store.archive_issues([a['id']], clear_prompts=True), [])
        self.assertEqual(self.reload().state['collection_batches']['one']['prompts'], ['first'])
        self.store.archive_issues([b['id']], clear_prompts=True)
        self.assertEqual(self.batches['one']['prompts'], [])
        self.assertEqual(self.batches['two']['prompts'], ['second'])
        self.assertEqual(self.store.state['batch_prompts'], ['default prompt'])
        self.store.archive_issues([other['id']], clear_prompts=False)
        self.assertEqual(self.batches['two']['prompts'], ['second'])

    def test_draft_blocks_clear_only_in_own_batch(self):
        a, b, d = self.issue(), self.issue('two'), self.issue(None)
        empty = self.store.new_draft()
        self.store.stage_draft(empty)
        active = self.store.new_draft([self.photo()])
        active['batch_id'] = 'two'
        self.store.stage_draft(active)
        self.store.archive_issues([a['id'], b['id'], d['id']], clear_prompts=True)
        persisted = self.reload().state
        self.assertEqual(persisted['batch_prompts'], [])
        self.assertEqual(persisted['collection_batches']['one']['prompts'], [])
        self.assertEqual(persisted['collection_batches']['two']['prompts'], ['second'])
        self.assertIn(active['id'], persisted['editor_drafts'])

    def test_archive_detaches_edits_and_keeps_shared_assets(self):
        file = self.photo()
        a = self.issue(files=[file])
        revision = self.store.working_copy(a)
        revision['description'] = 'kept draft'
        self.store.stage_draft(revision)
        self.store.save()
        self.failed_write(lambda: self.store.archive_issues([a['id']], batch_id='one', clear_prompts=True))
        self.store.archive_issues([a['id']], batch_id='one', clear_prompts=True)
        draft, = self.store.drafts.values()
        self.assertNotEqual(draft['id'], a['id'])
        self.assertEqual(draft['description'], 'kept draft')
        self.assertEqual(self.batches['one']['prompts'], ['first'])
        self.failed_write(lambda: self.store.delete_archived([a['id']]))
        self.store.delete_archived([a['id']])
        self.assertTrue(self.store.path_for(file).is_file())
        self.assertIn(draft['id'], self.reload().drafts)
        self.store.discard_drafts([draft['id']])
        self.assertFalse(self.store.path_for(file).exists())

    def test_rollback_with_and_without_prompts(self):
        records = [self.issue(k) for k in ('one', 'empty', 'two')]
        ids = [row['id'] for row in records]
        self.store.save()
        self.failed_write(lambda: self.store.archive_issues(ids, clear_prompts=True))
        self.failed_write(lambda: self.store.archive_issues(ids, batch_id='empty', clear_prompts=True))
        self.assertNotIn('prompts', self.batches['empty'])
        self.store.archive_issues(ids, clear_prompts=True)
        self.failed_write(lambda: self.store.restore_issues(ids))
        self.assertEqual(self.store.restore_issues(ids), records[::-1])
        self.assertEqual(self.store.restore_issues(ids), [])

    def test_late_editor_does_not_move_record_back(self):
        live = self.issue()
        editor = self.store.working_copy(live)
        editor['description'] = 'new content'
        self.store.stage_draft(editor)
        self.store.save()
        self.failed_write(lambda: self.store.move_issues([live['id']], source='one', target='two', archived=False))
        for source, target in [('one', 'two'), ('two', 'default')]:
            self.store.move_issues([live['id']], source=source, target=target, archived=False)
            editor['description'] += ' edit'
            self.store.stage_draft(editor)
            self.assertEqual(self.store.drafts[live['id']].get('batch_id', 'default'), target)
            self.store.save_draft(editor)
            saved = self.reload().saved_issue(live['id'])
            self.assertEqual(saved.get('batch_id', 'default'), target)
            self.assertEqual(saved['description'], editor['description'])
            self.assertFalse(saved['selected'])

    def test_regular_reuse_undo_and_last_reference(self):
        file = self.photo()
        a = self.issue(files=[file])
        copy, = self.store.reuse_attachments([(a, file), (a, file)])
        self.assertNotEqual(copy['id'], file['id'])
        self.assertEqual(copy['storage'], file['storage'])
        b = self.issue('two', [copy])
        edit = self.store.working_copy(b)
        edit['files'][0]['description'] = 'test'
        edit['files'][0]['marks'] = [{'type': 'rect'}]
        self.store.stage_draft(edit)
        self.store.save()
        self.store.discard_drafts([b['id']])
        self.assertEqual(self.reload().saved_issue(b['id'])['files'], [copy])
        for item in (a, b):
            self.store.archive_issues([item['id']])
            self.store.delete_archived([item['id']])
            self.assertEqual(self.store.path_for(file).is_file(), item is a)

    def test_mixed_transitions_with_restarts(self):
        """Exercise shared-file lifetimes across multiple orders, never an existing workspace."""
        rng = Random(20261226)
        seen = set()
        for step in range(220):
            store = self.store
            pending = [r for r in store.issues if not r['archived']]
            archived = [r for r in store.issues if r['archived']]
            drafts = list(store.drafts.values())
            options = ['create']
            if pending:
                options += ['change', 'move', 'archive', 'reuse']
            if drafts:
                options += ['commit', 'discard']
            if archived:
                options += ['restore', 'delete']
            operation = rng.choice(options)
            seen.add(operation)
            with self.subTest(step=step, operation=operation):
                if operation == 'create':
                    self.issue(rng.choice(['one', 'two']), [self.photo()])
                    store.save()
                elif operation == 'change':
                    draft = store.working_copy(rng.choice(pending))
                    draft['description'] = f'edit {step}'
                    if rng.choice([True, False]):
                        draft['files'] = [self.photo()]
                    store.stage_draft(draft)
                    store.save()
                elif operation == 'move':
                    row = rng.choice(pending)
                    batch = row['batch_id']
                    other = 'two' if batch == 'one' else 'one'
                    store.move_issues([row['id']], source=batch, target=other, archived=False)
                elif operation == 'archive':
                    store.archive_issues([rng.choice(pending)['id']], clear_prompts=True)
                elif operation == 'reuse':
                    row = rng.choice(pending)
                    self.issue('two', store.reuse_attachments([(row, row['files'][0])]))
                    store.save()
                elif operation == 'commit':
                    store.save_draft(rng.choice(drafts))
                elif operation == 'discard':
                    store.discard_drafts([rng.choice(drafts)['id']])
                elif operation == 'restore':
                    store.restore_issues([rng.choice(archived)['id']])
                elif operation == 'delete':
                    store.delete_archived([rng.choice(archived)['id']])
                if step % 3 == 0:
                    self.store = self.reload()
                    self.assertEqual(self.store.issues, store.issues)
                    self.assertEqual(self.store.drafts, store.drafts)
                expected = {file['storage'] for row in [*store.issues, *store.drafts.values()]
                            for file in row['files']}
                self.assertEqual({p.name for p in store.assets.iterdir()}, expected)
                for draft in store.drafts.values():
                    saved = store.saved_issue(draft['id'])
                    if saved:
                        self.assertFalse(saved['archived'])
                        self.assertEqual(saved['batch_id'], draft['batch_id'])
        self.assertEqual(seen, {'create', 'change', 'move', 'archive', 'reuse', 'commit',
                                'discard', 'restore', 'delete'})

    def test_direct_masked_reuse_refused_across_versions(self):
        file = self.photo()
        original = self.issue(files=[file])
        other = self.issue('two', self.store.reuse_attachments([(original, file)]))
        revision = self.store.working_copy(other)
        revision['composition_marks'] = [{'type': 'mosaic'}]
        self.store.stage_draft(revision)
        self.store.save()
        with self.assertRaises(OSError):
            self.reload().reuse_attachments([(original, file)])
        self.store.discard_drafts([other['id']])
        self.assertEqual(len(self.store.reuse_attachments([(original, file)])), 1)
        original['files'][0]['marks'] = [{'type': 'mosaic'}]
        with self.assertRaises(OSError):
            self.store.reuse_attachments([(original, file)])

    def test_document_parent_protection_and_legacy_load(self):
        path = self.folder / 'two.pdf'
        with Image.new('RGB', (120, 170), 'orange') as im, Image.new('RGB', (120, 170), 'cyan') as im2:
            im.save(path, save_all=True, append_images=[im2])
        doc = self.store.add_path(path)
        page1, page2 = self.photo(), self.photo()
        for number, page in enumerate([page1, page2], 1):
            page.update(document_id=doc['id'], page=number)
        item = self.issue(files=[doc, page1, page2])
        linked, parent = self.store.reuse_attachments([(item, page1)])
        self.assertEqual(linked['document_id'], parent['id'])
        self.assertEqual(linked['document_storage'], doc['storage'])
        self.assertEqual(self.store.reuse_attachments([(item, page1)], destination=[linked]), [])
        revision = self.store.working_copy(item)
        remove_attachment(revision, doc['id'])
        revision['files'][0]['marks'] = [{'type': 'mosaic'}]
        self.store.stage_draft(revision)
        # v1.1 only retained document_id on a page when its parent was removed.
        for row in (item, self.store.drafts[item['id']]):
            for file in row['files']:
                file.pop('document_storage', None)
        self.store.save()
        loaded = self.reload()
        self.assertEqual(loaded.drafts[item['id']]['files'][0]['document_storage'], doc['storage'])
        for source in (doc, page1, page2):
            with self.assertRaises(OSError):
                loaded.reuse_attachments([(item, source)])
        self.assertEqual(len(list(loaded.assets.iterdir())), 3)
        loaded.discard_drafts([item['id']])
        self.assertEqual(len(loaded.reuse_attachments([(item, page2)])), 2)

    def test_linked_reused_pages_and_unstaged_destination(self):
        document = self.store.new_attachment('sample.pdf', '.pdf', 'document')
        with Image.new('RGB', (24, 48), 'cyan') as image:
            image.save(self.store.path_for(document))
        page1, page2 = self.photo(), self.photo()
        for n, page in enumerate((page1, page2), 1):
            page.update(document_id=document['id'], page=n)
        source = self.issue(files=[document, page1, page2])
        other_doc, = self.store.reuse_attachments([(source, document)])
        self.issue('two', files=[other_doc])
        unlinked = deepcopy(source)
        remove_attachment(unlinked, document['id'])
        first = unlinked['files'][0]
        detached, = self.store.reuse_attachments([(unlinked, first)])
        self.assertNotIn('document_id', detached)
        self.assertEqual(detached['document_storage'], other_doc['storage'])
        rejoined, = self.store.reuse_attachments([(unlinked, first)], destination=[other_doc])
        self.assertEqual(rejoined['document_id'], other_doc['id'])
        first['marks'] = [{'type': 'mosaic'}]
        with self.assertRaises(OSError):
            self.store.reuse_attachments([(source, page2)], destination=[first])
        # Only another issue's reused parent remains. Its ID differs, but the
        # filename still contains the v1.1 page's original document ID.
        first.pop('document_storage')
        self.store.issues[self.store.issues.index(source)] = unlinked
        self.store.save()
        reloaded = self.reload()
        self.assertEqual(reloaded.saved_issue(source['id'])['files'][0]['document_storage'], other_doc['storage'])
        with self.assertRaises(OSError):
            reloaded.reuse_attachments([(source, document)])

    def test_detach_then_restore_requires_both_mask_layers(self):
        with striped() as img:
            file = self.store.add_image(img)
        file['marks'] = [dict(MASK, x=.8, y=.1, w=.15, h=.2)]
        older = self.issue(files=[file])
        edit = self.store.working_copy(older)
        edit['files'][0]['marks'].append(MASK)
        self.store.stage_draft(edit)
        self.store.archive_issues([older['id']])
        newer, = self.store.drafts.values()
        self.store.save_draft(newer)
        self.store.restore_issues([older['id']])
        self.store = self.reload()
        self.assertEqual(newer['files'][0]['id'], older['files'][0]['id'])
        for order in range(2):
            if order:
                self.store.issues.reverse()
            with self.assertRaises(ValueError):
                self.zip_contents(self.store.saved_issue(older['id']))
            rendered, = self.zip_contents(self.store.saved_issue(newer['id'])).values()
            self.assertNotEqual(stripe_pixels(rendered), stripe_pixels(self.store.path_for(file).read_bytes()))

    def test_import_digests_reuse_and_old_library_no_scan(self):
        png, pdf = self.folder / 'first.png', self.folder / 'first.pdf'
        with striped() as img:
            img.save(png)
            img.save(pdf)
            capture = self.store.add_image(img)
        imported = self.store.add_path(png)
        doc, doc_copy = self.store.add_path(pdf), self.store.add_path(pdf)
        page = self.store.add_path(png, document_id=doc['id'], page=1)
        record = self.issue(files=[capture, imported, doc, page])
        self.assertEqual(imported['sha256'], capture['sha256'])
        self.assertNotEqual(imported['storage'], capture['storage'])
        self.assertEqual(doc['sha256'], doc_copy['sha256'])
        self.assertNotEqual(doc['storage'], doc_copy['storage'])
        for asset in (capture, imported, doc, doc_copy, page):
            actual = self.store.path_for(asset).read_bytes()
            self.assertEqual(asset['sha256'], hashlib.sha256(actual).hexdigest())
        with patch('submission_guard.digest', side_effect=AssertionError('asset rescan')):
            linked, parent = self.store.reuse_attachments([(record, page)])
            self.assertEqual(linked['sha256'], imported['sha256'])
            self.assertEqual(linked['document_sha256'], doc['sha256'])
            self.assertEqual(parent['sha256'], doc['sha256'])
            self.store.save()
            loaded = self.reload()
            self.assertEqual(loaded.saved_issue(record['id'])['files'][-1]['document_sha256'], doc['sha256'])
            for item in record['files']:
                item.pop('sha256')
                item.pop('document_sha256', None)
            self.store.save()
            self.assertEqual(self.reload().saved_issue(record['id']), record)

    def test_import_digest_failure_reclaims_only_failed_copy(self):
        original = self.folder / 'original.png'
        with striped() as img:
            img.save(original)
            retained = self.store.add_path(original)
            self.issue(files=[retained])
            with patch('submission_guard.digest', side_effect=PermissionError('interrupted read')):
                with self.assertRaises(OSError):
                    self.store.add_path(original)
                with self.assertRaises(OSError):
                    self.store.add_image(img)
        self.store.save()
        self.assertEqual(list(self.store.assets.iterdir()), [self.store.path_for(retained)])
        self.assertEqual(original.read_bytes(), self.store.path_for(retained).read_bytes())

    def test_removed_document_reused_into_original_issue(self):
        pdf = self.folder / 'original.pdf'
        with striped() as img:
            img.save(pdf)
            page = self.store.add_image(img)
        doc = self.store.add_path(pdf)
        page.update(document_id=doc['id'], page=1)
        source = self.issue(files=[doc, page])
        reused_doc, = self.store.reuse_attachments([(source, doc)])
        other = self.issue('two', files=[reused_doc])
        edit = self.store.working_copy(source)
        remove_attachment(edit, doc['id'])
        edit['files'].extend(self.store.reuse_attachments([(other, reused_doc)], destination=edit['files']))
        self.store.bind_page_sources(edit['files'])
        linked, returned = edit['files']
        self.assertNotEqual(doc['id'], linked['document_id'])
        self.assertEqual(returned['id'], linked['document_id'])
        self.assertEqual(linked['document_sha256'], doc['sha256'])
        linked['marks'] = [MASK]
        self.store.save_draft(edit)
        self.store = self.reload()
        entries = self.zip_contents(self.store.saved_issue(source['id']))
        name, = entries
        self.assertTrue(name.endswith('.png'))
        self.assertNotEqual(stripe_pixels(entries[name]), stripe_pixels(self.store.path_for(page).read_bytes()))
        with self.assertRaises(ValueError):
            self.zip_contents(self.store.saved_issue(other['id']))

    def test_reused_clean_page_follows_later_mask_in_source(self):
        original = self.folder / 'two.pdf'
        with Image.new('RGB', (400, 200), 'red') as first, striped() as second:
            first.save(original, save_all=True, append_images=[second])
        doc = self.store.add_path(original)
        pdf, count, folder = prepare_document(self.store.path_for(doc), self.folder / 'render')
        self.assertEqual(count, 2)
        pages = [self.store.add_path(render_page(pdf, n, folder), document_id=doc['id'],
                                     document_storage=doc['storage'], page=n) for n in (1, 2)]
        pages[0]['marks'] = [MASK]
        older = self.issue(files=[doc, *pages])
        self.store.save()
        fake = SimpleNamespace(current=None, store=self.store, session_path=self.folder,
                               add_attachments=lambda files, **kw: self.issue('two', files))
        with patch('tkinter.messagebox.showerror', side_effect=AssertionError('Unexpected reuse error')):
            newer = Workbench.reuse_selected_attachments(fake, [(older, older['files'][2])], new=True, parent=None)
        clean, = newer['files']
        self.assertNotIn('document_id', clean)
        self.assertEqual((clean['document_storage'], clean['page']), (doc['storage'], 2))
        clean_bytes, = self.zip_contents(newer).values()
        pixels = stripe_pixels(self.store.path_for(pages[1]).read_bytes())
        self.assertEqual(stripe_pixels(clean_bytes), pixels)
        older['files'][2]['marks'] = [MASK]
        self.store.save()
        self.store = self.reload()
        masked = self.zip_contents(self.store.saved_issue(older['id']))
        self.assertEqual(len(masked), 2)
        self.assertTrue(all(name.endswith('.png') for name in masked))
        self.assertNotEqual(stripe_pixels(list(masked.values())[1]), pixels)
        with self.assertRaises(ValueError):
            self.zip_contents(self.store.saved_issue(newer['id']))

    def test_staging_invalidates_changed_layers_even_when_names_match(self):
        with striped() as img:
            file = self.store.add_image(img)
        file['marks'] = [dict(MASK, type='rect')]
        original = self.issue(files=[file])
        self.store.save()
        staging = Staging(self.store, ClipboardCache(self.store.directory))
        def render(entries, folder):
            return stage_submission(self.store, entries, folder, flatten)

        _, before = self.submission(original)
        (old,), changed = staging.prepare(before, before, render)
        self.assertFalse(changed)
        pixels = stripe_pixels(self.store.path_for(file).read_bytes())
        self.assertEqual(stripe_pixels(old.read_bytes()), pixels)
        original['files'][0]['marks'].append(MASK)
        self.store.save()
        _, after = self.submission(original)
        with self.assertRaises(ValueError):
            staging.prepare(after, before, render)
        (fresh,), changed = staging.prepare(after, after, render)
        self.assertTrue(changed)
        self.assertEqual(old.name, fresh.name)
        self.assertNotEqual(old.parent, fresh.parent)
        self.assertEqual(stripe_pixels(old.read_bytes()), pixels)
        self.assertNotEqual(stripe_pixels(fresh.read_bytes()), pixels)
        self.assertEqual(self.zip_contents(original), {fresh.name: fresh.read_bytes()})
        self.assertEqual(staging.prepare(after, after, render), ([fresh], False))

    def test_invalid_input_preserves_previous_bytes(self):
        original = self.issue()
        self.store.save()
        before = self.store.path.read_bytes()
        invalid = self.store.working_copy(original)
        invalid['description'] = 'bad surrogate ' + chr(0xd800)
        with self.assertRaises(OSError):
            self.store.save_draft(invalid)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(original['description'], '')
        self.assertFalse(list(self.store.directory.glob('*.tmp')))
        bad_path = dict(original, files=[{'storage': '../outside.png', 'kind': 'image'}])
        for malformed in ('{', '[]', '{"issues": {}}', '{"issues": [], "batch_prompts": "invalid"}',
                          '{"issues": [], "archive_asset_cleanup": 7}',
                          '{"issues": [], "archive_asset_cleanup": [{}]}',
                          json.dumps({'issues': [bad_path]}), json.dumps({'issues': [original, original]})):
            self.store.path.write_text(malformed, encoding='utf-8')
            with self.assertRaises(OSError):
                self.reload()
            self.assertEqual(self.store.path.read_text(encoding='utf-8'), malformed)
        self.store.path.write_text('{"issues":[]}', encoding='utf-8-sig')
        self.assertEqual(self.reload().drafts, {})


if __name__ == '__main__':
    unittest.main(verbosity=2)
