"""Web Cache Media from every browser's cache format (2026-12-12): WebKit
(every iOS browser and in-app web view) and Firefox cache2 (Firefox for
Android), beside Chromium's Simple Cache. Each record's picture becomes a
child with its URL; the files that only hold that body (a Firefox entry, a
WebKit -blob and its Blobs/ copy) are not counted again as User Media."""
import io
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import embedded_media_scan as ems
import firefox_cache
import webkit_cache

WK_DIR = ('mobile/Containers/Data/Application/AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA/'
          'Library/Caches/WebKit/NetworkCache/Version 16')
WK_REC = WK_DIR + '/Records/' + '1' * 40 + '/Resource/' + '2' * 40
FF_ENTRY = ('Dump/data/data/org.mozilla.firefox/cache/x.default/cache2/entries/'
            + 'ABCDEF0123' * 4)


@pytest.fixture(scope='module')
def jpeg():
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (64, 64), (200, 30, 30)).save(buf, 'JPEG', quality=95)
    return buf.getvalue()


def _wk_string(s):
    if s is None:
        return struct.pack('<I', 0xFFFFFFFF)
    b = s.encode('latin-1')
    return struct.pack('<I', len(b)) + b'\x01' + b


def webkit_record(body, url='https://example.com/a/photo.jpg', inline=True,
                  body_hash=b'\xab' * 20, version=16):
    header = b'\x00' * 8 + b'image/jpeg' + b'\x00' * 8
    meta = (struct.pack('<I', version) + _wk_string('news.example') + _wk_string('Resource')
            + _wk_string(url) + _wk_string(None) + b'\x00' * 40
            + struct.pack('<d', 1700000000.0) + b'\x00' * 20 + struct.pack('<Q', len(header))
            + body_hash + struct.pack('<Q', len(body)) + bytes([1 if inline else 0]))
    return meta + b'\x00' * 20 + header + (body if inline else b'')


def firefox_entry(body, key=':https://example.org/pics/cat.jpg', head=None):
    head = head or 'HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\n'
    n_chunks = (len(body) + firefox_cache.CHUNK_SIZE - 1) // firefox_cache.CHUNK_SIZE
    kb = key.encode()
    elems = b'request-method\x00GET\x00response-head\x00' + head.encode() + b'\x00'
    meta = (struct.pack('>I', 0) + b'\x00\x00' * n_chunks
            + struct.pack('>8I', 3, 4, 1700000100, 1700000000, 0, 0xFFFFFFFF, len(kb), 0)
            + kb + b'\x00' + elems)
    return body + meta + struct.pack('>I', len(body))


def test_paths_name_the_format():
    assert ems.cache_record_format(WK_REC) == 'webkit'
    assert ems.cache_record_format(WK_REC + '-blob') is None
    assert ems.cache_record_format(WK_DIR + '/Blobs/' + 'A' * 40) is None
    assert ems.cache_record_format(FF_ENTRY) == 'firefox'
    assert ems.cache_record_format('x/Cache_Data/000e5b778df2e766_0') == 'chromium'
    assert ems.cache_record_format('x/cache2/entries/notahash') is None
    # an entry Firefox was deleting when the phone was imaged
    assert ems.cache_record_format('x/cache2/doomed/1234567') == 'firefox'
    meta = {WK_REC: {}, WK_REC + '-blob': {}, FF_ENTRY: {}, 'x/photo.jpg': {}}
    assert sorted(ems.enumerate_cache_records(meta)) == sorted([WK_REC, FF_ENTRY])


def test_webkit_inline_record_gives_its_picture(tmp_path, jpeg):
    rows = ems.scan_container('cache', WK_REC, webkit_record(jpeg), str(tmp_path), 's')
    assert len(rows) == 1
    r = rows[0]
    assert r['source_kind'] == 'cache' and r['location'] == 'body'
    assert r['source_url'] == 'https://example.com/a/photo.jpg'
    assert r['display_name'] == 'photo.jpg'
    assert 'loaded under site news.example' in r['notes'] and 'stored by WebKit' in r['notes']
    assert ems.cache_body_files(WK_REC, r['location']) == ()


