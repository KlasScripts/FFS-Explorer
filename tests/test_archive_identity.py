"""A reopen checks that the zip at the case's path is still the one the case
was made from (zip_cd_cache.matches_archive; owner review 2026-11-28: a
different zip saved under the same name opened as the old case). By
content, never by date modified; the normal reopen still uses the saved
case and does not parse."""
import importlib.util
import os
import sqlite3
import struct
import sys
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import zip_cd_cache  # noqa: E402


def _names(tag):
    return (['Dump/', 'Dump/data/', 'Dump/data/media/', 'Dump/data/media/0/',
             'Dump/data/media/0/DCIM/'] + [f'Dump/data/media/0/DCIM/{tag}{i}.txt' for i in range(30)])


def _write_zip(zp, tag='f', body=b'content '):
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:
        for i, n in enumerate(_names(tag)):
            ut = 1704067200 + i * 997
            info = zipfile.ZipInfo(n, date_time=time.gmtime(ut)[:6])
            info.extra = struct.pack('<HHBI', 0x5455, 5, 1, ut)
            z.writestr(info, b'' if n.endswith('/') else body + n.encode())


def _main():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_identity',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _open(m, zp, case):
    w = m.ZipMetadataWorker(zp, case_dir=case)
    got, status, mismatch = [], [], []
    w.metadata_ready.connect(lambda *a: got.append(a))
    w.status_update.connect(status.append)
    w.archive_mismatch.connect(mismatch.append)
    w.run()
    deadline = time.time() + 30
    while getattr(w, '_system_check_done', False) is False and time.time() < deadline:
        time.sleep(0.05)
    # The parse child saves the header-tier counts after it reports done
    # (ffs_metadata); wait for it, or a slow machine compares the case
    # folder before that row is written (failed on Windows, 2026-11-29).
    m.wait_for_parse_tail(case)
    return got, status, mismatch


def _snapshot(case):
    db = sqlite3.connect(os.path.join(case, 'casecache.db'))
    try:
        return db.execute('SELECT key, data FROM blobs ORDER BY key').fetchall()
    finally:
        db.close()


def test_matches_archive(tmp_path):
    zp, case = str(tmp_path / 'a.zip'), str(tmp_path / 'case')
    os.makedirs(case)
    _write_zip(zp)
    assert zip_cd_cache.matches_archive(zp, case) is None        # no .zcd yet
    assert zip_cd_cache.save(zp, case)
    assert zip_cd_cache.matches_archive(zp, case) is True
    os.utime(zp, (1, 1))                                          # a copy's new date: same zip
    assert zip_cd_cache.matches_archive(zp, case) is True
    _write_zip(zp, tag='g')                                       # same count, other names
    assert zip_cd_cache.matches_archive(zp, case) is False
    _write_zip(zp, body=b'CONTENT ')                              # same names, other bytes (CRCs)
    assert zip_cd_cache.matches_archive(zp, case) is False
    with open(zp, 'wb') as f:
        f.write(b'not a zip')
    assert zip_cd_cache.matches_archive(zp, case) is False
    os.remove(zp)
    assert zip_cd_cache.matches_archive(zp, case) is None        # cannot tell: no archive


def test_matches_archive_big_directory(tmp_path):
    """A directory far over the sampled bytes: a change near its middle is
    caught by a sample only if it lands on one, so this checks the samples
    cover the whole directory (first, last, and evenly between)."""
    zp, case = str(tmp_path / 'b.zip'), str(tmp_path / 'case')
    os.makedirs(case)
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:
        for i in range(6000):
            z.writestr(f'd/{i:05d}.txt', b'x')
    assert zip_cd_cache.save(zp, case)
    assert zip_cd_cache.matches_archive(zp, case) is True
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:     # the last name differs
        for i in range(6000):
            z.writestr(f'd/{i:05d}.txt' if i < 5999 else 'd/zzzzz.txt', b'x')
    assert zip_cd_cache.matches_archive(zp, case) is False


def test_reopen_with_a_different_zip_at_the_path_opens_nothing(tmp_path):
    m = _main()
    zp, case = str(tmp_path / 'EXTRACTION_FFS.zip'), str(tmp_path / 'case')
    os.makedirs(case)
    _write_zip(zp)
    got, _, mismatch = _open(m, zp, case)
    assert len(got) == 1 and mismatch == []
    saved = _snapshot(case)

    # the unchanged zip: the saved case, no parse
    real_parse = m.parse_archive_metadata
    m.parse_archive_metadata = lambda *a, **k: (_ for _ in ()).throw(AssertionError('parsed again'))
    try:
        got, _, mismatch = _open(m, zp, case)
        assert len(got) == 1 and mismatch == []
    finally:
        m.parse_archive_metadata = real_parse

    _write_zip(zp, tag='g')            # a re-export under the same name
    got, status, mismatch = _open(m, zp, case)
    assert got == []
    assert len(mismatch) == 1 and zp in mismatch[0]
    assert any('does not match this case folder' in s for s in status)
    assert _snapshot(case) == saved    # the case folder is untouched


def test_a_cut_short_zcd_save_leaves_no_zcd(tmp_path, monkeypatch):
    """The .zcd is written beside its name and moved into place: a save cut
    short leaves no .zcd (one cut short would pass is_valid, and every
    later open would skip the save)."""
    zp, case = str(tmp_path / 'a.zip'), str(tmp_path / 'case')
    os.makedirs(case)
    _write_zip(zp)
    real_fsync = os.fsync

    def boom(fd):
        raise OSError('disk full')
    monkeypatch.setattr(os, 'fsync', boom)
    import pytest
    with pytest.raises(OSError):
        zip_cd_cache.save(zp, case)
    assert not zip_cd_cache.is_valid(zp, case)
    assert os.listdir(case) == []
    monkeypatch.setattr(os, 'fsync', real_fsync)
    assert zip_cd_cache.save(zp, case) and zip_cd_cache.matches_archive(zp, case) is True
