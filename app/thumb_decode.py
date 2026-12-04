"""Thumbnails (pictures and videos) made in worker processes (F-177 phase 2).

Every thumbnail the Media Browser, the File Browser's preview grid and
report media columns show is read, decoded, shrunk and JPEG-encoded here,
in a pool of worker processes. The window's process then only turns the
finished pixels into a QImage. Decoding on threads of the window's process
held Python's lock against the window: switching view while a page decoded
left the Windows exe "Not Responding" for minutes (B-86, B-98). A worker
process has its own lock, so nothing it does can hold up the window, and a
file that crashes a decoder ends that worker only.

The decode rules are unchanged (ASSUMPTIONS.md A-64): EXIF/TIFF orientation
through QImageReader.setAutoTransform, HEIC through pillow_heif where Qt has
no codec (it rotates while decoding, so nothing rotates it again), JPEG 2000
through Pillow's OpenJPEG at a reduced resolution level, video through its
first frame and the stream's display rotation (video_decode.first_frame);
always the file's own pixels, never an embedded preview. The functions are
also used directly in the window's process (media_viewer imports them).

If the worker processes can't decode (for example a build where Qt's image
plugins don't load in a child process), available() is False and the
caller decodes in its own process as before.
"""
import io
import multiprocessing as mp
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from PySide6.QtCore import QBuffer, QIODevice, QSize, Qt
from PySide6.QtGui import QImage, QImageReader

import jp2_decode

PROCESSES = 2        # set from Preferences ▸ Performance (CPU-heavy) by ffs-explorer.py
TIMEOUT_S = 30       # one file; a worker past it is ended

WHY_UNREADABLE = "Can't be read"
WHY_EMPTY = "Empty file (0 bytes)"
WHY_NOT_MEDIA = "Not a picture or video"
WHY_UNDECODABLE = "Can't decode"

_IN_WORKER = False   # True in a worker process: JPEG 2000 decoded right here
_heif_opener_registered = False


# ── decoding (in a worker process, or the window's for the full view) ────

def _scale_thumb(img: QImage, size: int) -> QImage:
    return img.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)


def _jp2_to_qimage(data: bytes, max_side: int | None = None) -> QImage | None:
    """A JPEG 2000 image: Qt has no JPEG 2000 reader on Windows, and a
    damaged file that crashes the decoder must not take the app with it, so
    in the window's process it is decoded in jp2_decode's worker process; in
    a thumbnail worker process (already apart from the app) right here. On
    every platform, so the result is the same everywhere. JPEG 2000 has no
    EXIF orientation to apply."""
    if _IN_WORKER:
        try:
            out = jp2_decode._decode_job(data, max_side)
        except Exception:
            out = None
    else:
        out = jp2_decode.decode(data, max_side)
    if out is None:
        return None
    mode, w, h, pixels = out
    fmt = QImage.Format.Format_RGBA8888 if mode == 'RGBA' else QImage.Format.Format_RGB888
    img = QImage(pixels, w, h, (4 if mode == 'RGBA' else 3) * w, fmt)
    return img.copy()      # own its pixels (the bytes object goes away)


def _heif_to_qimage(data: bytes, max_side: int | None = None) -> QImage | None:
    """Decode HEIC/HEIF bytes via pillow_heif (Windows has no HEIC codec for
    Qt), right way up, optionally shrunk so its longer side is *max_side*.

    pillow_heif (1.x, the version bundled since at least v0.50.13) already
    applies the file's rotation while decoding — it returns a portrait photo
    as 3024x4032 — and records the original value in
    info['original_orientation'] only for reference. An earlier version of
    _load_qimage wrote that value back and ran exif_transpose, rotating
    every rotated photo a second time: 73 of 137 IOS17 HEIC photos showed
    sideways on Windows (checked against iOS's own PhotoData thumbnails;
    137/137 right without the second rotation). Pinned by
    tests/test_media_decode.py with a synthetic Orientation=6 HEIC."""
    try:
        import pillow_heif
        global _heif_opener_registered
        if not _heif_opener_registered:
            pillow_heif.register_heif_opener()
            _heif_opener_registered = True
        from PIL import Image

        pil_img = Image.open(io.BytesIO(data))
        if max_side and max(pil_img.size) > max_side:
            pil_img.thumbnail((max_side, max_side))
        pil_img = pil_img.convert('RGB')
        qimg = QImage(pil_img.tobytes('raw', 'RGB'), pil_img.width, pil_img.height,
                      pil_img.width * 3, QImage.Format.Format_RGB888)
        return qimg.copy()   # detach from the Python bytes object's own lifetime
    except Exception:
        return None