def test_webkit_blob_record_reads_its_blob_and_covers_both_copies(tmp_path, jpeg):
    rec = webkit_record(jpeg, inline=False, body_hash=bytes.fromhex('ab' * 20))
    assert ems.scan_container('cache', WK_REC, rec, str(tmp_path), 's') == []   # no -blob given
    rows = ems.scan_container('cache', WK_REC, rec, str(tmp_path), 's', partner_bytes=jpeg)
    assert len(rows) == 1
    loc = rows[0]['location']
    assert loc == 'body in -blob (Blobs/' + 'AB' * 20 + ')'
    assert ems.cache_body_files(WK_REC, loc) == (WK_REC + '-blob', WK_DIR + '/Blobs/' + 'AB' * 20)


def test_webkit_record_that_does_not_add_up_is_left_alone(tmp_path, jpeg):
    rec = webkit_record(jpeg)
    assert ems.scan_container('cache', WK_REC, rec[:-10], str(tmp_path), 's') == []
    assert ems.scan_container('cache', WK_REC, webkit_record(jpeg, version=99),
                              str(tmp_path), 's') == []


def test_firefox_entry_gives_its_picture(tmp_path, jpeg):
    data = firefox_entry(jpeg)
    rec = firefox_cache.parse_entry(data)
    assert rec['consistent'] and rec['url'] == 'https://example.org/pics/cat.jpg'
    assert rec['fetch_count'] == 4 and rec['last_fetched'].year == 2023
    rows = ems.scan_container('cache', FF_ENTRY, data, str(tmp_path), 's')
    assert len(rows) == 1 and rows[0]['source_url'] == 'https://example.org/pics/cat.jpg'
    assert 'fetch count 4' in rows[0]['notes']
    assert ems.cache_body_files(FF_ENTRY, rows[0]['location']) == (FF_ENTRY,)


def test_firefox_gzip_body_is_decoded(tmp_path, jpeg):
    import gzip
    data = firefox_entry(gzip.compress(jpeg),
                         head='HTTP/2 200\r\ncontent-type: image/jpeg\r\ncontent-encoding: gzip\r\n')
    rows = ems.scan_container('cache', FF_ENTRY, data, str(tmp_path), 's')
    assert len(rows) == 1 and rows[0]['byte_length'] == len(jpeg)


@pytest.mark.parametrize('key, url', [
    (':https://a.com/x.png', 'https://a.com/x.png'),
    ('a,:https://a.com/x.png', 'https://a.com/x.png'),
    ('O^partitionKey=%28https%2Cmlb.com%29,:https://b.com/y.svg', 'https://b.com/y.svg'),
    ('O^partitionKey=%28https%2Cmlb.com%29,a,:https://b.com/y.svg', 'https://b.com/y.svg'),
    ('~1720895862,:https://c.com/post', 'https://c.com/post'),
])
def test_firefox_keys(key, url):
    assert firefox_cache.url_from_key(key) == url


def test_firefox_entry_with_bad_layout_is_left_alone(tmp_path, jpeg):
    data = bytearray(firefox_entry(jpeg))
    data[-5] = ord('x')                       # last element no longer NUL-terminated
    assert not firefox_cache.looks_like_entry(bytes(data))
    assert ems.scan_container('cache', FF_ENTRY, bytes(data), str(tmp_path), 's') == []
    assert not firefox_cache.looks_like_entry(jpeg)          # a plain picture


def test_text_tab(jpeg):
    t = webkit_cache.format_record_text(webkit_record(jpeg, inline=False))
    assert 'WebKit network cache record' in t and 'https://example.com/a/photo.jpg' in t
    assert 'news.example' in t and '-blob' in t
    t = firefox_cache.format_entry_text(firefox_entry(jpeg))
    assert 'Firefox (Gecko) cache entry' in t and 'Fetch count:      4' in t
    assert webkit_cache.format_record_text(jpeg) is None
    assert firefox_cache.format_entry_text(jpeg) is None
