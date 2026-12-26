from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import struct
import sys
import tempfile
import time
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image


def pump(root, condition=None, seconds=3):
    started = time.monotonic()
    while True:
        root.update()
        if condition is None or condition():
            return
        if time.monotonic() - started > seconds:
            raise AssertionError('UI did not reach expected state')
        time.sleep(0.025)


def load_app(app_root):
    sys.path.insert(0, str(app_root))
    loader = SourceFileLoader('app_for_test', str(app_root / 'main.pyw'))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module
