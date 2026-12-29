#!/usr/bin/env python3
"""Build a self-contained .skill ZIP without Git state or private local files."""
import argparse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(output: Path) -> int:
    files = [ROOT / 'SKILL.md', ROOT / 'requirements.txt', ROOT / 'LICENSE', ROOT / 'THIRD_PARTY_NOTICES.md']
    for folder in ['agents', 'references', 'scripts']:
        files.extend(p for p in (ROOT / folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    if not all(p.is_file() for p in files):
        raise ValueError('Required package files are missing')
    if any(p.is_symlink() for p in files):
        raise ValueError('Do not package symlinks')
    if output.resolve() in {p.resolve() for p in files}:
        raise ValueError('Output would overwrite a source file')
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as package:
        for path in sorted(set(files)):
            info = zipfile.ZipInfo('seo-content-gate/' + str(path.relative_to(ROOT)), (2026, 12, 29, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            package.writestr(info, path.read_bytes())
    return len(set(files))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/seo-content-gate.skill')
    args = parser.parse_args()
    count = build(args.output)
    print(f'{args.output}: {count} files')
