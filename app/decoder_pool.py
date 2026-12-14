"""One replaceable pool of spawn worker processes, as the decoders use it
(jp2_decode, video_decode, thumb_decode): started on first use with the
module's current worker count, dropped when broken or stuck (the next use
starts a new one), shut down at app close. Qt-free."""
import multiprocessing as mp
import threading
from concurrent.futures import ProcessPoolExecutor


class DecoderPool:
    def __init__(self, processes, initializer=None):
        """*processes*: called at each start, so a changed Preferences
        worker count applies to the next pool."""
        self._processes = processes
        self._initializer = initializer
        self._lock = threading.Lock()
        self._pool = None

    def get(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(max(1, int(self._processes())),
                                                 mp_context=mp.get_context('spawn'),
                                                 initializer=self._initializer)
            return self._pool

    def current(self):
        """The running pool, or None; never starts one."""
        with self._lock:
            return self._pool

    def drop(self, pool=None, kill: bool = False) -> None:
        """Forget a broken or stuck pool (the current one if *pool* is
        None); the next get() starts a new one. *kill* ends its processes
        at once."""
        with self._lock:
            if pool is None:
                pool = self._pool
            if self._pool is pool:
                self._pool = None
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

    def shutdown(self) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
