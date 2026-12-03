"""JPEG 2000 (2026-12-02): typed Picture by extension and header, decoded
in worker processes (jp2_decode) for the thumbnail and the full-size view
on every platform, and a worker that dies on a file costs that file only."""
import io
import os
import sys

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

PIL = pytest.importorskip('PIL')
from PIL import Image, features  # noqa: E402

pytestmark = pytest.mark.skipif(not features.check('jpg_2000'),
                                reason='Pillow built without OpenJPEG')


def _jp2(w=640, h=480, fmt='JPEG2000', **kw) -> bytes:
    im = Image.new('RGB', (w, h), (200, 30, 40))
    im.paste((10, 200, 60), (0, 0, w // 2, h))          # left half green
    buf = io.BytesIO()
    im.save(buf, fmt, **kw)
    return buf.getvalue()


def _die(*_a):
    os._exit(3)      # a decoder crash: the worker process is gone


def test_typed_picture_by_extension_and_header():
    import header_scan
    from file_types import _get_file_type
    jp2, j2k = _jp2(), _jp2(no_jp2=True)
    assert jp2[:12] == b'\x00\x00\x00\x0cjP  \r\n\x87\n' and j2k[:4] == b'\xff\x4f\xff\x51'
    assert header_scan.classify_magic(jp2[:16]) == 'Picture'
    assert header_scan.classify_magic(j2k[:16]) == 'Picture'
    assert header_scan.sniff_media_kind('.bin', j2k[:4096]) == 'image'
    for ext in ('.jp2', '.j2k', '.jpf', '.jpx'):
        assert _get_file_type('a' + ext) == 'Picture'
        assert header_scan.sniff_media_kind(ext, b'') == 'image'


def test_decoded_in_a_worker_full_and_reduced():
    import jp2_decode
    data = _jp2(1600, 1200)
    mode, w, h, px = jp2_decode.decode(data)
    assert (mode, w, h) == ('RGB', 1600, 1200) and len(px) == 1600 * 1200 * 3
    mode, w, h, _ = jp2_decode.decode(data, max_side=300)
    assert 300 <= max(w, h) < 600                         # a reduced resolution level
    png = jp2_decode.to_png(data)
    assert png[:8] == b'\x89PNG\r\n\x1a\n' and Image.open(io.BytesIO(png)).size == (1600, 1200)
    assert jp2_decode.decode(b'\x00\x00\x00\x0cjP  \r\n\x87\n' + b'junk' * 50) is None


def test_a_worker_that_dies_costs_that_file_only():
    import jp2_decode
    assert jp2_decode._run(_die, b'') is None
    assert jp2_decode.decode(_jp2(64, 48))[1:3] == (64, 48)   # a new pool took over


def test_thumbnail_and_full_view_show_it():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    import media_viewer
    data = _jp2(800, 600)
    full = media_viewer._load_qimage(data, '.jp2')
    assert (full.width(), full.height()) == (800, 600)
    left, right = full.pixelColor(10, 300), full.pixelColor(790, 300)
    assert left.green() > 150 and right.red() > 150      # right way round, real colours
    thumb = media_viewer._image_thumbnail(data, '.jp2', 128)
    assert thumb is not None and max(thumb.width(), thumb.height()) == 128
    # an extensionless codestream: by its header
    assert media_viewer._load_qimage(_jp2(80, 60, no_jp2=True), '').width() == 80
