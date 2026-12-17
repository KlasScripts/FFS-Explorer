"""Worker processes end when the app that started them is gone (B-100).

A spawn worker does not notice its parent dying: after a crash, a killed
run or a forced exit, pool workers kept running (on Windows until the PC
restarted). Each worker started here runs a small thread that waits on its
parent's sentinel (a process handle on Windows, the end of a pipe on
macOS / Linux) and exits the moment the parent is gone.

spawn_pool() and spawn_process() replace ProcessPoolExecutor(...) and
ctx.Process(...) for every worker the app starts. Qt-free."""
import multiprocessing as mp
import os
import threading


def watch_parent() -> None:
    """In a worker: exit at once when the parent process ends. Does nothing
    in the main process."""
    parent = mp.parent_process()
    if parent is None:
        return
    sentinel = parent.sentinel
    if sentinel is None:
        return

    def _wait():
        try:
            from multiprocessing.connection import wait
            wait([sentinel])
        except Exception:
            return
        os._exit(1)

    threading.Thread(target=_wait, name='parent-watch', daemon=True).start()


def _pool_init(initializer, initargs):
    watch_parent()
    if initializer is not None:
        initializer(*initargs)


def spawn_pool(workers, initializer=None, initargs=()):
    """A ProcessPoolExecutor of spawn workers that each watch the parent.
    Looks the class up at call time, so tests can replace it."""
    import concurrent.futures
    return concurrent.futures.ProcessPoolExecutor(
        workers, mp_context=mp.get_context('spawn'),
        initializer=_pool_init, initargs=(initializer, tuple(initargs)))


def _process_main(target, args, kwargs):
    watch_parent()
    return target(*args, **kwargs)


def spawn_process(target, args=(), kwargs=None, **process_kw):
    """A spawn Process that watches the parent, then runs target(*args)."""
    return mp.get_context('spawn').Process(
        target=_process_main, args=(target, tuple(args), dict(kwargs or {})),
        **process_kw)
