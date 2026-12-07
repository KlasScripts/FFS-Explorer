"""off_window.py — the one way window code runs work that grows with the case.

The rule (2026-12-05, after the freeze check found the same cause behind
every window freeze): the window thread only does work bounded by what is
on screen. Anything that grows with the case (all files, all media, all
folders in a scope, every event, every parser) is done here and the window
gets the finished result. Each freeze before this was a separate
hand-written fix; on the 2.5-million-entry synthetic iPhone the same code
paths froze the window up to 1.3 s.

    off_window.run('media list', compute, paths, done=self._media_list_ready,
                   still_valid=lambda: self._case_dir == case_dir)

* ``fn(*args)`` runs on one of a few long-lived worker threads (never a new
  thread per job: Thread.start waits for the new thread to get Python's
  lock, which froze the window 0.22 s beside busy workers).
* ``done(result)`` runs on the window thread, only if this is still the
  newest run for its *key* (a newer request, or ``cancel(key)``, drops it)
  and ``still_valid()`` (if given) is true there — e.g. the same case is
  still open.
* An exception goes to ``failed(message)`` on the window thread, or to the
  log; never swallowed.

A worker thread still shares Python's lock with the window: Python code is
fine (the lock is handed over every 0.5 ms), but ONE call over a whole
case-sized collection (``sorted``, ``list.sort``, ``set()``, ``dict.fromkeys``,
``bytes()`` of a big buffer, ``fetchall``) holds it until done and freezes
the window with it. Use the chunked helpers here (``sorted_chunked``,
``dedupe_chunked``), or a worker process for long pure-Python work
(ASSUMPTIONS.md A-81).

A worker's signals to the window are work for the window too: Qt handles
queued signals before its timers, so a signal per item (a progress update
per file over 80,000 files) keeps the window busy for minutes. Pace
progress with ``Pace``; send a case-sized result as ``Signal(object)``,
never ``Signal(dict)`` / ``Signal(list)`` (those are copied through a Qt
map on the window thread, about 2 s per 300,000 entries).
"""
from __future__ import annotations

import heapq
import logging
import queue
import threading
import time
import traceback

CHUNK = 50_000          # items per single C call in the chunked helpers
WORKERS = 4

_log = logging.getLogger(__name__)
_latest: dict = {}      # key -> newest run number (window thread only)
_jobs: queue.Queue = queue.Queue()
_threads: list = []
_bridge = None
_lock = threading.Lock()


def _on_deliver(out) -> None:
    """On the window thread: hand a finished result to its *done*."""
    key, seq, ok, result, done, failed, still_valid = out
    if _latest.get(key) != seq:
        return                              # a newer run, or cancelled
    try:
        if still_valid is not None and not still_valid():
            return
        if ok:
            done(result)
        elif failed is not None:
            failed(result)
        else:
            _log.error('off-window job %r failed: %s', key, result)
    except Exception:
        _log.exception('off-window result handler for %r failed', key)


def _make_bridge():
    """A QObject on the window thread that a worker signals. Qt is loaded
    only here, so the chunked helpers below are usable Qt-free (db_utils,
    worker processes)."""
    from PySide6.QtCore import QObject, Signal, Slot

    class _Bridge(QObject):
        deliver = Signal(object)

        def __init__(self):
            super().__init__()
            self.deliver.connect(self._receive)

        @Slot(object)
        def _receive(self, out) -> None:
            _on_deliver(out)
    return _Bridge()


def _worker() -> None:
    while True:
        key, seq, fn, args, done, failed, still_valid = _jobs.get()
        if _latest.get(key) != seq:
            continue                            # superseded before it started
        try:
            out = (key, seq, True, fn(*args), done, failed, still_valid)
        except Exception as exc:
            out = (key, seq, False,
                   f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}",
                   done, failed, still_valid)
        try:
            _bridge.deliver.emit(out)
        except RuntimeError:
            return                              # the app is closing


def _ensure_started() -> None:
    global _bridge
    if _bridge is None:
        _bridge = _make_bridge()                # made on the window thread
    with _lock:
        while len(_threads) < WORKERS:
            t = threading.Thread(target=_worker, name=f'ffs-off-window-{len(_threads)}',
                                 daemon=True)
            t.start()
            _threads.append(t)


def run(key: str, fn, *args, done, failed=None, still_valid=None) -> int:
    """Run ``fn(*args)`` off the window thread; ``done(result)`` on the
    window thread if still the newest run for *key*. Call from the window
    thread. Returns the run number."""
    _ensure_started()
    seq = _latest[key] = _latest.get(key, 0) + 1
    _jobs.put((key, seq, fn, args, done, failed, still_valid))
    return seq


def cancel(key: str) -> None:
    """Drop the result of any run for *key* not yet delivered."""
    _latest[key] = _latest.get(key, 0) + 1


