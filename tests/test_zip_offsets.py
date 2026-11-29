"""zip_cd_cache.compute_data_offsets against hand-built zips whose exact data
offsets are known by construction.

Each archive is written byte by byte (not via zipfile) so the test controls
precisely the layouts real FFS zips have and the old single-delta probe got
wrong: a CD ZIP64 block on only the entries past the 4 GiB mark, ZIP64 blocks
in only SOME local headers, data descriptors, gaps between entries, and
non-UTF-8 (cp437) names. Every offset is checked against where the writer
actually put the data — never against another implementation.
"""
import os
import struct
import zipfile
import zlib

import pytest

import zip_cd_cache as zc


def _write_zip(path, entries):
    """entries: list of dicts with keys name (bytes), data (bytes), and
    optional utf8, local_zip64, cd_zip64, descriptor, gap_after.
    Returns {decoded name: true data offset}."""
    body = bytearray()
    cd = bytearray()
    expected = {}
    for e in entries:
        name, data = e['name'], e['data']
        flags = (0x800 if e.get('utf8') else 0) | (0x08 if e.get('descriptor') else 0)
        crc = zlib.crc32(data)
        local_extra = (struct.pack('<HHQQ', 1, 16, len(data), len(data))
                       if e.get('local_zip64') else b'')
        offset = len(body)
        lcrc, lsize = (0, 0) if e.get('descriptor') else (crc, len(data))
        body += struct.pack('<4sHHHHHIIIHH', b'PK\x03\x04', 20, flags, 0, 0, 0x21,
                            lcrc, lsize, lsize, len(name), len(local_extra))
        body += name + local_extra
        expected[name.decode('utf-8' if e.get('utf8') else 'cp437')] = len(body)
        body += data
        if e.get('descriptor'):
            if e.get('descriptor_zip64'):    # Cellebrite: 8-byte sizes, 24 bytes
                body += struct.pack('<4sIQQ', b'PK\x07\x08', crc, len(data), len(data))
            else:                            # 16 bytes
                body += struct.pack('<4sIII', b'PK\x07\x08', crc, len(data), len(data))
            body += e.get('after_descriptor', b'')   # GrayKey: the file's own hashes
        body += b'\0' * e.get('gap_after', 0)
        cd_extra = struct.pack('<HHQ', 1, 8, offset) if e.get('cd_zip64') else b''
        cd += struct.pack('<4sHHHHHHIIIHHHHHII', b'PK\x01\x02', 20, 20, flags, 0, 0,
                          0x21, crc, len(data), len(data), len(name), len(cd_extra),
                          0, 0, 0, 0, 0xFFFFFFFF if e.get('cd_zip64') else offset)
        cd += name + cd_extra
    n = len(entries)
    eocd = struct.pack('<4sHHHHIIH', b'PK\x05\x06', 0, 0, n, n, len(cd), len(body), 0)
    with open(path, 'wb') as fh:
        fh.write(bytes(body) + bytes(cd) + eocd)
    return expected


def _load(tmp_path, entries):
    zip_path = str(tmp_path / 'ffs.zip')
    expected = _write_zip(zip_path, entries)
    case_dir = str(tmp_path / 'case')
    os.makedirs(case_dir)
    assert zc.save(zip_path, case_dir)
    infos = zc.load(zip_path, case_dir)
    assert infos is not None and len(infos) == len(entries)
    return zip_path, infos, expected


def _count_header_reads(monkeypatch):
    calls = []
    real = zc._header_offset_read

    def counting(fh, info):
        calls.append(info.filename)
        return real(fh, info)
    monkeypatch.setattr(zc, '_header_offset_read', counting)
    return calls


def _sample_bound(n_groups):
    return zc._SAMPLE_SPREAD + n_groups * (zc._SAMPLE_PER_GROUP + 2) + 1


