"""What the embedded-media scan cannot read is said, and the rest is still found."""
import os
import sqlite3
import sys
import zipfile
from contextlib import closing

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app'))
import db_utils  # noqa: E402
import embedded_media_scan as ems  # noqa: E402
import process_stages  # noqa: E402
import sqlite_recovery  # noqa: E402
from zip_cd_cache import CachedZipView  # noqa: E402

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00\x00\x00\rIHDR' + b'\x01' * 6000


def _db(tmp_path, *sql, wal=False):
    p = str(tmp_path / 'src.db')
    c = sqlite3.connect(p)
    if wal:
        c.execute('PRAGMA journal_mode=WAL')
    for s in sql:
        c.execute(*s) if isinstance(s, tuple) else c.execute(s)
    c.commit()
    raw = open(p, 'rb').read()
    side = open(p + '-wal', 'rb').read() if wal else None
    c.close()
    return (raw, side) if wal else raw


def _scan(tmp_path, raw, kind='sqlite', path='a.db', **more):
    problems = []
    rows = ems.scan_container(kind, path, raw, str(tmp_path / 'out'), 'everywhere', problems=problems, **more)
    return rows, problems


def _page_of(raw, table):
    with closing(sqlite3.connect(':memory:')) as c:
        c.deserialize(raw)
        size = c.execute('PRAGMA page_size').fetchone()[0]
        root = c.execute('SELECT rootpage FROM sqlite_master WHERE name=?', (table,)).fetchone()[0]
    return (root - 1) * size, size


def test_a_table_without_rowid_is_scanned(tmp_path):
    raw = _db(tmp_path, 'CREATE TABLE t (img BLOB, k TEXT, n INTEGER, PRIMARY KEY (k, n)) WITHOUT ROWID',
              ('INSERT INTO t VALUES (?,?,?)', (PNG, 'cat', 7)))
    rows, problems = _scan(tmp_path, raw)
    assert [(r['location'], r['display_name']) for r in rows if not r['recovered']] == [
        ('t.img (key cat, 7)', 'a.db-t-img-key cat, 7.png')]
    assert problems == []


def test_a_damaged_table_is_named_and_the_others_are_kept(tmp_path):
    raw = _db(tmp_path, 'CREATE TABLE a (img BLOB)', 'CREATE TABLE b (img BLOB)', 'CREATE TABLE c (img BLOB)',
              ('INSERT INTO a VALUES (?)', (PNG,)), ('INSERT INTO b VALUES (?)', (PNG + b'b',)),
              ('INSERT INTO c VALUES (?)', (PNG + b'c',)))
    at, size = _page_of(raw, 'b')
    raw = raw[:at] + b'\xff' * size + raw[at + size:]
    rows, problems = _scan(tmp_path, raw)
    assert {r['location'] for r in rows if not r['recovered']} == {'a.img (rowid=1)', 'c.img (rowid=1)'}
    assert any(p.startswith('table b not fully read') for p in problems)


def test_badly_encoded_text_does_not_end_a_table(tmp_path):
    raw = _db(tmp_path, 'CREATE TABLE t (s TEXT, img BLOB)',
              "INSERT INTO t VALUES (CAST(x'ff80fe' AS TEXT), NULL)", ('INSERT INTO t VALUES (?,?)', ('x', PNG)))
    rows, problems = _scan(tmp_path, raw)
    assert [r['location'] for r in rows if not r['recovered']] == ['t.img (rowid=2)'] and problems == []


def test_a_table_unreadable_with_the_wal_is_read_without_it(tmp_path, monkeypatch):
    raw, wal = _db(tmp_path, 'CREATE TABLE a (img BLOB)', 'CREATE TABLE b (img BLOB)',
                   ('INSERT INTO a VALUES (?)', (PNG,)), ('INSERT INTO b VALUES (?)', (PNG + b'b',)), wal=True)
    real = ems.scan_sqlite_live
    full = str(tmp_path / 'full.db')
    with closing(sqlite3.connect(':memory:')) as c, open(full, 'wb') as f:
        c.execute('CREATE TABLE a (img BLOB)')
        c.execute('CREATE TABLE b (img BLOB)')
        c.execute('INSERT INTO a VALUES (?)', (PNG,))
        c.execute('INSERT INTO b VALUES (?)', (PNG + b'b',))
        c.commit()
        f.write(c.serialize())

    def live(path, failed=None):
        if failed is None:                 # the main file alone
            yield from real(full)
            return
        failed['b'] = sqlite3.DatabaseError('malformed')
        yield from (h for h in real(full) if h['table'] == 'a')
    monkeypatch.setattr(ems, 'scan_sqlite_live', live)
    rows, problems = _scan(tmp_path, raw, wal_bytes=wal)
    assert [(r['location'], ems.WAL_NOT_APPLIED_NOTE in (r['notes'] or '')) for r in rows
            if not r['recovered']] == [('a.img (rowid=1)', False), ('b.img (rowid=1)', True)]
    assert 'table b not fully read (malformed)' in problems


@pytest.mark.parametrize('kind,path,raw,said', [
    ('sqlite', 'a.db', b'\x07' * 9000, 'not a SQLite database, or an encrypted one'),
    ('plist', 'a.plist', b'bplist00' + b'\xff' * 900, 'not readable as a property list'),
    ('cache', 'x/0123456789abcdef_0', PNG, 'not readable as a web cache record'),
])
def test_an_unreadable_file_says_so(tmp_path, kind, path, raw, said):
    assert _scan(tmp_path, raw, kind, path) == ([], [said])
    assert _scan(tmp_path, b'', kind, path) == ([], [])