def pending(key: str, seq: int) -> bool:
    """True while run *seq* of *key* is the newest (its result may still come)."""
    return _latest.get(key) == seq


# ── chunked helpers for worker threads ────────────────────────────────────
class Pace:
    """A worker's progress signal at most once per *interval* seconds, and
    always for the last item:

        pace = off_window.Pace()
        for i, item in enumerate(items, 1):
            ...
            if pace.due(i, total):
                self.progress.emit(i, total)
    """

    def __init__(self, interval: float = 0.1):
        self.interval = interval
        self._last = float('-inf')

    def due(self, done: int | None = None, total: int | None = None) -> bool:
        now = time.monotonic()
        if (done is not None and total is not None and done >= total)                 or now - self._last >= self.interval:
            self._last = now
            return True
        return False


def merged_chunked(base: dict, extra: dict) -> dict:
    """A new dict of *base* then *extra*, built a CHUNK at a time (never one
    C call over a case-sized dict). Neither input is changed."""
    from itertools import islice
    out: dict = {}
    for src in (base, extra):
        items = iter(src.items())
        while chunk := list(islice(items, CHUNK)):
            out.update(chunk)
            yield_lock()
    return out


def yield_lock() -> None:
    """Let the window thread have Python's lock between two big steps."""
    time.sleep(0)


def sorted_chunked(items, key=None, reverse: bool = False) -> list:
    """``sorted(items, key=key, reverse=reverse)``, the same order (stable,
    ties kept in place), for a worker thread: sorted in chunks of CHUNK and
    merged by heapq.merge, so Python's lock is never held for long (one
    sort of 475,000 paths held it, freezing the window)."""
    items = items if isinstance(items, list) else list(items)
    chunks = []
    for lo in range(0, len(items), CHUNK):
        chunks.append(sorted(items[lo:lo + CHUNK], key=key, reverse=reverse))
        yield_lock()
    if len(chunks) <= 1:
        return chunks[0] if chunks else []
    return list(heapq.merge(*chunks, key=key, reverse=reverse))


def dedupe_chunked(items) -> list:
    """Each item once, first-seen order kept (``list(dict.fromkeys(items))``)
    without one call over all of them."""
    items = items if isinstance(items, list) else list(items)
    seen: dict = {}
    for lo in range(0, len(items), CHUNK):
        seen.update(dict.fromkeys(items[lo:lo + CHUNK]))
        yield_lock()
    return list(seen)


def set_chunked(items) -> set:
    """``set(items)`` without one call over all of them."""
    items = items if isinstance(items, list) else list(items)
    out: set = set()
    for lo in range(0, len(items), CHUNK):
        out.update(items[lo:lo + CHUNK])
        yield_lock()
    return out


def warm_pools(*pools) -> None:
    """Start every thread of each ThreadPoolExecutor now, at app start,
    while nothing is busy. A pool starts a thread on a job's submit, and
    Thread.start waits for the new thread to get Python's lock: beside a
    busy loading thread that froze the window 0.44 s at case open
    (2026-12-05). Each pool gets as many jobs as threads, all waiting for
    one another, so each job has a thread of its own."""
    for pool in pools:
        n = getattr(pool, '_max_workers', 1)
        gate = threading.Barrier(n)

        def meet(gate=gate):
            try:
                gate.wait(timeout=10)
            except threading.BrokenBarrierError:
                pass
        for _ in range(n):
            pool.submit(meet)


def packb_list_chunked(items: list) -> bytes:
    """``msgpack.packb(items, use_bin_type=True)``, the same bytes, packed a
    chunk at a time (each chunk packed as an array, its own header dropped
    under one header for the whole list): one packb of every folder name of
    a case held Python's lock on a worker thread and froze the window
    0.33 s at a first open (2026-12-06)."""
    import msgpack
    packer = msgpack.Packer(use_bin_type=True)
    parts = [packer.pack_array_header(len(items))]
    for lo in range(0, len(items), CHUNK):
        part = msgpack.packb(items[lo:lo + CHUNK], use_bin_type=True)
        first = part[0]
        skip = 1 if 0x90 <= first <= 0x9F else 3 if first == 0xDC else 5
        parts.append(part[skip:])
        yield_lock()
    return b''.join(parts)


def unpackb_list_chunked(raw: bytes) -> list:
    """``msgpack.unpackb(raw)`` for a packed list, an item at a time with a
    pause every CHUNK items, so a worker never unpacks it in one call."""
    import msgpack
    unp = msgpack.Unpacker(raw=False, max_buffer_size=0)
    unp.feed(raw)
    n = unp.read_array_header()
    out = []
    for i in range(n):
        out.append(unp.unpack())
        if i % CHUNK == CHUNK - 1:
            yield_lock()
    return out
