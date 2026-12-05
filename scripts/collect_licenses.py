"""Collect every third-party licence the Windows build ships into one folder.

    python scripts/collect_licenses.py --out dist/ffs-explorer/licenses [--strict]

Run by the build after PyInstaller (.github/workflows/build-windows-exe.yml),
so the release zip has a `licenses` folder next to ffs-explorer.exe:

  THIRD_PARTY_NOTICES.md   what is bundled, its licence, and where each text is
  FFS-Explorer-LICENSE.txt this program's own licence (GPL-3.0)
  python/<package>/        the licence files of every runtime Python package:
                           requirements.txt and everything it depends on
                           (build tools such as PyInstaller are not shipped);
                           a package installed without one gets the text kept
                           in licenses_extra/<package>-LICENSE.txt
  vendored/<file>.txt      the licence notice of each file copied into app/
                           from another project (CCL Forensics, JJTech, ...),
                           taken from the file itself: a frozen build keeps
                           no comments, so the notice would be lost
  rust/<crate>/            the licence files of every crate compiled into the
                           Unified Log helper (from `cargo metadata`, normal
                           dependencies for the Windows target)

It also names the native libraries the Python wheels bundle under GPL/LGPL
(FFmpeg, x264, x265, libheif, libde265, Qt) with their versions and where
their source is. --strict (the build) fails when a part cannot be collected
(e.g. no cargo) instead of noting it. Standard library only.
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LICENCE_NAMES = re.compile(r'^(licen[cs]e|copying|notice|copyright|authors|unlicense)', re.I)

# Files copied into app/ from other projects, with where they came from.
VENDORED_GLOBS = ('app/ccl_*.py', 'app/csstore.py', 'app/ccl_segb/*.py')

# Native libraries bundled inside Python wheels under GPL/LGPL: name ->
# (licence, source location). Versions are read at run time where possible.
NATIVE = {
    'Qt 6 (via PySide6)': ('LGPL-3.0', 'https://download.qt.io/official_releases/qt/'),
    'FFmpeg (via PyAV)': ('LGPL-2.1-or-later; this build includes GPL parts (x264, x265), '
                          'so GPL-2.0-or-later as a whole', 'https://ffmpeg.org/download.html'),
    'x264 (via PyAV)': ('GPL-2.0-or-later', 'https://code.videolan.org/videolan/x264'),
    'x265 (via PyAV and pillow-heif)': ('GPL-2.0-or-later', 'https://bitbucket.org/multicoreware/x265_git'),
    'libheif (via pillow-heif)': ('LGPL-3.0', 'https://github.com/strukturag/libheif'),
    'libde265 (via pillow-heif)': ('LGPL-3.0', 'https://github.com/strukturag/libde265'),
}

CREDITS = [
    ('iLEAPP (Alexis Brignoni and contributors)', 'MIT', 'https://github.com/abrignoni/iLEAPP',
     'The AirDrop Unified Log report uses the rules of its logarchive_airdrop module; '
     'ccl_segb, ccl_abx and ccl_leveldb came through its scripts folder.'),
]


def _norm(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name).lower()


def _requirement_names(path: Path) -> list[str]:
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.split('#', 1)[0].strip()
        if line:
            out.append(re.split(r'[\s<>=!~;\[]', line, maxsplit=1)[0])
    return out


def python_closure(roots: list[str]) -> list[md.Distribution]:
    """The installed distributions of *roots* and everything they require
    (markers checked against this interpreter; extras not followed)."""
    try:
        from packaging.requirements import Requirement
    except ImportError:          # pip's vendored copy
        from pip._vendor.packaging.requirements import Requirement
    seen: dict[str, md.Distribution] = {}
    todo = list(roots)
    while todo:
        name = todo.pop()
        key = _norm(name)
        if key in seen:
            continue
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        seen[key] = dist
        for req in dist.requires or ():
            r = Requirement(req)
            if r.marker is not None and not r.marker.evaluate({'extra': ''}):
                continue
            todo.append(r.name)
    return sorted(seen.values(), key=lambda d: _norm(d.metadata['Name']))


def _licence_of(dist: md.Distribution) -> str:
    m = dist.metadata
    expr = m.get('License-Expression')
    if expr:
        return expr
    lic = (m.get('License') or '').strip()
    if lic and len(lic) < 80 and '\n' not in lic:
        return lic
    classifiers = [c.split('::')[-1].strip() for c in m.get_all('Classifier') or ()
                   if c.startswith('License ::')]
    return '; '.join(classifiers) or (lic.splitlines()[0][:80] if lic else 'see files')


def collect_python(out: Path, notes: list) -> list[tuple]:
    rows = []
    for dist in python_closure(_requirement_names(ROOT / 'requirements.txt')):
        name, version = dist.metadata['Name'], dist.version
        files = [f for f in dist.files or () if LICENCE_NAMES.match(Path(str(f)).name)
                 and '.dist-info' in str(f) or LICENCE_NAMES.match(Path(str(f)).name)
                 and len(Path(str(f)).parts) <= 2]
        target = out / 'python' / _norm(name)
        copied = []
        for f in files:
            src = Path(dist.locate_file(f))
            if src.is_file():
                target.mkdir(parents=True, exist_ok=True)
                dest = target / Path(str(f)).name
                if dest.exists():
                    dest = target / f"{Path(str(f)).parent.name}-{Path(str(f)).name}"
                shutil.copyfile(src, dest)
                copied.append(dest.name)
        extra = ROOT / 'licenses_extra' / f'{_norm(name)}-LICENSE.txt'
        if not copied and extra.is_file():
            # a package installed without its licence file: the text kept in
            # the repo, taken from the project's own source at that version
            target.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(extra, target / 'LICENSE.txt')
            copied.append('LICENSE.txt')
        if not copied:
            text = (dist.metadata.get('License') or '').strip()
            if len(text) > 200:          # the full text is in the metadata
                target.mkdir(parents=True, exist_ok=True)
                (target / 'LICENSE.txt').write_text(text, encoding='utf-8')
                copied.append('LICENSE.txt')
            else:
                notes.append(f'Python package {name} {version}: no licence file in the '
                             f'installed package ({_licence_of(dist)})')
        rows.append((name, version, _licence_of(dist),
                     f'python/{_norm(name)}/' if copied else '(no file shipped by the package)'))
    return rows


def _notice_from_source(text: str) -> str | None:
    """The copyright line through the end of the licence's disclaimer, as
    written in a vendored file (comment or docstring), without comment
    markers."""
    lines = [re.sub(r'^\s*#\s?', '', ln).rstrip() for ln in text.splitlines()]
    try:
        grant = next(i for i, ln in enumerate(lines)
                     if 'Permission is hereby granted' in ln or 'Licensed under the Apache' in ln)
    except StopIteration:
        return None
    start = grant
    while start > 0 and 'copyright' not in lines[start].lower() and grant - start < 8:
        start -= 1
    # the line that finishes the licence's last sentence, which may wrap:
    # MIT ends "... OTHER DEALINGS IN THE SOFTWARE.", Apache-2.0's header
    # "... limitations under the License."
    end, joined = None, ''
    for i in range(grant, min(len(lines), grant + 40)):
        joined = ' '.join((joined + ' ' + lines[i]).split())
        if 'DEALINGS IN THE SOFTWARE.' in joined or 'limitations under the License.' in joined:
            end = i
            break
    if end is None:
        return None
    return '\n'.join(lines[start:end + 1]).strip() + '\n'


def collect_vendored(out: Path, notes: list) -> list[tuple]:
    rows = []
    paths = sorted({p for g in VENDORED_GLOBS for p in ROOT.glob(g)})
    for p in paths:
        text = p.read_text(encoding='utf-8', errors='replace')
        rel = p.relative_to(ROOT).as_posix()
        notice = _notice_from_source(text)
        origin = re.search(r'Origin\s*:\s*(\S+)', text)
        if notice is None:
            if p.parent.name == 'ccl_segb' and (p.parent / 'NOTICE').is_file():
                continue                      # covered by the folder's NOTICE below
            notes.append(f'{rel}: no licence notice found in the file')
            continue
        dest = out / 'vendored' / (rel.replace('/', '__') + '.txt')
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text((f'Vendored in FFS Explorer as {rel}\n'
                         + (f'Origin: {origin.group(1)}\n' if origin else '') + '\n' + notice),
                        encoding='utf-8')
        first = next((ln for ln in notice.splitlines() if 'copyright' in ln.lower()), '')
        rows.append((rel, 'MIT' if 'Permission is hereby granted' in notice else 'Apache-2.0',
                     first.strip(), f'vendored/{dest.name}'))
    segb = ROOT / 'app/ccl_segb/NOTICE'
    if segb.is_file():
        dest = out / 'vendored' / 'app__ccl_segb__NOTICE.txt'
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(segb, dest)
        rows.append(('app/ccl_segb/', 'see NOTICE', 'CCL Forensics', f'vendored/{dest.name}'))
    return rows


def collect_rust(out: Path, notes: list, strict: bool) -> list[tuple]:
    manifest = ROOT / 'native/unified_log/Cargo.toml'
    rows = []
    try:
        meta = json.loads(subprocess.run(
            ['cargo', 'metadata', '--format-version', '1', '--locked',
             '--filter-platform', 'x86_64-pc-windows-msvc', '--manifest-path', str(manifest)],
            capture_output=True, text=True, check=True).stdout)
    except (OSError, subprocess.CalledProcessError) as exc:
        msg = f'Rust crate licences not collected: cargo metadata failed ({type(exc).__name__})'
        if strict:
            raise SystemExit(msg)
        notes.append(msg)
        return rows
    packages = {p['id']: p for p in meta['packages']}
    nodes = {n['id']: n for n in meta['resolve']['nodes']}
    root = meta['resolve']['root']
    keep, todo = set(), [root]
    while todo:                       # normal dependencies only: what is in the binary
        pid = todo.pop()
        if pid in keep:
            continue
        keep.add(pid)
        for dep in nodes[pid]['deps']:
            if any(k.get('kind') is None for k in dep['dep_kinds']):
                todo.append(dep['pkg'])
    keep.discard(root)
    for pid in sorted(keep, key=lambda i: (packages[i]['name'], packages[i]['version'])):
        pkg = packages[pid]
        folder = Path(pkg['manifest_path']).parent
        target = out / 'rust' / f"{pkg['name']}-{pkg['version']}"
        copied = []
        for f in sorted(folder.iterdir()):
            if f.is_file() and LICENCE_NAMES.match(f.name):
                target.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, target / f.name)
                copied.append(f.name)
        if not copied:
            notes.append(f"Rust crate {pkg['name']} {pkg['version']}: no licence file in the "
                         f"crate ({pkg.get('license') or 'licence not declared'})")
        rows.append((pkg['name'], pkg['version'], pkg.get('license') or pkg.get('license_file') or '?',
                     f"rust/{target.name}/" if copied else '(no file in the crate)'))
    return rows


def native_versions() -> dict:
    found = {}
    try:
        import pillow_heif
        info = pillow_heif.libheif_info()
        found['libheif (via pillow-heif)'] = info.get('libheif', '')
        found['x265 (via PyAV and pillow-heif)'] = info.get('HEIF', '')
        found['libde265 (via pillow-heif)'] = (info.get('decoders') or {}).get('libde265', '')
    except Exception:
        pass
    try:
        import av
        found['FFmpeg (via PyAV)'] = str(getattr(av, 'ffmpeg_version_info', ''))
    except Exception:
        pass
    try:
        import PySide6.QtCore as qc
        found['Qt 6 (via PySide6)'] = qc.qVersion()
    except Exception:
        pass
    return found


def write_index(out: Path, py, vendored, rust, notes) -> None:
    versions = native_versions()
    lines = ['# Third-party notices', '',
             'FFS Explorer is free software under the GNU General Public License v3.0 '
             '(`FFS-Explorer-LICENSE.txt`). It is built from the projects below; each '
             "keeps its own licence. The licence texts are in this folder; a "
             "library without its own file is marked.", '']
    lines += ['## Python packages', '', '| Package | Version | Licence | Texts |', '|---|---|---|---|']
    lines += [f'| {n} | {v} | {lic} | {where} |' for n, v, lic, where in py]
    lines += ['', '## Native libraries bundled by the Python packages', '',
              'Built into the wheels above; their source is at the address given. '
              'Their licence texts ship with the package that bundles them where that '
              'package provides them.', '',
              '| Library | Version | Licence | Source |', '|---|---|---|---|']
    lines += [f'| {name} | {versions.get(name, "") or "-"} | {lic} | {src} |'
              for name, (lic, src) in NATIVE.items()]
    lines += ['', '## Code vendored into FFS Explorer', '',
              '| File | Licence | Copyright | Text |', '|---|---|---|---|']
    lines += [f'| {f} | {lic} | {c} | {where} |' for f, lic, c, where in vendored]
    lines += ['', '## Unified Log helper (Rust): `_internal/unified_log/ffs-unified-log.exe`', '',
              'Built on Mandiant\'s macos-UnifiedLogs (Apache-2.0; its licence also ships '
              'next to the helper as `MANDIANT-LICENSE.txt`).', '',
              '| Crate | Version | Licence | Texts |', '|---|---|---|---|']
    lines += [f'| {n} | {v} | {lic} | {where} |' for n, v, lic, where in rust]
    lines += ['', '## Credits', '']
    lines += [f'- **{name}** ({lic}, {url}): {what}' for name, lic, url, what in CREDITS]
    if notes:
        lines += ['', '## Not collected', ''] + [f'- {n}' for n in notes]
    (out / 'THIRD_PARTY_NOTICES.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', required=True)
    ap.add_argument('--strict', action='store_true')
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copyfile(ROOT / 'LICENSE', out / 'FFS-Explorer-LICENSE.txt')
    mandiant = ROOT / 'native/unified_log/MANDIANT-LICENSE.txt'
    if mandiant.is_file():
        (out / 'rust').mkdir(exist_ok=True)
        shutil.copyfile(mandiant, out / 'rust' / 'macos-unifiedlogs-MANDIANT-LICENSE.txt')
    notes: list[str] = []
    py = collect_python(out, notes)
    vendored = collect_vendored(out, notes)
    rust = collect_rust(out, notes, a.strict)
    write_index(out, py, vendored, rust, notes)
    print(f'{len(py)} Python packages, {len(vendored)} vendored files, {len(rust)} Rust crates; '
          f'{len(notes)} note(s) -> {out}')
    for n in notes:
        print('  note:', n)
    if a.strict and any('no licence notice found' in n for n in notes):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
