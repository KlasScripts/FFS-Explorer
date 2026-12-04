"""Video thumbnails decoded in worker processes.

The Media Browser's video thumbnails (first decoded frame, PyAV) used to be
decoded on threads of the window's process. On the Windows exe (Python
3.12) switching bookmark groups or the type filter while a page of videos
was still decoding left the window "Not Responding" for 3-10+ minutes,
every time (5 of 5, v0.50.102, IOS17 test image, 2026-12-04): the decode
threads kept Python's lock, so the window thread (and the freeze logger)
almost never ran, and every view change added another worker's decodes
on top. A worker process has its own Python lock, so decoding there can
never hold up the window, however many videos are queued.

Each job reads the video straight from the archive by offset (only the
container index and the packets up to the first frame), or from a local
file, or from bytes for a compressed entry. It stops after MAX_PACKETS
packets without a picture, so a video with nothing decodable (Snapchat
PREFETCH files) is not read to its end over a network share. TIMEOUT_S
ends a stuck worker. Returns (width, height, rgb24 bytes) or None.
Qt-free; the pool starts on first use.
"""
import multiprocessing as mp
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures import TimeoutError as _FutureTimeout
from concurrent.futures.process import BrokenProcessPool

PROCESSES = 2        # set from Preferences ▸ Performance (CPU-heavy) by ffs-explorer.py
TIMEOUT_S = 30
MAX_PACKETS = 300    # packets demuxed without a decoded picture before giving up


# ── in the worker process ────────────────────────────────────────────────

class _Slice:
    """read/seek/tell view of bytes data_offset..+size of *path*."""

    def __init__(self, path: str, offset: int, size: int):
        self._fh = open(path, 'rb')
        self._base, self._size, self._pos = offset, size, 0

    def read(self, n=-1):
        if n is None or n < 0:
            n = self._size - self._pos
        n = max(0, min(n, self._size - self._pos))
        if not n:
            return b''
        self._fh.seek(self._base + self._pos)
        data = self._fh.read(n)
        self._pos += len(data)
        return data

    def seek(self, offset, whence=0):
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        elif whence == 2:
            self._pos = self._size + offset
        return self._pos

    def tell(self):
        return self._pos

    def close(self):
        self._fh.close()


def first_frame(source, max_side: int):
    """(width, height, rgb24 bytes) of *source*'s first decoded frame,
    shrunk to fit max_side and turned by the stream's display rotation
    (iPhone portrait video is stored 1920x1080 with rotation -90). None if
    no frame decodes within MAX_PACKETS packets."""
    import av
    container = av.open(source)
    try:
        if not container.streams.video:
            return None
        stream = container.streams.video[0]
        # one decoding thread: several jobs run at once already, and
        # FFmpeg's own frame threads per job oversubscribed the CPU
        stream.thread_type = 'NONE'
        stream.thread_count = 1
        packets = 0
        for packet in container.demux(stream):
            packets += 1
            for frame in packet.decode():
                w, h = frame.width, frame.height
                f = min(1.0, max_side / max(w, h))
                small = frame.reformat(width=max(1, round(w * f)),
                                       height=max(1, round(h * f)), format='rgb24')
                pil = small.to_image()
                rotation = int(getattr(frame, 'rotation', 0) or 0)
                if rotation % 360:
                    # PIL turns counter-clockwise for a positive angle; the
                    # display matrix's -90 means "turn 90 clockwise to show".
                    pil = pil.rotate(rotation, expand=True)
                return pil.width, pil.height, pil.tobytes('raw', 'RGB')
            if packets >= MAX_PACKETS:
                return None
        return None
    finally:
        container.close()


def _job(where, max_side: int):
    """*where*: ('slice', path, offset, size), ('file', path) or ('bytes', data)."""
    import io
    kind = where[0]
    if kind == 'slice':
        src = _Slice(where[1], where[2], where[3])
    elif kind == 'file':
        src = open(where[1], 'rb')
    else:
        src = io.BytesIO(where[1])
    try:
        return first_frame(src, max_side)
    except Exception:
        return None
    finally:
        try:
            src.close()
        except Exception:
            pass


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
        for p in list((getattr(pool, '_processes', None) or {}).values()):
            try:
                p.kill()
            except Exception:
                pass
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass


def submit(where, max_side: int):
    """Start decoding; returns a Future (result: see _job), or None when no
    worker process can be started."""
    for _attempt in range(2):
        pool = _get_pool()
        try:
            return pool.submit(_job, where, max_side)
        except BrokenProcessPool:
            _drop_pool(pool)
        except Exception:
            return None
    return None


def result(fut, stopped=lambda: False):
    """The Future's result, waiting at most TIMEOUT_S (0.2 s steps, so a
    *stopped()* caller lets go at once). A worker that dies breaks the pool,
    which is replaced; one that runs past TIMEOUT_S is killed."""
    if fut is None:
        return None
    waited = 0.0
    while True:
        if stopped():
            fut.cancel()
            return None
        try:
            return fut.result(timeout=0.2)
        except _FutureTimeout:
            waited += 0.2
            if waited >= TIMEOUT_S:
                pool = _pool
                if pool is not None:
                    _drop_pool(pool, kill=True)
                return None
        except BrokenProcessPool:
            pool = _pool
            if pool is not None:
                _drop_pool(pool)
            return None
        except Exception:
            return None


def shutdown() -> None:
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