def _image_thumbnail(data: bytes, ext: str, size: int) -> QImage | None:
    """A *size*-box thumbnail of an image, from its own pixels (never an
    embedded EXIF/HEIC preview, which can be stale after an edit), with
    the same orientation rule as media_viewer._load_qimage (ASSUMPTIONS.md
    A-64).

    The decoder is asked for at most 2x the box (QImageReader.setScaledSize;
    libjpeg then decodes at 1/2-1/8 scale) and the result smooth-scaled to
    the box: 26-58 ms instead of 161-186 ms for a 12 MP JPEG, same size and
    orientation. HEIC on Windows takes the pillow_heif route (full decode,
    then shrunk before the Qt conversion). JPEG 2000 is decoded at a
    reduced resolution level (_jp2_to_qimage)."""
    if jp2_decode.is_jpeg2000(data):
        img = _jp2_to_qimage(data, max_side=2 * size)
        return _scale_thumb(img, size) if img is not None else None
    reader = QImageReader()
    buf = QBuffer()
    buf.setData(data)
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    reader.setDevice(buf)
    reader.setAutoTransform(True)
    src = reader.size()
    if src.isValid() and max(src.width(), src.height()) > 2 * size:
        f = (2 * size) / max(src.width(), src.height())
        reader.setScaledSize(QSize(max(1, round(src.width() * f)),
                                   max(1, round(src.height() * f))))
    img = reader.read()
    if img.isNull():
        if ext.lower() not in ('.heic', '.heif'):
            return None
        img = _heif_to_qimage(data, max_side=2 * size)
        if img is None:
            return None
    return _scale_thumb(img, size)


def _video_frame_thumbnail(source, size: int) -> QImage | None:
    import video_decode
    got = video_decode.first_frame(source, 2 * size)
    if not got:
        return None
    w, h, rgb = got
    return _scale_thumb(QImage(rgb, w, h, w * 3, QImage.Format.Format_RGB888).copy(), size)


def encode_jpeg(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, 'JPEG', 85)
    data = bytes(buf.data())
    buf.close()
    return data


def pack(img: QImage, with_jpeg: bool) -> tuple:
    """('ok', w, h, rgba bytes, jpeg bytes or b'') for sending to the app."""
    rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = rgba.width(), rgba.height()
    pixels = bytes(rgba.constBits())[:rgba.bytesPerLine() * h]
    if rgba.bytesPerLine() != 4 * w:
        pixels = b''.join(pixels[y * rgba.bytesPerLine():y * rgba.bytesPerLine() + 4 * w]
                          for y in range(h))
    return ('ok', w, h, pixels, encode_jpeg(img) if with_jpeg else b'')


def unpack(res) -> tuple[QImage | None, str | None, bytes]:
    """(QImage or None, why there is none, jpeg bytes) from a job's result."""
    if not res or res[0] != 'ok':
        return None, (res[1] if res and len(res) > 1 else WHY_UNDECODABLE), b''
    _ok, w, h, pixels, jpeg = res
    img = QImage(pixels, w, h, 4 * w, QImage.Format.Format_RGBA8888).copy()
    return img, None, jpeg


# ── in the worker process ────────────────────────────────────────────────

def _open_where(where):
    kind = where[0]
    if kind == 'slice':
        import video_decode
        return video_decode._Slice(where[1], where[2], where[3]), where[3]
    if kind == 'file':
        import os
        return open(where[1], 'rb'), os.path.getsize(where[1])
    return io.BytesIO(where[1]), len(where[1])


