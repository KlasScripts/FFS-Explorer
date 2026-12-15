"""QThread stop/retire/reap helpers for the main window (WorkerLifecycleMixin).

Moved from FastZipBrowser in ffs-explorer.py — structure only, no behaviour
change. closeEvent stays on the window (hide, clear viewers, quit); it still
calls _stop_all_workers here.
"""
import warnings
from functools import partial

from PySide6.QtCore import Signal


class WorkerLifecycleMixin:
    """Stop, retire and reap background QThreads without blocking the GUI.

    FastZipBrowser inherits this; mixins and the window call the same
    _retire_worker / _release_worker / _stop_all_workers names as before.
    """

    def _retire_worker(self, worker):
        """Stop a QThread without blocking the GUI.

        Disconnects all its signals (so stale results are ignored), requests a
        stop, and keeps a reference until the thread actually finishes — Qt
        aborts if a running QThread is garbage-collected.  Use this instead of
        stop()+wait() when the worker may take seconds to notice the stop
        (e.g. a thumbnail worker inside an ffmpeg call).
        """
        if worker is None or not worker.isRunning():
            return
        # worker.disconnect() with no arguments raises TypeError in PySide6 —
        # it does not disconnect anything (silently swallowed here before,
        # meaning stale signals were never actually being ignored). Disconnect
        # each declared Signal explicitly instead.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for name in dir(type(worker)):
                if isinstance(getattr(type(worker), name, None), Signal):
                    try:
                        getattr(worker, name).disconnect()
                    except (RuntimeError, TypeError):
                        pass
        if hasattr(worker, 'stop'):
            worker.stop()
        else:
            worker.requestInterruption()
        self._retired_workers.append(worker)
        worker.finished.connect(partial(self._reap_retired_worker, worker))

    def _release_worker(self, worker):
        """Let go of a QThread whose results are in (or no longer wanted)
        without Python freeing it before its thread has ended: its result
        signal is sent from inside run(), so the thread is often still
        running when the handler drops the last reference, and Qt aborts
        ("QThread: Destroyed while thread '' is still running": Windows,
        LevelDB indexing, 2026-11-19). Kept in _retired_workers until
        finished, like _retire_worker, but not asked to stop."""
        if worker is None:
            return
        try:
            running = worker.isRunning()
        except RuntimeError:            # already deleted on the C++ side
            return
        if running:
            self._retired_workers.append(worker)
            worker.finished.connect(partial(self._reap_retired_worker, worker))

    def _reap_retired_worker(self, worker):
        try:
            self._retired_workers.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    def _stop_all_workers(self):
        """Stop every background QThread gracefully before the window closes.

        Qt aborts with SIGABRT if QThread is destroyed while still running, so
        all workers must be stopped before Python tears down Qt objects.
        Safe to call more than once (closeEvent + atexit both call it).
        """
        if getattr(self, '_workers_stopped', False):
            return
        self._workers_stopped = True

        # MCP server first — it's a daemon thread, but stopping it here means
        # no AI client can read the case mid-teardown.
        try:
            ctl = getattr(self, '_mcp_controller', None)
            if ctl is not None:
                ctl.stop()
        except Exception:
            pass

        def _stop(worker, method='quit'):
            try:
                if worker is None or not worker.isRunning():
                    return
                getattr(worker, method)()
                worker.wait(2000)
            except Exception:
                pass

        _stop(getattr(self, 'worker', None))
        _stop(getattr(self, '_scan_worker', None))
        _stop(getattr(self, '_single_scan_worker', None))
        _stop(getattr(self, '_hex_worker', None))
        _stop(getattr(self, '_device_info_worker', None))
        _stop(getattr(self, '_thumb_worker', None), method='stop')
        _stop(getattr(self, '_media_page_prefetch_worker', None), method='stop')
        _stop(getattr(self, '_art_media_thumb_worker', None), method='stop')
        try:
            import video_decode
            video_decode.shutdown()      # its worker processes (B-86)
            import thumb_decode
            thumb_decode.shutdown()      # the thumbnail worker processes (F-177)
        except Exception:
            pass
        self._timeline_stop_worker()
        # Keyword Search's workers, the Unified Log search among them: a
        # running QThread destroyed with the window aborts Qt, and a search's
        # ffs-unified-log process would be left running (B-100).
        try:
            self._ul_shutdown()
            self._stop_keyword_search()
        except Exception:
            pass
        _stop(getattr(self, 'ex_worker', None), method='cancel')
        _stop(getattr(self, '_sql_preview_worker', None), method='requestInterruption')
        _stop(getattr(self, '_single_file_embedded_worker', None))
        _stop(getattr(self, '_leveldb_index_worker', None), method='requestInterruption')
        for w in list(getattr(self, '_retired_workers', [])):
            # Real, pre-existing bug found 2026-09-24 while verifying the
            # Media Browser's own worker restarts (a page load, or its
            # own next-page background prefetch, each retires/restarts a
            # ThumbnailWorker — see MediaViewerMixin._load_media_page/
            # _prefetch_next_page — so _retired_workers is populated far
            # more often than before this feature existed, making this
            # loop run on close far more routinely than it used to):
            # `_stop(w, has_stop=hasattr(w, 'stop'))` passed a keyword
            # `_stop()`'s own signature (`worker, method='quit'`) doesn't
            # accept at all, raising TypeError inside a Qt eventFilter/
            # closeEvent call chain on EVERY close where a retired worker
            # was present. Fixed to actually pick the right method name,
            # which the variable name (`has_stop`) suggests was the
            # original intent.
            _stop(w, method='stop' if hasattr(w, 'stop') else 'quit')
        # SqlHitInterpretWorker instances (app/keyword_search.py) — kept in
        # a dict, not a single attribute, since more than one "Interpret as
        # SQL Record" click can be in flight at once. Each normally finishes
        # in single-digit-to-tens of milliseconds, well inside the same
        # 2-second wait() budget every other worker here already gets.
        for w in list(getattr(self, '_sql_interpret_workers', {}).values()):
            _stop(w)