def _entries(n, **per_entry):
    return [{'name': f'private/var/mobile/f{i:04}.bin'.encode(),
             'data': os.urandom(40 + i % 13),
             **{k: f(i) for k, f in per_entry.items()}} for i in range(n)]


def test_cd_zip64_past_4gib_boundary(tmp_path, monkeypatch):
    # The real >4 GiB layout: entries past the boundary carry a CD ZIP64
    # block the local header lacks — in a 100 GB extraction that is nearly
    # every entry. The old 5-entry probe then usually sampled only that
    # group and put the few entries before the boundary 12 bytes off.
    zip_path, infos, expected = _load(tmp_path, _entries(400, cd_zip64=lambda i: i >= 10))
    reads = _count_header_reads(monkeypatch)
    assert zc.compute_data_offsets(zip_path, infos) == expected
    # Derived from the sidecar: only the one-off learning sample and the
    # last entry need a real header read — a fixed bound, not one per entry.
    assert len(reads) <= _sample_bound(n_groups=2)


def test_local_only_zip64_mix_is_never_guessed(tmp_path):
    # ZIP64 blocks in only some LOCAL headers — invisible in the CD, so any
    # sampling approach could miss them. Deterministic and exact here.
    entries = _entries(60, local_zip64=lambda i: i % 6 == 0)
    zip_path, infos, expected = _load(tmp_path, entries)
    for _ in range(5):
        assert zc.compute_data_offsets(zip_path, infos) == expected


def test_subset_matches_full_list(tmp_path):
    # Callers pass subsets (export queue, header-scan candidates, a single
    # search hit). Neighbours come from the full sidecar layout, not the subset.
    zip_path, infos, expected = _load(tmp_path, _entries(100, cd_zip64=lambda i: i >= 50))
    subset = infos[3::17]
    assert zc.compute_data_offsets(zip_path, subset) == {i.filename: expected[i.filename]
                                                         for i in subset}
    one = infos[77]
    assert zc.compute_data_offsets(zip_path, [one]) == {one.filename: expected[one.filename]}


def test_data_descriptors_and_gaps_fall_back_to_headers(tmp_path):
    entries = _entries(30, descriptor=lambda i: i % 4 == 1, gap_after=lambda i: 7 if i == 10 else 0)
    zip_path, infos, expected = _load(tmp_path, entries)
    assert zc.compute_data_offsets(zip_path, infos) == expected


def test_cp437_names(tmp_path):
    entries = [{'name': b'caf\x82/men\x81.txt', 'data': b'x' * 50},     # no UTF-8 flag
               {'name': 'café/ü.txt'.encode(), 'data': b'y' * 50, 'utf8': True},
               {'name': b'plain.txt', 'data': b'z' * 50}]
    zip_path, infos, expected = _load(tmp_path, entries)
    assert zc.compute_data_offsets(zip_path, infos) == expected


def test_legacy_delta_argument_is_ignored(tmp_path):
    # Snapshots saved by older versions hold a single int delta.
    zip_path, infos, expected = _load(tmp_path, _entries(50, cd_zip64=lambda i: i >= 25))
    assert zc.probe_delta(zip_path, infos) is None
    assert zc.compute_data_offsets(zip_path, infos, delta=-12) == expected


def test_without_sidecar_layout_reads_headers(tmp_path):
    # infos that never went through load() (no layout registered) are still
    # resolved correctly, from each local header.
    import zipfile
    zip_path = str(tmp_path / 'raw.zip')
    expected = _write_zip(zip_path, _entries(20, local_zip64=lambda i: i % 3 == 0))
    infos = zipfile.ZipFile(zip_path).infolist()
    assert zc.compute_data_offsets(zip_path, infos) == expected