def make_thumbnail(where, ext: str, size: int, with_jpeg: bool = True) -> tuple:
    """The job: *where* is ('slice', zip path, offset, size), ('file', path)
    or ('bytes', data). Returns pack()'s tuple, or ('fail', WHY_*)."""
    from header_scan import sniff_media_kind
    try:
        src, n = _open_where(where)
    except Exception:
        return ('fail', WHY_UNREADABLE)
    try:
        if n == 0:
            return ('fail', WHY_EMPTY)
        try:
            kind = sniff_media_kind(ext, b'') or sniff_media_kind(ext, src.read(4096))
            src.seek(0)
        except Exception:
            return ('fail', WHY_UNREADABLE)
        if kind == 'video':
            try:
                img = _video_frame_thumbnail(src, size)
            except Exception:
                img = None
        elif kind == 'image':
            try:
                data = src.read()
            except Exception:
                return ('fail', WHY_UNREADABLE)
            img = _image_thumbnail(data, ext, size)
        else:
            return ('fail', WHY_NOT_MEDIA)
        if img is None or img.isNull():
            return ('fail', WHY_UNDECODABLE)
        return pack(img, with_jpeg)
    finally:
        try:
            src.close()
        except Exception:
            pass


def _worker_init():
    global _IN_WORKER
    _IN_WORKER = True


def _selftest_job():
    """A tiny JPEG made and read back here: proves Qt's image plugins load
    in a worker process (the frozen build included)."""
    img = QImage(8, 6, QImage.Format.Format_RGB888)
    img.fill(0x336699)
    res = make_thumbnail(('bytes', encode_jpeg(img)), '.jpg', 4, False)
    return bool(res and res[0] == 'ok')


# ── in the app ───────────────────────────────────────────────────────────

_lock = threading.Lock()
_pool = None
_available = None    # None: not checked yet


def _get_pool():
    global _pool
    with _lock:
        if _pool is None:
            _pool = ProcessPoolExecutor(max(1, int(PROCESSES)),
                                        mp_context=mp.get_context('spawn'),
                                        initializer=_worker_init)
        return _pool


def drop_pool(pool=None, kill: bool = False) -> None:
    """Forget a broken or stuck pool (the current one if *pool* is None);
    the next submit starts a new one. *kill* ends its processes at once."""
    global _pool
    with _lock:
        if pool is None:
            pool = _pool
        if _pool is pool:
            _pool = None
    if pool is None:
        return
    if kill:
        for p in list((getattr(pool, '_processes', None) or {}).values()):
            try:
                p.kill()
            except Exception:
                pass
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass


def available() -> bool:
    """Whether worker processes make thumbnails (checked once, up to 60 s,
    on the caller's thread: never call from the window thread)."""
    global _available
    if _available is not None:
        return _available
    with _lock:
        if _available is not None:
            return _available
    ok = False
    for _attempt in range(2):
        pool = _get_pool()
        try:
            ok = bool(pool.submit(_selftest_job).result(timeout=60))
            break
        except BrokenProcessPool:
            drop_pool(pool)
        except Exception:
            drop_pool(pool, kill=True)
            break
    _available = ok
    if not ok:
        # the log line's code location says it: thumbnails fell back to threads
        try:
            import startup_log
            startup_log.message('warning', 'thumbnail worker processes unavailable')
        except Exception:
            pass
    return ok


def submit(where, ext: str, size: int, with_jpeg: bool = True):
    """Start one thumbnail; a Future of make_thumbnail's result, or None
    when no worker process can be started."""
    for _attempt in range(2):
        pool = _get_pool()
        try:
            return pool.submit(make_thumbnail, where, ext, size, with_jpeg)
        except BrokenProcessPool:
            drop_pool(pool)
        except Exception:
            return None
    return None


BROKEN = ('broken',)   # the job's worker died, or its pool was ended: not the file's verdict


def _drop_if_broken() -> None:
    """Drop the current pool only if it is the broken one (another thumbnail
    worker may already have started a healthy replacement)."""
    with _lock:
        pool = _pool
    if pool is not None and getattr(pool, '_broken', False):
        drop_pool(pool)


def outcome(fut) -> tuple:
    """A finished Future's result as make_thumbnail gives it. BROKEN when its
    worker process died or its pool was ended (cancelled with it): any file
    in flight then gets that, not only the one that crashed, so the caller
    tries it again rather than labelling it. Other errors: ('fail', ...)."""
    if fut.cancelled():
        return BROKEN
    try:
        return fut.result(timeout=0)
    except BrokenProcessPool:
        _drop_if_broken()
        return BROKEN
    except Exception:
        return ('fail', WHY_UNDECODABLE)


def stuck(started: dict, now: float | None = None) -> bool:
    """Whether any running job of {future: start time} is past TIMEOUT_S."""
    now = time.monotonic() if now is None else now
    return any(f.running() and now - t > TIMEOUT_S for f, t in started.items())


def shutdown() -> None:
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
