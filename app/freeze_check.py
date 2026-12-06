"""Scripted freeze check: a release gate for "the window never stops".

Run the app with ``--freeze-check <plan.json>`` (source or the built exe;
`scripts/freeze_check.py` writes the plan, starts the app and reads the
result). The app opens the plan's case, walks the main views in a fixed
order (folder tree, File Browser, Media Browser pages and kinds, a report,
the Timeline), then writes every window freeze over the plan's limit to
the result file and quits. Each freeze carries the step it happened in and
freeze_log's text (the window thread's stack: the code to fix).

Plan (JSON): ``zip``, ``case_dir`` (an existing case of that zip: the case
is not asked for), ``out`` (result JSON), optional ``limit_s`` (default
0.25), ``processing_limit_s`` (default 1.0), ``settle_s`` (time given to
each step's background work, default 6).

Two limits (owner, 2026-12-06): using the window must not stutter at all
(``limit_s``, every step where the examiner clicks and browses); a short
stall while a processing stage runs that the examiner is waiting on
(PROCESSING_STEPS: starting, opening the case and its background jobs) is
acceptable up to ``processing_limit_s``, well short of a busy cursor or
"Not Responding". Every freeze over ``limit_s`` is still recorded, with the
limit of its step and whether it went over it.
Dialogs that open on their own (Process Case on a new case, the iOS
System Check) are closed and listed in the result.

Nothing here runs unless the app was started with --freeze-check.
"""
from __future__ import annotations

import json
import threading
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

import freeze_log

TICK_MS = 100
CASE_OPEN_TIMEOUT_S = 900
# the steps where a processing stage runs and the examiner is waiting
PROCESSING_STEPS = frozenset({'startup', 'open case (to the tree in)', 'after case open'})