def test_cached_views_share_load_index(tmp_path):
    zip_path, infos, _ = _load(tmp_path, _entries(10))
    a = zc.CachedZipView(zip_path, infos)
    b = zc.CachedZipView(zip_path, infos)
    assert a._by_name is b._by_name
    assert (a.getinfo(infos[4].filename).filename, a.getinfo(infos[4].filename).header_offset) == (infos[4].filename, infos[4].header_offset)  # entries are made on demand: equal, not the same object
    assert a.namelist() == [i.filename for i in infos]


# ── Data-descriptor layouts measured on real FFS zips (ASSUMPTIONS.md A-15) ──

def _sha256(i):
    import hashlib
    return hashlib.sha256(str(i).encode()).digest()


@pytest.mark.parametrize('label, per_entry', [
    # Cellebrite: a ZIP64 sizes block in EVERY local header and a 24-byte
    # ZIP64 descriptor after every entry; CD ZIP64 offset only past 4 GiB.
    ('cellebrite', dict(local_zip64=lambda i: True, descriptor=lambda i: True,
                        descriptor_zip64=lambda i: True, cd_zip64=lambda i: i >= 40)),
    # GrayKey: a 16-byte descriptor + the file's SHA-256 on most entries.
    ('graykey_sha256', dict(descriptor=lambda i: i % 4 != 0,
                            after_descriptor=lambda i: _sha256(i), cd_zip64=lambda i: i >= 40)),
    # GrayKey with SHA-256 + SHA-1 + MD5 after the descriptor (84 bytes).
    ('graykey_three_hashes', dict(descriptor=lambda i: True,
                                  after_descriptor=lambda i: _sha256(i) + b'\x11' * 36,
                                  cd_zip64=lambda i: i >= 40)),
])
def test_tool_trailers_are_derived_not_read(tmp_path, monkeypatch, label, per_entry):
    zip_path, infos, expected = _load(tmp_path, _entries(500, **per_entry))
    reads = _count_header_reads(monkeypatch)
    assert zc.compute_data_offsets(zip_path, infos) == expected
    assert len(reads) <= _sample_bound(n_groups=4), label


def test_unexpected_gap_after_a_trailer_is_read_not_guessed(tmp_path):
    # 12 extra bytes after one entry: the size by which Cellebrite's two
    # header shapes differ — the case a "known delta" check alone accepts.
    entries = _entries(300, local_zip64=lambda i: True, descriptor=lambda i: True,
                       descriptor_zip64=lambda i: True, cd_zip64=lambda i: i >= 100,
                       gap_after=lambda i: 12 if i == 150 else 0)
    zip_path, infos, expected = _load(tmp_path, entries)
    assert zc.compute_data_offsets(zip_path, infos) == expected


def test_one_oversized_descriptor_falls_back(tmp_path):
    # A >4 GiB file gets a 24-byte ZIP64 descriptor among 16-byte ones.
    entries = _entries(200, descriptor=lambda i: True, descriptor_zip64=lambda i: i == 77)
    zip_path, infos, expected = _load(tmp_path, entries)
    assert zc.compute_data_offsets(zip_path, infos) == expected


def test_gap_equal_to_header_shape_difference_is_read_not_guessed(tmp_path):
    # GrayKey shape, no descriptors: deltas 0 (before 4 GiB) and -12 (past
    # it). 12 stray bytes after a past-4-GiB entry make its derived offset
    # imply delta 0 — a delta that DOES occur, so a "known delta" check
    # accepts it 12 bytes off. The learned per-group delta + trailer check
    # sees a 12-byte trailer where 0 is expected and reads the header.
    entries = _entries(300, cd_zip64=lambda i: i >= 100,
                       gap_after=lambda i: 12 if i == 150 else 0)
    zip_path, infos, expected = _load(tmp_path, entries)
    assert zc.compute_data_offsets(zip_path, infos) == expected


