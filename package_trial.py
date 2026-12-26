"""Build the Windows x64 trial from the local CPython and selected libraries."""

import argparse
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image, ImageDraw

from app_version import DISPLAY_NAME, TAG, VERSION


SOURCE = Path(__file__).resolve().parent
OUTPUTS = SOURCE / 'dist'
SCRATCH = SOURCE / 'build'
PACKAGE_NAME = DISPLAY_NAME
ZIP_NAME = f'{DISPLAY_NAME}.zip'
EXE_NAME = f'{DISPLAY_NAME}.exe'
PYTHON = Path(sys.base_prefix)
COMPILER = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
APP_FILES = ('VERSION', 'app_version.py', 'main.pyw', 'annotation.py', 'batches.py', 'caption_pin.py', 'clipboard_cache.py', 'documents.py', 'group_canvas.py', 'help_ui.py', 'i18n.py',
             'native.py', 'prompts.py', 'queue_view.py', 'storage.py', 'submission_guard.py', 'text_input.py', 'theme.py', 'workspace_backup.py')
PYTHON_FILES = ('pythonw.exe', 'python312.dll', 'python3.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'LICENSE.txt')
OMIT_STDLIB = {'site-packages', 'test', 'venv', 'ensurepip', 'idlelib', 'turtledemo'}


def _ignore_runtime_files(_folder, names):
    return {name for name in names if name == '__pycache__' or name.endswith(('.pyc', '.pyo', '.pdb'))}


def _copy_tree(source, destination):
    shutil.copytree(source, destination, ignore=_ignore_runtime_files)


def _zip_stdlib(runtime, source):
    with ZipFile(runtime / 'python312.zip', mode='w', compression=ZIP_DEFLATED, compresslevel=7) as archive:
        for entry in sorted(source.iterdir()):
            if entry.name in OMIT_STDLIB or entry.name == '__pycache__':
                continue
            members = sorted(entry.rglob('*')) if entry.is_dir() else [entry]
            for path in members:
                relative = path.relative_to(source)
                if path.is_file() and '__pycache__' not in relative.parts and path.suffix not in {'.pyc', '.pyo', '.pdb'}:
                    archive.write(path, relative.as_posix())


def _build_runtime(runtime):
    runtime.mkdir()
    for name in PYTHON_FILES:
        shutil.copy2(PYTHON / name, runtime / name)
    dlls = runtime / 'DLLs'
    dlls.mkdir()
    for path in (PYTHON / 'DLLs').iterdir():
        if path.suffix.lower() in {'.dll', '.pyd'} and not path.name.startswith(('_test', '_ctypes_test')):
            shutil.copy2(path, dlls / path.name)
    source_lib = PYTHON / 'Lib'
    _zip_stdlib(runtime, source_lib)

    tcl = runtime / 'tcl'
    tcl.mkdir()
    for name in ('tcl8', 'tcl8.6', 'tk8.6', 'dde1.4', 'reg1.3'):
        _copy_tree(PYTHON / 'tcl' / name, tcl / name)

    installed = Path(sys.prefix) / 'Lib' / 'site-packages'
    packages = runtime / 'Lib' / 'site-packages'
    packages.mkdir(parents=True)
    for name in ('PIL', 'pypdfium2', 'pypdfium2_cfg', 'pypdfium2_raw', 'pywin32_system32'):
        _copy_tree(installed / name, packages / name)
    for pattern in ('pillow-*.dist-info', 'pypdfium2-*.dist-info', 'pywin32-*.dist-info'):
        metadata = list(installed.glob(pattern))
        if len(metadata) != 1:
            raise RuntimeError(f'Expected exactly one local package metadata directory for {pattern}')
        _copy_tree(metadata[0], packages / metadata[0].name)

    win32 = packages / 'win32'
    win32lib = win32 / 'lib'
    win32lib.mkdir(parents=True)
    for name in ('_win32sysloader.pyd', 'win32api.pyd', 'win32event.pyd', 'license.txt'):
        shutil.copy2(installed / 'win32' / name, win32 / name)
    for name in ('pywin32_bootstrap.py', 'pywintypes.py', 'win32con.py', 'win32timezone.py', 'winerror.py'):
        shutil.copy2(installed / 'win32' / 'lib' / name, win32lib / name)
    shutil.copy2(installed / 'pythoncom.py', packages / 'pythoncom.py')

    win32com = packages / 'win32com'
    win32com.mkdir()
    for name in ('__init__.py', 'License.txt', 'olectl.py', 'storagecon.py', 'universal.py', 'util.py'):
        shutil.copy2(installed / 'win32com' / name, win32com / name)
    for name in ('client', 'server'):
        _copy_tree(installed / 'win32com' / name, win32com / name)
    (packages / 'pywin32.pth').write_text('win32\nwin32\\lib\nimport pywin32_bootstrap\n', encoding='ascii')
    (runtime / 'python312._pth').write_text('python312.zip\n.\nDLLs\nLib\nLib\\site-packages\n..\\app\nimport site\n',
                                           encoding='ascii')


def _make_icon(path):
    image = Image.new('RGBA', (256, 256))
    draw = ImageDraw.Draw(image)
    ink = '#393e46'
    draw.rounded_rectangle((6, 6, 249, 249), radius=55, fill=ink)
    draw.rounded_rectangle((62, 62, 193, 193), radius=31, fill='#f8b500')
    for left, top, dx, dy in ((78, 78, 1, 1), (177, 78, -1, 1), (78, 177, 1, -1), (177, 177, -1, -1)):
        draw.line([(left + dx * 18, top), (left, top), (left, top + dy * 18)], fill=ink, width=7,
                  joint='curve')
    draw.ellipse((108, 108, 147, 147), outline=ink, width=7)
    draw.ellipse((124, 124, 132, 132), fill=ink)
    image.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


def _build_app(stage):
    app = stage / 'app'
    app.mkdir()
    for name in APP_FILES:
        shutil.copy2(SOURCE / name, app / name)
    instructions = SOURCE / '使用说明.txt'
    if instructions.is_file():
        guide = instructions.read_text(encoding='utf-8')
        guide = guide.replace('问题收集台\n', DISPLAY_NAME + '\n', 1).replace('「问题收集台.exe」', f'「{EXE_NAME}」')
        (stage / instructions.name).write_text(guide, encoding='utf-8-sig')
    icon = app / '问题收集台.ico'
    _make_icon(icon)
    assembly = stage.parent / 'VersionInfo.cs'
    assembly.write_text(
        'using System.Reflection;\n'
        f'[assembly: AssemblyTitle("{DISPLAY_NAME}")]\n'
        f'[assembly: AssemblyDescription("{DISPLAY_NAME}")]\n'
        '[assembly: AssemblyProduct("问题收集台")]\n'
        f'[assembly: AssemblyVersion("{VERSION}.0")]\n'
        f'[assembly: AssemblyFileVersion("{VERSION}.0")]\n'
        f'[assembly: AssemblyInformationalVersion("{TAG}")]\n', encoding='utf-8-sig')
    subprocess.run([
        str(COMPILER), '/nologo', '/codepage:65001', '/optimize+', '/target:winexe', '/platform:x64',
        '/reference:System.Windows.Forms.dll', f'/win32icon:{icon}', f'/out:{stage / EXE_NAME}',
        str(SOURCE / 'Launcher.cs'), str(assembly),
    ], check=True, cwd=SOURCE, creationflags=CREATE_NO_WINDOW)


def _verify_runtime(stage, scratch):
    result = scratch / 'runtime-check.txt'
    probe = scratch / 'runtime-check.py'
    code = r'''
import runpy
import sys
import traceback
from pathlib import Path

result = Path(sys.argv[1])
try:
    import tkinter as tk
    import pythoncom
    import pywintypes
    import pypdfium2
    import pypdfium2_raw
    import win32event
    from PIL import Image, ImageGrab, ImageTk
    from win32com.client import DispatchEx
    import annotation
    import queue_view
    import submission_guard
    import workspace_backup
    import batches
    import caption_pin
    import clipboard_cache
    import documents
    import group_canvas
    import help_ui
    import i18n
    import native
    import prompts
    import storage
    import text_input
    import theme

    runtime = Path(sys.executable).resolve().parent
    expected = runtime.parent.resolve()
    for module in (tk, pythoncom, pywintypes, pypdfium2, pypdfium2_raw, win32event, Image, annotation, batches, caption_pin, clipboard_cache,
                   documents, group_canvas, help_ui, i18n, native, prompts, queue_view, storage, submission_guard, text_input, theme, workspace_backup):
        assert Path(module.__file__).resolve().is_relative_to(expected), (module.__name__, module.__file__)
    entry = runpy.run_path(str(expected / 'app' / 'main.pyw'))
    assert callable(entry['run']) and entry['check_package']() == 0
    assert callable(caption_pin.CaptionPin)
    root = tk.Tk()
    root.withdraw()
    sample = ImageTk.PhotoImage(Image.new('RGB', (18, 12)), master=root)
    assert sample.width() == 18
    root.destroy()
    pdf = pypdfium2.PdfDocument.new()
    pdf.new_page(110, 160).close()
    assert len(pdf) == 1
    pdf.close()
    assert sys.flags.no_user_site
except BaseException:
    result.write_text(traceback.format_exc(), encoding='utf-8')
    raise
else:
    result.write_text('PASS', encoding='utf-8')
'''
    probe.write_text(code, encoding='utf-8')
    environment = os.environ.copy()
    environment['ISSUE_DESK_DATA'] = str(scratch / 'app-data')
    environment['TEMP'] = environment['TMP'] = str(scratch)
    process = subprocess.run([str(stage / 'runtime' / 'pythonw.exe'), '-s', '-B', str(probe), str(result)],
                             cwd=stage / 'app', env=environment, timeout=25, creationflags=CREATE_NO_WINDOW)
    diagnostic = result.read_text(encoding='utf-8').strip() if result.exists() else 'No Python diagnostic'
    if process.returncode or diagnostic != 'PASS':
        raise RuntimeError(f'Portable runtime verification failed ({process.returncode})\n{diagnostic}')
    print('PASS: packaged Python, Tcl/Tk, Pillow, Word COM imports, PDFium page, native caption and app entry point')


def _publish(stage, *, replace):
    destination = OUTPUTS / PACKAGE_NAME
    if destination.resolve() != destination.absolute() or destination.parent.resolve() != OUTPUTS.resolve():
        raise RuntimeError('The output path must point to the delivery folder inside the workspace.')
    if not destination.exists():
        stage.replace(destination)
        return destination
    if not replace or not (destination / EXE_NAME).is_file():
        raise FileExistsError(f'{destination} exists. Use --replace only for an earlier package made by this script.')
    backup = SCRATCH / f'issue-desk-build-prior-{uuid4().hex[:8]}'
    if backup.resolve().parent != SCRATCH.resolve():
        raise RuntimeError('The backup path must be inside the workspace.')
    destination.replace(backup)
    try:
        stage.replace(destination)
    except BaseException:
        backup.replace(destination)
        raise
    print(f'Previous build kept at {backup}')
    return destination


def _zip_delivery(folder, temporary):
    with ZipFile(temporary, mode='w', compression=ZIP_DEFLATED, compresslevel=5) as archive:
        for file in sorted(folder.rglob('*')):
            if file.is_file():
                arcname = Path(folder.name) / file.relative_to(folder)
                archive.write(file, arcname.as_posix())
    destination = OUTPUTS / ZIP_NAME
    temporary.replace(destination)
    print(f'{destination} ({destination.stat().st_size:,} bytes)')


def main():
    if sys.version_info[:2] != (3, 12) or sys.platform != 'win32' or sys.maxsize <= 2**32:
        raise RuntimeError('请使用 Windows x64 的 Python 3.12 构建。')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--replace', action='store_true', help='Back up and replace an earlier packaged build')
    parser.add_argument('--no-zip', action='store_true', help='Only build the extracted delivery directory')
    options = parser.parse_args()
    OUTPUTS.mkdir(exist_ok=True)
    SCRATCH.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='issue-desk-build-', dir=SCRATCH) as folder:
        scratch = Path(folder).resolve()
        if scratch.parent != SCRATCH.resolve():
            raise RuntimeError('The temporary build directory must be inside the workspace.')
        stage = scratch / 'delivery'
        stage.mkdir()
        _build_app(stage)
        _build_runtime(stage / 'runtime')
        _verify_runtime(stage, scratch)
        final = _publish(stage, replace=options.replace)
        print(final)
        if not options.no_zip:
            _zip_delivery(final, scratch / 'package.zip')


if __name__ == '__main__':
    main()
