"""JPEG 2000 decoding in worker processes.

Qt has no JPEG 2000 reader on Windows (on macOS it borrows Apple's), so
the app decodes JPEG 2000 with Pillow's OpenJPEG decoder. That runs in a
pool of worker processes, never in the window's process: a damaged file
that crashes the decoder ends one worker, not the app (owner, 2026-12-02,
after a crash on Safari cache images: "have the decode done on a
different thread, in fact many"). Several decode at once, one per worker.

decode() returns raw pixels (mode, width, height, bytes) for the caller to
turn into a QImage; to_png() returns PNG bytes, for a page rebuilt from a
web cache (a browser page cannot show JPEG 2000). Both return None when the
file cannot be decoded, a worker dies on it, or it takes longer than
TIMEOUT_S. Qt-free; the pool starts on first use.
"""
import io
import multiprocessing as mp
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as _FutureTimeout
from concurrent.futures.process import BrokenProcessPool

PROCESSES = 4        # set from Preferences ▸ Performance (CPU-heavy) by ffs-explorer.py
TIMEOUT_S = 60

JP2_SIGNATURE = b'\x00\x00\x00\x0cjP  \r\n\x87\n'   # JP2/JPX file format box
J2K_SIGNATURE = b'\xff\x4f\xff\x51'                 # raw codestream (SOC, SIZ)
# The extensions Pillow's OpenJPEG plugin reads (.jpm compound files: no)
EXTENSIONS = frozenset({'.jp2', '.j2k', '.j2c', '.jpc', '.jpf', '.jpx'})


def is_jpeg2000(data: bytes) -> bool:
    return data[:12] == JP2_SIGNATURE or data[:4] == J2K_SIGNATURE


# ── in the worker process ────────────────────────────────────────────────

def _open(data: bytes, max_side):
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    if max_side:
        # decode at the smallest resolution level still at least max_side
        # (JPEG 2000 stores each half size: no full-size decode for a thumbnail)
        w, h = im.size
        r = 0
        while r < 5 and max(w, h) >> (r + 1) >= max_side:
            r += 1
        im.reduce = r
    im.load()
    if im.mode not in ('RGB', 'RGBA'):
        im = im.convert('RGBA' if 'A' in im.getbands() or im.mode in ('LA', 'PA') else 'RGB')
    return im


def _decode_job(data: bytes, max_side):
    im = _open(data, max_side)
    return im.mode, im.size[0], im.size[1], im.tobytes()


def _png_job(data: bytes):
    buf = io.BytesIO()
    _open(data, None).save(buf, 'PNG')
    return buf.getvalue()


# ── in the app ───────────────────────────────────────────────────────────

_lock = threading.Lock()
_pool = None


def _get_pool():
    global _pool
    with _lock:
        if _pool is None:
            _pool = ProcessPoolExecutor(max(1, int(PROCESSES)),
                                        mp_context=mp.get_context('spawn'))
        return _pool


def _drop_pool(pool, kill: bool = False) -> None:
    """Forget a broken or stuck pool; the next call starts a new one."""
    global _pool
    with _lock:
        if _pool is pool:
            _pool = None
    if kill:
        for p in list(getattr(pool, '_processes', {}).values()):
            try:
                p.kill()
            except Exception:
                pass
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass


def _run(fn, *args):
    """fn(*args) in a worker. A pool broken by a worker that died (on this
    file or another one decoding beside it) is replaced and the file tried
    once more; dying again, it is taken to be this file."""
    for _attempt in range(2):
        pool = _get_pool()
        try:
            return pool.submit(fn, *args).result(timeout=TIMEOUT_S)
        except BrokenProcessPool:
            _drop_pool(pool)
            continue
        except _FutureTimeout:
            _drop_pool(pool, kill=True)
            return None
        except Exception:
            return None      # not decodable (Pillow said so)
    return None


def decode(data: bytes, max_side: int | None = None):
    """(mode, width, height, pixels) of a JPEG 2000 image, mode 'RGB' or
    'RGBA'; with *max_side*, decoded at a reduced resolution level no
    smaller than it. None if it cannot be decoded."""
    return _run(_decode_job, data, max_side)


def to_png(data: bytes) -> bytes | None:
    return _run(_png_job, data)


def shutdown() -> None:
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