def test_keyword_jobs_reuse_sidecar_and_keep_physical_offsets(tmp_path, monkeypatch):
    import threading
    import keyword_search
    import zip_index

    archive = str(tmp_path / "search.zip")
    case_dir = str(tmp_path)
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("folder/stored", b"first evidence")
        z.writestr("folder/compressed", b"not in the stored scope", zipfile.ZIP_DEFLATED)
        z.writestr("folder/empty", b"")
        with z.open("folder/ñ-last", "w", force_zip64=True) as f:
            f.write(b"last evidence")
    assert zc.save(archive, case_dir)
    index_file = zip_index.index_path(archive, case_dir)
    with open(index_file, "wb") as f:
        f.write(b"FFSIDX\x00\x03")  # the archive already had an old sidecar
    zc.build_index_child(archive, case_dir, processes=1)
    assert zip_index.is_current(index_file, require_offsets=True)

    def unexpected(*args, **kwargs):
        raise AssertionError("keyword search read a local header from a complete index")

    monkeypatch.setattr(keyword_search, "_local_data_offset", unexpected)
    monkeypatch.setattr(zc, "_build_data_offset_column", unexpected)
    stop = threading.Event()
    entries, missing = keyword_search._read_search_entries(archive, case_dir, stop, lambda _: True)
    assert missing == 0
    with open(archive, "rb") as f:
        for name, offset, size in entries:
            f.seek(offset)
            assert f.read(size) == (b"first evidence" if name.endswith("stored") else b"last evidence")
    assert [name for name, _, _ in entries] == ["folder/stored", "folder/ñ-last"]
    scoped, missing = keyword_search._read_search_entries(
        archive, case_dir, stop, lambda name: name.endswith("stored"))
    assert (scoped, missing) == (entries[:1], 0)
    hits = []
    worker = keyword_search.KeywordSearchWorker(
        archive, "evidence", case_dir=case_dir, archive_names={"folder/ñ-last"})
    worker.results_found.connect(lambda name, results: hits.append((name, results)))
    worker.run()
    assert [(name, results[0][0]) for name, results in hits] == [("folder/ñ-last", 5)]
    stop.set()
    assert keyword_search._read_search_entries(archive, case_dir, stop, lambda _: True) == ([], 0)


def test_incomplete_index_reports_missing_search_jobs_and_retries_on_open(tmp_path):
    import threading
    import keyword_search
    import zip_index

    archive = tmp_path / "evidence.zip"
    offline = tmp_path / "offline.zip"
    case_dir = str(tmp_path)
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("evidence.txt", b"evidence")
    assert zc.save(str(archive), case_dir)
    archive.rename(offline)
    zc.build_index_child(str(archive), case_dir, processes=1)
    index_file = zip_index.index_path(str(archive), case_dir)
    assert zip_index.is_current(index_file)
    assert not zip_index.is_current(index_file, require_offsets=True)
    finished = []
    worker = keyword_search.KeywordSearchWorker(str(archive), "evidence", case_dir=case_dir)
    worker.finished.connect(lambda *args: finished.append(args))
    worker.run()
    assert finished == [(0, 0, 1, True)]
    assert "1 file(s)" in worker.archive_error

    offline.rename(archive)
    entries, missing = keyword_search._read_search_entries(
        str(archive), case_dir, threading.Event(), lambda _: True)
    assert len(entries) == 1 and missing == 0
    zc.build_index_child(str(archive), case_dir, processes=1)
    assert zip_index.is_current(index_file, require_offsets=True)


def test_one_damaged_local_header_leaves_only_that_file_out(tmp_path):
    # A damaged local header (signature overwritten) must not cost the rest
    # of the batch its offsets; that one file is missing, never guessed.
    import zipfile
    zip_path = str(tmp_path / 'raw.zip')
    expected = _write_zip(zip_path, _entries(20))
    infos = zipfile.ZipFile(zip_path).infolist()
    bad = infos[5]
    with open(zip_path, 'r+b') as fh:
        fh.seek(bad.header_offset)
        fh.write(b'XXXX')
    del expected[bad.filename]
    assert zc.compute_data_offsets(zip_path, infos) == expected