def test_a_table_that_cannot_be_carved_is_named(tmp_path, monkeypatch):
    raw = _db(tmp_path, 'CREATE TABLE a (img BLOB)', ('INSERT INTO a VALUES (?)', (PNG,)))

    def broken(files, table):
        raise IndexError('bad page')
    monkeypatch.setattr(sqlite_recovery, 'records_for_files', broken)
    rows, problems = _scan(tmp_path, raw)
    assert len(rows) == 1 and problems == ['deleted records of table a not recovered (bad page)']


def test_a_full_disk_leaves_the_file_to_be_scanned_again(tmp_path, monkeypatch):
    raw = _db(tmp_path, 'CREATE TABLE a (img BLOB)', ('INSERT INTO a VALUES (?)', (PNG,)))
    (tmp_path / 'z').write_bytes(raw)

    def full(*_a):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(ems, 'extract_media_bytes', full)
    job = ('sqlite', 'a.db', str(tmp_path / 'o'), 'everywhere', ('zip', str(tmp_path / 'z'), 0, len(raw)), None, None)
    _path, rows, _kept, problems = ems.scan_job(job)
    assert rows is None and 'No space left' in problems[0]


def test_a_sidecar_that_cannot_be_read_is_named(tmp_path):
    raw = _db(tmp_path, 'CREATE TABLE a (img BLOB)')
    (tmp_path / 'z').write_bytes(raw)
    z = str(tmp_path / 'z')
    job = ('sqlite', 'a.db', str(tmp_path / 'o'), 'everywhere', ('zip', z, 0, len(raw)),
           ('zip', z, len(raw), 500), None)
    _path, rows, _kept, problems = ems.scan_job(job)
    assert (rows, problems) == ([], ['its -wal file could not be read'])


def test_the_sweep_records_them_and_retries_only_what_was_not_scanned(tmp_path, monkeypatch):
    case = str(tmp_path)
    monkeypatch.setattr(process_stages, '_build_cached_zip_view', lambda *a: object())
    monkeypatch.setattr(process_stages.nested_archive, 'unpacked_file_index', lambda *a: {})
    monkeypatch.setattr(ems, 'enumerate_candidates', lambda *a: (['a.db', 'b.db', 'c.db'], []))
    monkeypatch.setattr(ems, 'enumerate_cache_records', lambda *a: [])
    monkeypatch.setattr(process_stages, '_build_sweep_jobs', lambda *a: list(a[6]))
    swept = []

    def run(jobs, cancel_check):
        for _kind, path in jobs:
            swept.append(path)
            yield {'a.db': (path, [], None, []), 'b.db': (path, [], None, ['table t not fully read', 'x']),
                   'c.db': (path, None, None, [ems.NOT_READ])}[path]
    monkeypatch.setattr(process_stages, 'run_sweep_jobs', run)
    for expected in (['a.db', 'b.db', 'c.db'], ['c.db']):
        swept.clear()
        summary = process_stages.embedded_media_sweep('x.zip', case, {}, {}, None)
        assert swept == expected and summary['not_fully_scanned'] == 2
    with closing(db_utils._open_cache_db(case)) as db:
        assert db_utils.not_fully_processed(db, 'embedded_media_scan') == [
            ('b.db', ['table t not fully read', 'x']), ('c.db', [ems.NOT_READ])]
        assert db_utils.processing_registry_entry(db, 'embedded_media_scan', 'a.db')['problems'] == []


def test_a_search_index_of_the_phones_own_kind_is_no_problem(tmp_path):
    raw = _db(tmp_path, 'CREATE TABLE a (img BLOB)', ('INSERT INTO a VALUES (?)', (PNG,)),
              'CREATE VIRTUAL TABLE s USING fts4(x)', 'PRAGMA writable_schema=ON',
              "UPDATE sqlite_master SET sql='CREATE VIRTUAL TABLE s USING fts4(x, tokenize=PSITokenizer)' "
              "WHERE name='s'")
    rows, problems = _scan(tmp_path, raw)
    assert [r['location'] for r in rows] == ['a.img (rowid=1)']
    assert not [p for p in problems if 'not fully read' in p]


def test_errors_name_the_table_not_the_scans_own_copy(tmp_path):
    raw = _db(tmp_path, 'CREATE TABLE b (img BLOB)', ('INSERT INTO b VALUES (?)', (PNG,)))
    at, size = _page_of(raw, 'b')
    _rows, problems = _scan(tmp_path, raw[:at] + b'\xff' * size + raw[at + size:])
    assert 'table b not fully read (database disk image is malformed)' in problems


def test_a_folder_named_like_a_database_is_not_a_file(tmp_path):
    """With the app's own archive reader: a stand-in set here hid that the
    reader has no "in", which stopped the whole stage (2026-12-27)."""
    class Adapter:
        resolve = staticmethod(lambda p: 'fs/' + p)
    path = str(tmp_path / 'x.zip')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_STORED) as z:
        z.writestr('fs/a.db/', b'')
        z.writestr('fs/b.db', b'twenty bytes of data')
    with zipfile.ZipFile(path) as z:
        view = CachedZipView(path, z.infolist())
    jobs = process_stages._build_sweep_jobs(
        path, {}, Adapter, None, {}, view,
        [('sqlite', 'a.db'), ('sqlite', 'b.db'), ('sqlite', 'gone.db')], 'd', 's')
    places = {j[1]: j[4] for j in jobs}
    assert sorted(places) == ['b.db', 'gone.db'] and places['gone.db'] is None
    kind, zip_path, offset, size = places['b.db']
    with open(zip_path, 'rb') as f:
        f.seek(offset)
        assert (kind, f.read(size)) == ('zip', b'twenty bytes of data')
