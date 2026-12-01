"""Cache replay: the store reports write and the replay window reads (Qt-free
parts). The network seal itself is checked by scripts/replay_seal_check.py
(needs Chromium flags set before the QApplication)."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'app')]

import replay_store  # noqa: E402


def test_store_keeps_largest_body_per_url_and_counts_copies(tmp_path):
    idx = replay_store.write(str(tmp_path), [
        {'url': 'https://a.test/x.js', 'body': b'short', 'type': 'text/javascript', 'site': 'a.test', 'time': 1.0},
        {'url': 'https://a.test/x.js', 'body': b'longer body', 'type': 'text/javascript', 'site': 'b.test', 'time': 2.0},
        {'url': 'https://a.test/p.html', 'body': b'<html></html>', 'type': 'text/html', 'site': 'a.test', 'time': 3.0},
        {'url': 'https://a.test/none', 'body': None},
    ], 'test')
    store = replay_store.Store(idx)
    assert store.get('https://a.test/x.js') == (b'longer body', 'text/javascript')
    assert store.info('https://a.test/x.js')['copies'] == 2
    assert store.get('https://a.test/none') is None and store.get('https://other.test/') is None
    assert store.source == 'test'


def test_scheme_mapping_and_jpeg2000_display():
    import cache_replay
    assert cache_replay.to_scheme('http://localhost:8741/a.html') == 'ffscache://localhost:8741/a.html'
    assert cache_replay.candidates('ffscache://x.test/p?q=1#frag') == ['https://x.test/p?q=1', 'http://x.test/p?q=1']
    import io
    from PIL import Image, features
    body, kind, note = cache_replay.display_body(b'\xff\xd8\xff\xe0abc', 'image/jpeg')
    assert (kind, note) == ('image/jpeg', '')
    if features.check('jpg_2000'):
        buf = io.BytesIO()
        Image.new('RGB', (4, 4), 'red').save(buf, 'JPEG2000')
        body, kind, note = cache_replay.display_body(buf.getvalue(), 'image/private')
        assert kind == 'image/png' and body.startswith(b'\x89PNG') and 'JPEG 2000' in note
