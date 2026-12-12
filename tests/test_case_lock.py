"""The window is locked while a case opens, new or reopened, and always
unlocked again: after the case-open jobs, after a new case's Process Case,
or when the open fails (owner request 2026-12-11)."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT, os.path.join(ROOT, "tests")]


def _window():
    from PySide6.QtWidgets import QApplication
    from test_bookmark_tree import _main_module
    app = QApplication.instance() or QApplication([])
    w = _main_module().FastZipBrowser()
    w.show()
    return app, w


def _locked(w):
    return (not w.centralWidget().isEnabled() and not w.menuBar().isEnabled()
            and w._case_lock_overlay.isVisible())


def test_failed_open_unlocks():
    app, w = _window()
    w._case_open_begin()
    assert _locked(w)
    w._case_open_end(opened=False)
    assert not _locked(w) and w.centralWidget().isEnabled() and w.menuBar().isEnabled()
    w.close()


def test_unlocks_only_when_jobs_and_process_case_are_done():
    from concurrent.futures import Future
    from test_bookmark_tree import _settle
    app, w = _window()
    w._case_open_begin()
    gen = w._case_open_gen
    job = Future()
    w._track_load_job("x", job)
    w._process_dialog_waits = 1                 # Process Case still to open
    w._unlock_case_when_idle(gen)
    _settle(app, lambda: False, 0.5)
    assert _locked(w)
    w._process_dialog_waits = 0
    _settle(app, lambda: False, 0.5)
    assert _locked(w)                           # a case-open job still running
    job.set_result(None)
    assert _settle(app, lambda: not _locked(w), 2)
    # a newer open's lock is not undone by an older open's wait
    w._case_open_begin()
    w._unlock_case_when_idle(gen)
    _settle(app, lambda: False, 0.5)
    assert _locked(w)
    w._case_open_end(opened=False)
    w.close()