class FreezeCheck:
    def __init__(self, window, plan: dict):
        self.w = window
        self.plan = plan
        self.limit = float(plan.get('limit_s', 0.25))
        self.processing_limit = float(plan.get('processing_limit_s', 1.0))
        self.settle = float(plan.get('settle_s', 6))
        self.step = 'startup'
        self.steps: list[dict] = []
        self.freezes: list[dict] = []
        self.dialogs: list[str] = []
        self.notes: list[str] = []
        self._lock = threading.Lock()
        self._t_step = time.monotonic()
        self._gen = self._script()
        self._wait = None          # (condition, deadline) of the current step
        freeze_log.THRESHOLD_S = self.limit
        freeze_log.listeners.append(self._on_freeze)
        self._timer = QTimer(window)
        self._timer.timeout.connect(self._tick)

    # ── recording ──────────────────────────────────────────────────────
    def _on_freeze(self, seconds: float, text: str) -> None:
        # watcher thread; the step can't change during a freeze (it is
        # changed on the window thread, which was the one stopped)
        with self._lock:
            self.freezes.append({'step': self.step, 'seconds': round(seconds, 3), 'where': text})

    def _shown(self) -> str:
        """What the window shows after a step (counts only, no names): the
        Media Browser's list and page, the File Browser's rows."""
        w = self.w
        try:
            if w.center_tabs.currentIndex() == 1:
                return (f"media list {len(w._media_all_paths):,}, "
                        f"page {w._media_model.rowCount():,}")
            return f"file rows {w.file_model.rowCount():,}"
        except Exception as exc:
            return f'? ({type(exc).__name__})'

    def _begin(self, name: str) -> None:
        now = time.monotonic()
        if self.step != 'startup':
            self.steps.append({'step': self.step, 'seconds': round(now - self._t_step, 2),
                               'shown': self._shown()})
        with self._lock:
            self.step = name
        self._t_step = now

    # ── driving ────────────────────────────────────────────────────────
    def start(self) -> None:
        QTimer.singleShot(1500, self._timer.start)   # after the window is up
        self._timer.setInterval(TICK_MS)

    def _tick(self) -> None:
        modal = QApplication.activeModalWidget()
        if modal is not None:
            self.dialogs.append(f'{self.step}: {modal.windowTitle()}')
            try:
                modal.reject()
            except Exception:
                modal.close()
            return
        if self._wait is not None:
            cond, deadline = self._wait
            try:
                done = cond()
            except Exception:
                done = False
            if not done and time.monotonic() < deadline:
                return
            if not done:
                self.notes.append(f'{self.step}: gave up waiting after '
                                  f'{round(time.monotonic() - self._t_step)} s')
            self._wait = None
        try:
            name, action, cond, timeout = next(self._gen)
        except StopIteration:
            self._finish()
            return
        except Exception as exc:
            self.notes.append(f'{self.step}: script error {type(exc).__name__}: {exc}')
            self._finish()
            return
        self._begin(name)
        self._wait = (cond, time.monotonic() + timeout)

        def run():
            try:
                action()
            except Exception as exc:
                self.notes.append(f'{name}: {type(exc).__name__}: {exc}')
        # Not inside this tick: Qt does not deliver a timer again while its
        # own handler runs, so a modal dialog an action opens (its exec)
        # could never be closed by the next tick (a dialog
        # stayed open 586 s, 2026-12-05).
        QTimer.singleShot(0, run)

    def _settled(self):
        t = time.monotonic() + self.settle
        return lambda: time.monotonic() >= t

    def _script(self):
        w = self.w
        zip_path, case_dir = self.plan['zip'], self.plan['case_dir']

        def open_case():
            w._get_or_ask_case_dir = lambda _z: case_dir
            w.start_loading(zip_path)

        def case_ready():
            return (w.full_metadata is not None and getattr(w, '_tree_done', False)
                    and getattr(w, '_open_timing', None) is None)
        yield 'open case (to the tree in)', open_case, case_ready, CASE_OPEN_TIMEOUT_S
        yield 'after case open', lambda: None, self._settled(), self.settle + 1

        root = w.tree_model.index(0, 0)

        def expand_tree():
            idx = root
            for _ in range(4):
                if not idx.isValid():
                    break
                w.tree_view.expand(idx)
                QApplication.processEvents()
                idx = w.tree_model.index(0, 0, idx)
        yield 'expand folder tree', expand_tree, self._settled(), self.settle + 1

        def click_root():
            w.tree_view.setCurrentIndex(root)
            w._on_tree_clicked(root)
        yield 'File Browser: whole file system', click_root, self._settled(), self.settle * 2

        yield 'Media Browser: User Media', w._show_user_created_media, self._settled(), self.settle * 2
        for n in (2, 3):
            yield f'Media Browser: page {n}', w._on_media_next_page, self._settled(), self.settle + 1
        for label, btn in (('Videos', '_media_type_video_btn'), ('Pictures', '_media_type_picture_btn'),
                           ('Graphics', '_media_type_graphics_btn'), ('All', '_media_type_all_btn')):
            yield (f'Media Browser: {label}', getattr(w, btn).click, self._settled(),
                   self.settle + 1)

        def open_report():
            w.center_tabs.setCurrentIndex(3)
            idx = self._first_report(w._art_tree_model)
            if idx is None:
                self.notes.append('no report in this case: report step skipped')
                return
            w._art_tree_view.setCurrentIndex(idx)
            w._on_art_tree_clicked(idx)
        yield 'Artifact Viewer: first report', open_report, self._settled(), self.settle * 2

        yield 'Timeline', lambda: w.center_tabs.setCurrentIndex(4), self._settled(), self.settle * 3
        yield 'File Browser tab', lambda: w.center_tabs.setCurrentIndex(0), self._settled(), self.settle + 1

    @staticmethod
    def _first_report(model):
        from artifact_viewer import _ART_GROUP
        def walk(parent):
            for r in range(model.rowCount(parent)):
                idx = model.index(r, 0, parent)
                val = idx.data(Qt.ItemDataRole.UserRole)
                # a report itself (its app node shows it), never a tool node,
                # which opens a dialog instead
                if isinstance(val, str) and val.startswith(_ART_GROUP):
                    return idx
                found = walk(idx)
                if found is not None:
                    return found
            return None
        from PySide6.QtCore import QModelIndex
        return walk(QModelIndex())

    def limit_for(self, step: str) -> float:
        return self.processing_limit if step in PROCESSING_STEPS else self.limit

    def _finish(self) -> None:
        self._timer.stop()
        self._begin('quit')
        # a freeze still running at the end is not lost: wait for the watcher
        time.sleep(freeze_log.SAMPLE_S * 3)
        with self._lock:
            freezes = list(self.freezes)
        for f in freezes:
            f['limit_s'] = self.limit_for(f['step'])
            f['over_limit'] = f['seconds'] >= f['limit_s']
        over = [f for f in freezes if f['over_limit']]
        result = {
            'limit_s': self.limit,
            'processing_limit_s': self.processing_limit,
            'processing_steps': sorted(PROCESSING_STEPS),
            'passed': not over and not any('gave up' in n for n in self.notes),
            'freezes': freezes,
            'longest_s': max((f['seconds'] for f in freezes), default=0.0),
            'steps': self.steps,
            'dialogs_closed': self.dialogs,
            'notes': self.notes,
        }
        try:
            from version import app_version
            result['version'] = app_version()
        except Exception:
            pass
        with open(self.plan['out'], 'w', encoding='utf-8') as f:
            json.dump(result, f, indent=2)
        self.w.close()
        QApplication.instance().quit()


def start_if_asked(window, argv) -> None:
    """Start the scripted check if the app was started with --freeze-check."""
    if '--freeze-check' not in argv:
        return
    i = argv.index('--freeze-check')
    with open(argv[i + 1], encoding='utf-8') as f:
        plan = json.load(f)
    check = FreezeCheck(window, plan)
    window._freeze_check = check     # kept alive with the window
    check.start()
