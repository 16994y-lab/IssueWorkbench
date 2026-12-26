"""Hidden Tk geometry QA for the SubmitPreview window, using local synthetic data only."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest.mock import patch

from PIL import Image
from smoke import load_app, pump


SCREENS = [(1366, 768), (1280, 720), (1024, 768), (1024, 720), (900, 650)]
MASK = dict(type='mosaic', x=.11, y=.2, w=.6, h=.45, block=.12)


def setup(main, directory, language):
    from group_canvas import normalize_layout, group_mark_frame
    store = main.Store(directory)
    store.state.update(walkthrough_seen=True, pin=False, language=language, batch_prompts=['Apply changes'],
                       collection_batches={'default': {'name': 'Design review',
                           'target': 'Project discussion', 'target_url': 'https://example.org/synthetic'}})
    pdf = directory / 'source.pdf'
    with Image.new('RGB', (172, 112), '#539371') as image:
        image.save(pdf)
        for number in range(9):
            image.paste((45 + 16 * number, 147, 113), (0, 0, image.width, image.height))
            files = [store.add_image(image)]
            if number == 0:
                image.paste((24, 80, 169), (0, 0, image.width, image.height))
                files.append(store.add_image(image))
            if number == 1:
                parent = store.add_path(pdf)
                files[0].update(document_id=parent['id'], document_storage=parent['storage'], page=1, marks=[MASK])
                files.append(parent)
            issue = store.new_issue(files)
            issue.update(selected=True, description='Sample description ' * 24,
                         title=(f'图{number}·检查列表说明与实际附件是否对应' * 2 if language == 'zh'
                                else f'{number} Check image order and description'))
            if number == 0:
                layout = normalize_layout({}, main.composition_images(store, files))
                issue.update(composition=layout, composition_marks=[MASK], composition_mark_frame=group_mark_frame(layout))
    store.save()


def dimensions(widget):
    return f'{widget.winfo_width()}x{widget.winfo_height()}' if widget.winfo_viewable() else 'hidden'


def inspect(app, window):
    """Return controls that are not visible, labels that are clipped, or a list with no full row."""
    findings = []
    for name in ('count', 'destination', 'open_target_button', 'safety', 'revision_summary',
                 'revision_save', 'revision_accept', 'copy_text_button', 'copy_images_button',
                 'group_output', 'folder_button', 'remaining_button', 'progress', 'remove_prompts',
                 'archive_button', 'copy_files_button', 'zip_button'):
        widget = getattr(window, name)
        if not widget.winfo_viewable():
            findings.append(f'{name}:hidden')
        elif (widget.winfo_width() + 1 < widget.winfo_reqwidth() or
              widget.winfo_height() + 1 < widget.winfo_reqheight()):
            findings.append(f'{name}:{dimensions(widget)}<{widget.winfo_reqwidth()}x{widget.winfo_reqheight()}')
    if not window.body.winfo_viewable() or window.body.winfo_height() < app.px(42):
        findings.append('body:' + dimensions(window.body))
    tree = window.attachments
    if not tree.winfo_viewable():
        findings.append('tree:hidden')
    else:
        bbox = tree.bbox('0', 'copied')
        if not bbox or bbox[1] + bbox[3] > tree.winfo_height():
            findings.append('tree:no full row')
        elif bbox[0] + bbox[2] > tree.winfo_width():
            findings.append('tree:status column clipped')
    return findings


def exercise(main, directory, scale, language):
    setup(main, directory, language)
    root = tk.Tk()
    root.withdraw()
    root.attributes('-alpha', 0)
    root.tk.call('tk', 'scaling', scale * 96 / 72)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)

    class HiddenPreview(main.SubmitPreview):
        def deiconify(self):
            self.attributes('-alpha', 0)
            return super().deiconify()

    with patch.object(main.ClipboardCache, 'cleanup', return_value=(0, False)):
        app = main.Workbench(root, directory)
    cases = failures = 0
    try:
        pump(root, app.queue_panel.winfo_viewable, seconds=8)
        metadata = app.store.state['collection_batches']['default']
        for number, issue in enumerate(app.pending()[:4]):
            working = app.store.working_copy(issue)
            working['description'] = f'Updated note {number}'
            app.store.stage_draft(working)
        for state in ('normal', 'long'):
            if state == 'long':
                metadata['target'] = ('请在本次讨论中核对图片顺序与各项说明，再按编号逐项处理修改意见。' * 4
                                      if language == 'zh' else
                                      'Check the order of attachments and descriptions. Apply feedback to this conversation only. ' * 3)
            screens = (SCREENS[0], SCREENS[-1]) if state == 'normal' else SCREENS
            for width, height in screens:
                # Windows usable area excludes the taskbar. Only the preview sees these simulated dimensions.
                area = (0, 0, width, height - app.px(40))
                with patch.object(main, 'work_area', return_value=area):
                    preview = HiddenPreview(app)
                try:
                    pump(root, preview.winfo_viewable, seconds=8)
                    assert preview.text and len(preview.entries) == 9 and not preview.output_error
                    assert preview.safety['text'] and preview.revision_summary['text']
                    assert preview.remaining_button['state'] == 'normal'
                    assert preview.open_target_button.winfo_manager()
                    findings = inspect(app, preview)
                    for widget in (preview.revision_summary, preview.destination):
                        if widget is preview.destination and state == 'normal':
                            assert metadata['target'] in widget['text']
                            continue
                        assert widget['text'].endswith('…') and widget['cursor'] == 'hand2'
                        with patch.object(main.messagebox, 'showinfo') as dialog:
                            widget.event_generate('<Button-1>', x=2, y=2)
                            dialog.assert_called_once()
                            details = dialog.call_args.args[1]
                            if widget is preview.destination:
                                assert metadata['target'].strip() in details
                            else:
                                assert preview.issues[0]['title'][:16] in details
                    # Simulate already-copied state, never touch the OS clipboard or issue an open URL command.
                    preview.mark_attachments_copied([0, 1])
                    preview.attachments.selection_set('2')
                    preview.update_copy_actions()
                    assert preview.remaining_indices() == list(range(2, 9))
                    assert preview.remaining_button['state'] == 'normal'
                    assert preview.copy_images_button['state'] == 'normal'
                    pump(root)
                    findings.extend(s for s in inspect(app, preview) if s not in findings)
                    if (width, height) == (900, 650) and scale == 1.5:
                        original = preview.geometry()
                        preview.geometry('967x648+4+4')
                        pump(root, lambda: preview.winfo_height() == 648)
                        assert int(preview.remaining_button.cget('pady')) > 0
                        preview.geometry(original)
                        pump(root, lambda: preview.winfo_height() == 530)
                        assert int(preview.remaining_button.cget('pady')) == 0
                        findings.extend(s for s in inspect(app, preview) if s not in findings)
                    if errors:
                        _, error, traceback = errors[0]
                        raise error.with_traceback(traceback)
                    cases += 1
                    failures += bool(findings)
                    print(f'{language} {scale:.0%} {width}x{height} {state} preview={dimensions(preview)} '
                          f'top={dimensions(preview.destination.master.master)} tree={dimensions(preview.attachments)} '
                          f'body={dimensions(preview.body)} ' + (', '.join(findings) or 'PASS'), flush=True)
                finally:
                    preview.destroy()
    finally:
        app.close(saved=True)
    return cases, failures


def run(source):
    main = load_app(source)
    main.enable_dpi_awareness()
    total = failed = 0
    with TemporaryDirectory(prefix='v12-preview-layout-', dir=Path(__file__).parent) as scratch:
        for scale in (1, 1.5):
            for language in ('zh', 'en'):
                cases, failures = exercise(main, Path(scratch) / f'{scale}-{language}', scale, language)
                total += cases
                failed += failures
    print(f'Preview geometry result: {total - failed}/{total} passed, {failed} with clipping.')
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    run(Path(sys.argv[1]).resolve())
