"""scripts/collect_licenses.py: the licences folder the Windows build ships
next to the exe has this program's licence, every vendored file's notice
(whole, ending where the licence ends), the runtime Python packages' licence
files (not the build tools'), and an index naming them all."""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_licences_folder(tmp_path):
    out = tmp_path / 'licenses'
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'collect_licenses.py'),
                        '--out', str(out)], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stderr
    assert (out / 'FFS-Explorer-LICENSE.txt').read_text(encoding='utf-8').startswith(
        'GNU GENERAL PUBLIC LICENSE')
    vendored = sorted((out / 'vendored').glob('app__*.py.txt'))
    assert len(vendored) >= 12
    for f in vendored:
        text = f.read_text(encoding='utf-8')
        assert 'Copyright' in text and 'Permission is hereby granted' in text, f.name
        assert text.rstrip().endswith('SOFTWARE.'), f.name       # nothing after the licence
    assert (out / 'vendored' / 'app__ccl_segb__NOTICE.txt').is_file()
    py = {p.name for p in (out / 'python').iterdir()}
    for runtime in ('pyside6', 'av', 'pillow', 'pillow-heif', 'msgpack', 'psutil'):
        assert runtime in py, runtime
    assert not {'pyinstaller', 'pip', 'pytest'} & py              # build tools are not shipped
    index = (out / 'THIRD_PARTY_NOTICES.md').read_text(encoding='utf-8')
    for name in ('PySide6', 'av', 'pillow_heif', 'FFmpeg', 'x265', 'libheif',
                 'app/ccl_leveldb.py', 'app/csstore.py', 'iLEAPP', 'macos-UnifiedLogs'):
        assert name.lower() in index.lower(), name
    assert (out / 'rust' / 'macos-unifiedlogs-MANDIANT-LICENSE.txt').is_file()
