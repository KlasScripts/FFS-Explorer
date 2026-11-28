"""Process Case unpacks every archive it finds: the skip list and the
zip-bomb / disk-space guards in nested_archive."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))

import nested_archive  # noqa: E402


def test_skip_list_is_developer_content_only():
    assert nested_archive.skip_reason('data/x/anim/confetti.lottie')
    assert nested_archive.skip_reason('data/x/libs/sdk.AAR')
    for kept in ('data/x/logs/app.log.gz', 'data/x/export.zip',
                 'data/x/files/backup', 'data/x/chat.zip.1'):
        assert nested_archive.skip_reason(kept) is None


def test_size_over_the_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(nested_archive, 'MAX_UNPACKED', 1000)
    with pytest.raises(RuntimeError, match='zip bomb'):
        nested_archive._check_unpacked_size(1001, 1000, str(tmp_path))
    nested_archive._check_unpacked_size(1000, 1000, str(tmp_path))


def test_ratio_is_refused_only_when_big(tmp_path, monkeypatch):
    monkeypatch.setattr(nested_archive, 'BOMB_MIN', 10_000)
    nested_archive._check_unpacked_size(9_000, 1, str(tmp_path))     # small: fine
    with pytest.raises(RuntimeError, match='1000:1'):
        nested_archive._check_unpacked_size(20_000, 10, str(tmp_path))


def test_disk_space_is_kept(tmp_path, monkeypatch):
    import shutil
    usage = shutil.disk_usage(str(tmp_path))
    monkeypatch.setattr(nested_archive, 'MAX_UNPACKED', usage.free * 2)
    monkeypatch.setattr(nested_archive, 'BOMB_RATIO', 10 ** 12)
    with pytest.raises(RuntimeError, match='free'):
        nested_archive._check_unpacked_size(usage.free, usage.free, str(tmp_path))


def test_gzip_is_read_in_chunks_not_one_big_buffer(monkeypatch):
    """gz.read(MAX_UNPACKED + 1) asked for 20 GB at once (MemoryError on
    Windows with four unpack threads); reads are now chunked and capped."""
    import gzip
    data = b'abc' * 5000
    asked = []
    real_read = gzip.GzipFile.read

    def spy(self, size=-1):
        asked.append(size)
        return real_read(self, size)
    monkeypatch.setattr(gzip.GzipFile, 'read', spy)
    monkeypatch.setattr(nested_archive, '_GZIP_CHUNK', 4096)
    assert nested_archive._read_gzip_capped(gzip.compress(data)) == data
    assert asked and max(asked) == 4096
    monkeypatch.setattr(nested_archive, 'MAX_UNPACKED', 5000)
    got = nested_archive._read_gzip_capped(gzip.compress(data))
    assert 5000 < len(got) < len(data)            # stopped just past the cap
