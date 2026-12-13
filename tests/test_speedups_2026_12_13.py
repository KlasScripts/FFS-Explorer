"""Speed-ups of 2026-12-13 that must not change any result: the integrity
hash reads on a second thread while it hashes, the in-use page walk is kept
for the same bytes, and the table value kinds are read per column in C."""
import hashlib
import os
import random
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import process_stages as ps
import sqlite_carve as sc
import sqlite_recovery as sr


def test_integrity_hash_is_plain_sha256(tmp_path):
    for size in (0, 1, 16 * 1024 * 1024, 16 * 1024 * 1024 + 7, 40 * 1024 * 1024 + 3):
        p = tmp_path / f'f{size}'
        p.write_bytes(os.urandom(size))
        seen = []
        got = ps.integrity_hash(str(p), progress=lambda d, t: seen.append((d, t)))
        assert got == hashlib.sha256(p.read_bytes()).hexdigest(), size


def test_integrity_hash_cancel_and_missing_file(tmp_path):
    p = tmp_path / 'big'
    p.write_bytes(os.urandom(48 * 1024 * 1024))
    assert ps.integrity_hash(str(p), cancel_check=lambda: True) == ''
    assert ps.integrity_hash(str(tmp_path / 'missing')) == ''


def _db(tmp_path, rows):
    path = tmp_path / f'd{rows}.db'
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE t (id INTEGER PRIMARY KEY, b BLOB)')
    conn.executemany('INSERT INTO t (b) VALUES (?)', [(os.urandom(3000),) for _ in range(rows)])
    conn.commit()
    conn.close()
    return path.read_bytes()


def test_allocated_pages_reuse_is_per_bytes_and_a_copy(tmp_path):
    a, b = _db(tmp_path, 30), _db(tmp_path, 5)
    first = sc.allocated_pages(a, sc.parse_db_header(a))
    assert first == sc._allocated_pages(a, sc.parse_db_header(a))
    first.add(10 ** 9)                                   # the caller's copy only
    again = sc.allocated_pages(bytes(a), sc.parse_db_header(a))   # equal bytes, another object
    assert 10 ** 9 not in again and again == sc._allocated_pages(a, sc.parse_db_header(a))
    other = sc.allocated_pages(b, sc.parse_db_header(b))
    assert other == sc._allocated_pages(b, sc.parse_db_header(b)) and other != again


def test_shape_matches_the_per_value_rule():
    def ref(rows, ncols):
        rows = list(rows)
        if len(rows) < sr.MIN_SHAPE_ROWS:
            return None
        out = [set() for _ in range(ncols)]
        for r in rows:
            for i, v in enumerate(r[:ncols]):
                out[i].add(sr._kind(v))
        return out
    vals = [None, 0, 1, 2.5, True, 'a', '', b'x', bytearray(b'y'), memoryview(b'z'), 10 ** 30]
    rnd = random.Random(7)
    for _ in range(2000):
        n = rnd.randint(1, 6)
        rows = [tuple(rnd.choice(vals) for _ in range(rnd.randint(0, 8)))
                for _ in range(rnd.randint(0, 12))]
        assert sr._shape(rows, n) == ref(rows, n)
