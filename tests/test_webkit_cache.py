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
    data[0] = 18                               # a version not checked yet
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


# Real data: the gtlab Simulator run safari-cache-gt-1201 (iOS 27.2, cache
# Version 17), with a server log of every request as ground truth.
_GT1201 = os.path.expanduser('~/.gtlab/ios/safari-cache-gt-1201-a-cache/EXTRACTION_FFS.zip')


@pytest.mark.skipif(not os.path.isfile(_GT1201), reason='gtlab run safari-cache-gt-1201 not available')
def test_gt1201_cache_matches_the_server_log():
    from app import zip_cd_cache as zc
    marker = '/WebKit/NetworkCache/Version 17/'
    with tempfile.TemporaryDirectory() as case, tempfile.TemporaryDirectory() as tmp:
        assert zc.save(_GT1201, case)
        infos = zc.load(_GT1201, case)
        view = zc.CachedZipView(_GT1201, infos)
        for info in infos:
            if info.is_dir() or marker not in info.filename:
                continue
            dst = os.path.join(tmp, info.filename.split(marker, 1)[1])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with view.open(info) as src, open(dst, 'wb') as out:
                out.write(src.read())
        recs = [r for _, r, _ in wk.iter_records(tmp)]
    assert recs and all(r is not None and r['consistent'] for r in recs)
    test = {r['url']: r for r in recs if r['url'].startswith(('http://localhost:8741', 'http://127.0.0.1:8742'))}
    # Fetched by Safari (server log) -> cached; lazy image, never-visited page
    # and the range-probed video were not fetched whole -> not cached.
    for path in ('plain.html', 'img/a-plain.jpg', 'img/b-srcset-1200.jpg', 'forum.html',
                 'img/d-post1.jpg', 'app.html', 'app.js', 'api/items.json', 'img/e-app2.jpg'):
        assert f'http://localhost:8741/{path}' in test, path
    for path in ('img/f-lazy.jpg', 'img/g-never.jpg', 'never.html', 'img/h-video.mp4',
                 'img/b-srcset-400.jpg', 'img/b-srcset-800.jpg'):
        assert f'http://localhost:8741/{path}' not in test, path
    cross = test['http://127.0.0.1:8742/c-cross.png']
    assert cross['partition'] == 'localhost'          # the page's site, not the image's server
    assert wk.sniff_type(cross['body'], cross['mime']) == 'image/png'
    assert test['http://localhost:8741/app.html']['mime'] == 'text/html'
    assert test['http://localhost:8741/plain.html']['time'].strftime('%H:%M:%S') == '05:34:01'


@pytest.mark.skipif(not os.path.isfile(_GT1201), reason='gtlab run safari-cache-gt-1201 not available')
def test_gt1201_cache_reports_link_media_to_their_pages():
    """Safari Cache - Media / Pages through the app's own runner, against the
    test site's known layout (gtlab/ios-test-site, run notes README)."""
    from app import zip_cd_cache as zc
    from app.adapters.ffs import FfsAdapter, _build_guid_bundle_map
    from app.artifact_runner import load_artifacts, run_artifact
    import safari_cache
    safari_cache._CACHE.clear()
    mods = dict(load_artifacts('ios')[0])
    with tempfile.TemporaryDirectory() as case:
        zc.save(_GT1201, case)
        infos = zc.load(_GT1201, case)
        view = zc.CachedZipView(_GT1201, infos)
        names = frozenset(i.filename for i in infos)
        adapter = FfsAdapter.detect(view, names)
        mapping = _build_guid_bundle_map(_GT1201, names, z=view,
                                         container_prefix=adapter.resolve('mobile/Containers/'))
        media, err = run_artifact('safari_cache_media', mods['safari_cache_media'], _GT1201, adapter, case,
                                  zip_obj=view, guid_to_bundle=mapping)
        assert err == ''
        pages, err = run_artifact('safari_cache_pages', mods['safari_cache_pages'], _GT1201, adapter, case,
                                  zip_obj=view, guid_to_bundle=mapping)
        assert err == ''
        m = {r['url']: r for r in media}
        p = {r['url']: r for r in pages}
        plain = 'http://localhost:8741/plain.html'
        for img in ('img/a-plain.jpg', 'img/b-srcset-1200.jpg'):
            assert m[f'http://localhost:8741/{img}']['referenced_by_pages'] == plain
        cross = m['http://127.0.0.1:8742/c-cross.png']
        assert cross['site'] == 'localhost' and cross['referenced_by_pages'] == plain
        assert m['http://localhost:8741/img/d-post2.jpg']['referenced_by_pages'] == 'http://localhost:8741/forum.html'
        for img in ('e-app1.jpg', 'e-app2.jpg'):      # named only by app.js -> api/items.json
            row = m[f'http://localhost:8741/img/{img}']
            assert row['referenced_by_pages'] is None
            assert row['referenced_via_page_data'] == 'http://localhost:8741/app.html'
        assert not any('f-lazy' in u or 'g-never' in u or 'h-video' in u for u in m)
        assert {plain, 'http://localhost:8741/forum.html', 'http://localhost:8741/app.html'} <= set(p)
        assert 'http://localhost:8741/never.html' not in p
        with open(p[plain]['reconstructed_mhtml_path'], 'rb') as f:
            mhtml = f.read()
        assert b'NOT a real Safari page snapshot' in mhtml
        assert b'Content-Location: http://localhost:8741/img/a-plain.jpg' in mhtml
        assert b'Content-Location: http://127.0.0.1:8742/c-cross.png' in mhtml
