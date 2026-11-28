"""A compressed entry is read from its own offset (ZipEntry._read_compressed;
review of the first open, 2026-11-28): with a name stored twice (A-72) and
the directory in a different order from the data, each name gives its own
copy, the same one the metadata preload reads; the CRC is checked."""
import os
import struct
import sys
import warnings
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import msgpack  # noqa: E402
import pytest  # noqa: E402

import ffs_metadata  # noqa: E402
import zip_cd_cache  # noqa: E402
from zip_entry import ZipEntry  # noqa: E402

META = 'metadata2/metadata.msgpack'


def _reverse_directory(path):
    """Write the central directory's records in the reverse order; the data
    stays where it is."""
    b = open(path, 'rb').read()
    e = b.rfind(b'PK\x05\x06')
    cd_size, cd_off = struct.unpack_from('<II', b, e + 12)
    cd, recs, p = b[cd_off:cd_off + cd_size], [], 0
    while p < len(cd):
        n, x, c = struct.unpack_from('<HHH', cd, p + 28)
        recs.append(cd[p:p + 46 + n + x + c])
        p += 46 + n + x + c
    open(path, 'wb').write(b[:cd_off] + b''.join(reversed(recs)) + b[cd_off + cd_size:])


def _open(tmp_path, build):
    zp, case = str(tmp_path / 'a.zip'), str(tmp_path / 'case')
    os.makedirs(case)
    build(zp)
    assert zip_cd_cache.save(zp, case)
    infos = zip_cd_cache.load(zp, case)
    return zp, case, infos, zip_cd_cache.CachedZipView(zp, infos)


def test_each_copy_of_a_repeated_compressed_name_reads_as_itself(tmp_path):
    def build(zp):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')          # "Duplicate name"
            with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED) as z:
                z.writestr(META, msgpack.packb({'copy': 'FIRST'}))
                z.writestr(META, msgpack.packb({'copy': 'SECOND'}))
        _reverse_directory(zp)
    zp, case, infos, view = _open(tmp_path, build)
    by_name = {i.filename: i for i in infos}
    alias = 'metadata2/metadata [capture 1 of 2].msgpack'
    assert set(by_name) == {META, alias}
    # the real name is the copy furthest in (A-72): the second one written
    assert msgpack.unpackb(view.open(META).read()) == {'copy': 'SECOND'}
    assert msgpack.unpackb(view.open(alias).read()) == {'copy': 'FIRST'}
    pre = ffs_metadata.preload_metadata(zp, case)
    assert pre == (META, {'copy': 'SECOND'})


def test_partial_and_big_reads(tmp_path):
    body = os.urandom(3 << 20) + b'a' * (2 << 20)       # past the 1 MiB read size
    def build(zp):
        with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('big.bin', body)
            z.writestr('empty.bin', b'')
    zp, case, infos, view = _open(tmp_path, build)
    info = view.getinfo('big.bin')
    e = ZipEntry(zp, info.filename, info)
    assert e.read() == body
    assert e.read(10) == body[:10]
    assert e.read(4 << 20) == body[:4 << 20]
    assert e.read(len(body) + 99) == body
    info = view.getinfo('empty.bin')
    assert ZipEntry(zp, info.filename, info).read() == b''


def test_a_bad_crc_is_an_error(tmp_path):
    def build(zp):
        with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('f.txt', b'hello ' * 1000)
    zp, case, infos, view = _open(tmp_path, build)
    info = view.getinfo('f.txt')
    info.CRC ^= 1
    with pytest.raises(zipfile.BadZipFile):
        ZipEntry(zp, info.filename, info).read()


def test_other_methods_read_their_own_copy(tmp_path):
    def build(zp):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            with zipfile.ZipFile(zp, 'w', zipfile.ZIP_BZIP2) as z:
                z.writestr('d/x.txt', b'one')
                z.writestr('d/x.txt', b'two')
        _reverse_directory(zp)
    zp, case, infos, view = _open(tmp_path, build)
    assert view.open('d/x.txt').read() == b'two'
    assert view.open('d/x [capture 1 of 2].txt').read() == b'one'
