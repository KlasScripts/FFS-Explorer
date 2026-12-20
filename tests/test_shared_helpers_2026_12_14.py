"""Helpers moved out of copies on 2026-12-14 must give what each copy gave:
the protobuf reader (six Android reports), the archive database opener
(both Device Info reports), the sibling-parser loader and the decoders'
worker pool."""
import os
import random
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import protobuf_fields as pf
from artifact_runner import open_archive_db, sibling_parser


# ── the copies as they were (notification_history / media_trash / files_by_google_sessions)

def _old_varint(data, i):
    value = shift = 0
    while i < len(data) and shift <= 70:
        b = data[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
    raise ValueError("truncated varint")


def _old_skip_fixed(data):
    found, i = [], 0
    while i < len(data):
        key, i = _old_varint(data, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _old_varint(data, i)
            found.append((field, value))
        elif wire == 2:
            length, i = _old_varint(data, i)
            if i + length > len(data):
                raise ValueError("truncated length")
            found.append((field, data[i:i + length]))
            i += length
        elif wire == 5:
            i += 4
        elif wire == 1:
            i += 8
        else:
            raise ValueError(f"unsupported wire {wire}")
    return found


def _old_at(data, base=0):
    out, i = [], 0
    while i < len(data):
        start = i
        key, i = _old_varint(data, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _old_varint(data, i)
        elif wire == 2:
            length, i = _old_varint(data, i)
            if i + length > len(data):
                raise ValueError("truncated length")
            value = data[i:i + length]
            i += length
        elif wire == 1:
            value, i = data[i:i + 8], i + 8
        elif wire == 5:
            value, i = data[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.append((field, value, base + start, i - start))
    return out


def _enc(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _message(rnd):
    out = b''
    for _ in range(rnd.randint(0, 8)):
        field, wire = rnd.randint(1, 20), rnd.choice((0, 1, 2, 5))
        out += _enc(field << 3 | wire)
        if wire == 0:
            out += _enc(rnd.randint(0, 2 ** 64))
        elif wire == 2:
            body = os.urandom(rnd.randint(0, 12))
            out += _enc(len(body)) + body
        else:
            out += os.urandom(8 if wire == 1 else 4)
    return out


def _same(new, old, data):
    try:
        want = ('ok', old(data))
    except ValueError as exc:
        want = ('err', str(exc).split(' wire')[0])
    try:
        got = ('ok', new(data))
    except ValueError as exc:
        got = ('err', str(exc).split(' wire')[0])
    return got == want


def test_protobuf_reader_matches_every_old_copy():
    rnd = random.Random(14)
    for _ in range(3000):
        data = _message(rnd)
        if rnd.random() < 0.3 and data:                       # damaged: cut or junk
            data = data[:rnd.randint(0, len(data))] if rnd.random() < 0.5 else data + os.urandom(3)
        assert _same(lambda d: pf.fields(d, fixed=False), _old_skip_fixed, data), data
        assert _same(lambda d: pf.fields_at(d, 7), lambda d: _old_at(d, 7), data), data
        assert _same(pf.fields, lambda d: [(f, v) for f, v, _o, _n in _old_at(d)], data), data


def test_grouped_and_first():
    data = _enc(1 << 3) + _enc(5) + _enc(2 << 3 | 2) + b'\x02hi' + _enc(1 << 3) + _enc(6) + _enc(3 << 3 | 5) + b'abcd'
    g = pf.grouped(data, fixed=False)
    assert g == {1: [5, 6], 2: [b'hi']}
    assert pf.first(g, 1) == 5 and pf.first(g, 9) is None
    assert pf.grouped(data)[3] == [b'abcd']


class _Adapter:
    def resolve(self, ui_path):
        if ui_path.startswith('bad/'):
            raise KeyError(ui_path)
        return 'phys/' + ui_path


def _db_bytes(tmp_path, wal):
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    p = src / 'a.db'
    conn = sqlite3.connect(p)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA wal_autocheckpoint=0')
    conn.execute('CREATE TABLE t (x)')
    conn.commit()
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    conn.execute("INSERT INTO t VALUES ('only in the wal')")
    conn.commit()
    files = {'phys/d/a.db': p.read_bytes()}
    if wal:
        files['phys/d/a.db-wal'] = (src / 'a.db-wal').read_bytes()
    conn.close()
    return files


def test_open_archive_db_reads_the_wal_and_drops_a_stale_one(tmp_path):
    out = tmp_path / 'out'
    out.mkdir()
    files = _db_bytes(tmp_path, wal=True)
    paths = {'_read_zip_bytes': files.get, '_adapter': _Adapter(), '_parser_files_dir': str(out)}
    db = open_archive_db(paths, 'd/a.db')
    assert [tuple(r) for r in db.execute('SELECT x FROM t')] == [('only in the wal',)]
    db.close()
    paths['_read_zip_bytes'] = {'phys/d/a.db': files['phys/d/a.db']}.get     # no -wal this time
    db = open_archive_db(paths, 'd/a.db')
    assert not (out / 'a.db-wal').exists()
    assert db.execute('SELECT x FROM t').fetchall() == []
    db.close()
    assert open_archive_db(paths, 'd/missing.db') is None
    assert open_archive_db(paths, 'bad/a.db') is None


def test_sibling_parser_is_loaded_once_under_the_old_key():
    script = os.path.join(ROOT, 'artifacts', 'android', 'media_trash.py')
    mod = sibling_parser(script, 'usagestats')
    assert sys.modules['ffs_android_usagestats'] is mod
    assert sibling_parser(script, 'usagestats') is mod
    assert callable(getattr(mod, 'run', None))       # the Usage Stats report itself


def _ident(x):
    return x


def test_decoder_pool_restarts_after_drop_and_reads_the_count_each_time():
    from decoder_pool import DecoderPool
    count = [1]
    pool = DecoderPool(lambda: count[0])
    first = pool.get()
    assert pool.get() is first and pool.current() is first
    assert first.submit(_ident, 3).result(timeout=60) == 3
    pool.drop(first, kill=True)
    assert pool.current() is None
    count[0] = 2
    second = pool.get()
    assert second is not first and second._max_workers == 2
    pool.drop(first)                       # an old pool: the current one stays
    assert pool.current() is second
    pool.shutdown()
    assert pool.current() is None
