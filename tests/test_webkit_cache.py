"""WebKit NetworkCache (iOS Safari cache) record decoding."""

import os
import struct
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'app')]

from app import webkit_cache as wk  # noqa: E402


def _s(text):
    raw = text.encode('latin-1')
    return struct.pack('<I', len(raw)) + b'\x01' + raw


def _record(url, header, body, *, inline=True, partition='example.org'):
    meta = (struct.pack('<I', 16) + _s(partition) + _s('Resource') + _s(url)
            + struct.pack('<I', 0xFFFFFFFF) + b'\x11' * 40
            + struct.pack('<d', 1705015003.5) + b'\x22' * 20
            + struct.pack('<Q', len(header)) + b'\x33' * 20
            + struct.pack('<Q', len(body)) + bytes([1 if inline else 0]) + b'\x44' * 20)
    return meta + header + (body if inline else b'')


def test_inline_record():
    header = _s('https://example.org/a') + _s('text/html') + _s('utf-8') + _s('HTTP/2.0')
    rec = wk.parse_record(_record('https://example.org/a', header, b'<html>x</html>'))
    assert rec['consistent']
    assert rec['url'] == 'https://example.org/a'
    assert rec['partition'] == 'example.org'
    assert rec['mime'] == 'text/html'
    assert rec['body'] == b'<html>x</html>'
    assert rec['time'].isoformat() == '2024-01-11T23:16:43.500000+00:00'


def test_blob_record_and_missing_blob():
    data = _record('https://example.org/i.jpg', b'image/jpeg', b'\xff\xd8\xff' + b'0' * 50, inline=False)
    rec = wk.parse_record(data, b'\xff\xd8\xff' + b'0' * 50)
    assert rec['consistent'] and not rec['body_inline']
    missing = wk.parse_record(data, None)
    assert not missing['consistent'] and missing['body'] is None


def test_wrong_layout_is_not_consistent():
    data = bytearray(_record('https://example.org/a', b'text/html', b'body'))
    data[0] = 17                               # another cache version
    assert not wk.parse_record(bytes(data))['consistent']
    with pytest.raises(wk.RecordError):
        wk.parse_record(b'\x10\x00')


def test_sniff_type_overrides_invented_mime():
    assert wk.sniff_type(bytes.fromhex('0000000c6a5020200d0a870a') + b'x', 'image/private') == 'image/jp2'
    assert wk.sniff_type(b'\x89PNG\r\n\x1a\n...', 'image/private') == 'image/png'
    assert wk.sniff_type(b'plain', 'text/css') == 'text/css'


# Real data: the Josh Hickman iOS 17 image (not in this repo). Set
# FFS_IOS17_ZIP or keep it at the usual path; skipped when absent.
_JOSH = os.environ.get('FFS_IOS17_ZIP') or os.path.expanduser(
    '~/script/test data/IOS17 JoshHickman/EXTRACTION_FFS.zip')


@pytest.mark.skipif(not os.path.isfile(_JOSH), reason='Josh iOS 17 image not available')
def test_josh_ios17_every_record_decodes():
    from app import zip_cd_cache as zc
    marker = '/Library/Caches/WebKit/NetworkCache/Version 16/'
    with tempfile.TemporaryDirectory() as case, tempfile.TemporaryDirectory() as tmp:
        assert zc.save(_JOSH, case)
        infos = zc.load(_JOSH, case)
        view = zc.CachedZipView(_JOSH, infos)
        for info in infos:
            if info.is_dir() or marker + 'Records/' not in info.filename:
                continue
            container, rel = info.filename.split(marker, 1)
            dst = os.path.join(tmp, container.rsplit('/', 1)[-1], rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with view.open(info) as src, open(dst, 'wb') as out:
                out.write(src.read())
        safari = None
        for guid in os.listdir(tmp):
            found = list(wk.iter_records(os.path.join(tmp, guid)))
            if any(r and (r['url'] or '').startswith('https://found.apple.com/airtag') for _, r, _ in found):
                safari = found
        assert safari, 'Safari cache not found in the image'
        assert len(safari) == 452            # Resource records; 11 SubResources lists are not responses
        assert all(r is not None and r['consistent'] for _, r, _ in safari)
        page = next(r for _, r, _ in safari
                    if r['url'].startswith('https://found.apple.com/airtag') and r['body_size'])
        assert b'About This AirTag' in page['body']
        assert page['time'].strftime('%Y-%m-%d %H:%M:%S') == '2024-07-28 17:41:16'
        assert page['partition'] == 'apple.com'
