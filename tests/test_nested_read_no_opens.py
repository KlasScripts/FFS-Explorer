"""_read_nested_archives opens an unpacked file only for a time stored
before 2026-11-15 with no UTC/local label (Windows, 2026-11-28: opening all
~1,435 to read 2 bytes froze the window 12.6 s when unpacking finished)."""
import builtins
import importlib.util
import os
import sys
from contextlib import closing

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

from db_utils import _open_cache_db, save_nested_archive, save_nested_archive_entries  # noqa: E402


def _main():
    spec = importlib.util.spec_from_file_location('ffs_main_nested_read',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _case(tmp_path, archives):
    """archives: {ui_path: (first bytes of the extract, [(entry, mdate)])}"""
    case = str(tmp_path / 'case')
    out = os.path.join(case, 'nested_archives')
    os.makedirs(out)
    with closing(_open_cache_db(case)) as db:
        for n, (ui_path, (head, entries)) in enumerate(archives.items()):
            stored = f'a{n}.bin'
            with open(os.path.join(out, stored), 'wb') as f:
                f.write(head + b'rest')
            save_nested_archive(db, ui_path, stored, 10, len(entries))
            save_nested_archive_entries(db, ui_path, [(e, md, 1, 'Other') for e, md in entries])
        db.commit()
    return case


def _read(m, case):
    opened = []
    real = builtins.open

    def counting(f, *a, **k):
        if 'nested_archives' in str(f):
            opened.append(os.path.basename(str(f)))
        return real(f, *a, **k)
    builtins.open = counting
    try:
        out = m._read_nested_archives(case)
    finally:
        builtins.open = real
    return {o[0]: {v: meta for v, meta, _ in o[3]} for o in out}, opened


def test_labelled_times_open_no_file(tmp_path):
    m = _main()
    case = _case(tmp_path, {
        'x/a.zip': (b'PK', [('f1', '2024-01-02 03:04:05 UTC'), ('f2', '2024-01-02 03:04:05 (local, zone unknown)')]),
        'x/b.gz':  (b'\x1f\x8b', [('g', None)]),
    })
    rows, opened = _read(m, case)
    assert opened == []
    assert rows['x/a.zip']['x/a.zip/f1']['mtime'] == 1704164645.0
    assert rows['x/a.zip']['x/a.zip/f2']['mtime'] is None
    assert rows['x/a.zip']['x/a.zip/f2']['mtime_local'] == '2024-01-02 03:04:05 (local, zone unknown)'
    assert rows['x/b.gz']['x/b.gz/g']['mtime'] is None


def test_an_unlabelled_time_still_reads_the_kind(tmp_path):
    m = _main()
    case = _case(tmp_path, {
        'x/old.zip': (b'PK', [('f1', '2024-01-02 03:04:05'), ('f2', '2024-01-02 03:04:06')]),
        'x/old.gz':  (b'\x1f\x8b', [('g', '2024-01-02 03:04:05')]),
        'x/new.zip': (b'PK', [('h', '2024-01-02 03:04:05 UTC')]),
    })
    rows, opened = _read(m, case)
    assert sorted(opened) == ['a0.bin', 'a1.bin']          # once each, not the labelled one
    # a zip's old unlabelled time was its DOS time: local, never UTC
    assert rows['x/old.zip']['x/old.zip/f1']['mtime'] is None
    assert rows['x/old.zip']['x/old.zip/f1']['mtime_local'] == '2024-01-02 03:04:05 (local, zone unknown)'
    # a gzip's was its MTIME: UTC
    assert rows['x/old.gz']['x/old.gz/g']['mtime'] == 1704164645.0
