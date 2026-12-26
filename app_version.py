"""Single version source for titles, tags and Windows artifacts."""
import argparse
from pathlib import Path
import re

VERSION_FILE = Path(__file__).with_name('VERSION')
VERSION = VERSION_FILE.read_text(encoding='ascii').strip()
if not re.fullmatch(r'(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2}', VERSION):
    raise ValueError('VERSION 应使用 主版本.次版本.修订号 格式')
PARTS = tuple(map(int, VERSION.split('.')))
if max(PARTS) > 65534:
    raise ValueError('版本号超过 Windows 程序集范围')
TAG = f'V{VERSION}'
PRODUCT = '问题收集台'
DISPLAY_NAME = f'{PRODUCT} {TAG}'


def next_version(part):
    index = ('major', 'minor', 'patch').index(part)
    values = [*PARTS[:index], PARTS[index] + 1, *([0] * (2 - index))]
    if max(values) > 65534:
        raise ValueError('请提升上一段版本号')
    return '.'.join(map(str, values))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bump', choices=('patch', 'minor', 'major'))
    args = parser.parse_args()
    if args.bump:
        updated = next_version(args.bump)
        VERSION_FILE.write_text(updated + '\n', encoding='ascii')
        print(f'{PRODUCT} V{updated}')
    else:
        print(DISPLAY_NAME)
