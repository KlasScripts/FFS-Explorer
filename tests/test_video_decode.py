"""Video thumbnails are decoded in worker processes (video_decode, B-86):
the window's process never runs PyAV, so a page of videos decoding can't
hold Python's lock against the window."""
import io
import os
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

av = pytest.importorskip('av')
import video_decode  # noqa: E402


def _mp4(w=64, h=48, frames=3) -> bytes:
    buf = io.BytesIO()
    out = av.open(buf, 'w', format='mp4')
    s = out.add_stream('mpeg4', rate=10)
    s.width, s.height, s.pix_fmt = w, h, 'yuv420p'
    for i in range(frames):
        fr = av.VideoFrame(w, h, 'rgb24')
        fr.planes[0].update(bytes([i * 40 % 256]) * (w * h * 3))
        for p in s.encode(fr):
            out.mux(p)
    for p in s.encode():
        out.mux(p)
    out.close()
    return buf.getvalue()


def test_first_frame_in_a_worker_from_bytes_file_and_slice(tmp_path):
    data = _mp4()
    f = tmp_path / 'v.mp4'
    f.write_bytes(data)
    zp = tmp_path / 'a.zip'
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:
        z.writestr('x/v.mp4', data)
    with zipfile.ZipFile(zp) as z:
        info = z.getinfo('x/v.mp4')
    raw = zp.read_bytes()
    off = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    assert raw[off:off + len(data)] == data
    try:
        for where in (('bytes', data), ('file', str(f)), ('slice', str(zp), off, len(data))):
            got = video_decode.result(video_decode.submit(where, 32))
            assert got is not None, where[0]
            w, h, rgb = got
            assert max(w, h) <= 32 and len(rgb) == w * h * 3
    finally:
        video_decode.shutdown()


def test_not_a_video_gives_none_and_a_stopped_caller_lets_go():
    try:
        assert video_decode.result(video_decode.submit(('bytes', b'not a video' * 100), 32)) is None
        fut = video_decode.submit(('bytes', _mp4()), 32)
        assert video_decode.result(fut, stopped=lambda: True) is None
    finally:
        video_decode.shutdown()


def test_the_window_process_does_not_import_pyav():
    src = open(os.path.join(ROOT, 'app', 'media_viewer.py'), encoding='utf-8').read()
    assert '\nimport av\n' not in src and 'av.open(' not in src
