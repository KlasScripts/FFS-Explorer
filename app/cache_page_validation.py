"""Validate cached page reconstructions on Qt's GUI thread."""
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtWebEngineCore import (
    QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor,
)
from PySide6.QtWebEngineWidgets import QWebEngineView

import cache_replay
import replay_store


# Isolated-world probe. Use layout and decoded media rather than the response
# size or a minimum character count. Ambiguous painted surfaces are retained.
_PROBE = """
(() => {
    const body = document.body;
    if (!body) return 'uncertain';
    function visible(element) {
        if (!element.checkVisibility({opacityProperty: true, visibilityProperty: true,
                                      contentVisibilityAuto: true})) return false;
        return element.getClientRects().length > 0;
    }
    const sized = rects => Array.from(rects).some(r => r.width > 0 && r.height > 0);
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    for (let text; (text = walker.nextNode());) {
        let el = text.parentElement;
        if (!text.data.trim() || el.closest('script,style,template')) continue;
        while (el && getComputedStyle(el).display === 'contents') el = el.parentElement;
        if (!el || !visible(el)) continue;
        const range = document.createRange();
        range.selectNodeContents(text);
        if (sized(range.getClientRects())) return 'content';
    }
    for (const image of document.images) {
        if (image.complete && image.naturalWidth && visible(image) &&
            sized(image.getClientRects())) return 'content';
    }
    for (const el of [body, ...body.querySelectorAll('*')]) {
        if (!visible(el) || !sized(el.getClientRects())) continue;
        if (el.matches('canvas,iframe,object,embed,video,audio,svg,input,select,textarea') ||
            getComputedStyle(el).backgroundImage !== 'none' ||
            ['::before', '::after'].some(p => !['none', 'normal', '""'].includes(
                getComputedStyle(el, p).content))) return 'uncertain';
    }
    return 'blank';
})()
"""

PREVIEW = 'Preview'
REPLAY = 'Offline replay'
BLANK = 'Blank in both modes'
UNVERIFIED = 'Could not rule out content'


def apply_page_validation(rows, results):
    if len(results) != len(rows):
        results = [UNVERIFIED] * len(rows)
    return ([dict(row, preview_validation=status) for row, status in zip(rows, results)
             if status != BLANK], results.count(UNVERIFIED))


class _PreviewRequests(QWebEngineUrlRequestInterceptor):
    def __init__(self, expected, parent):
        super().__init__(parent)
        self._expected = expected

    def interceptRequest(self, info):
        url = info.requestUrl()
        if url != self._expected and url.scheme() not in ('data', 'blob', 'about'):
            info.block(True)


# Pages checked at once. One at a time, 340 pages of the iOS 16.5 CTF23 image
# took 13 minutes on Windows (6.6 on a Mac), 72% of it blank pages waiting
# out replay's 2.5 s (2026-12-15). Each page keeps its own view, and each
# lane its own preview profile: the preview profile's request filter lets
# through only the one page it is checking.
# One lane per physical core, 4 to 16 (2026-12-19, 10-core Mac): the verdicts
# of all 340 CTF23 Safari pages and 141 Android Chrome pages were identical
# at 4 and 16 lanes (94 s -> 29 s, 62 s -> 18 s); at 24, two pages went from
# blank to unverified: an overloaded machine draws late, and a late page
# could be judged blank and left out, so more lanes than tested are not used.
def _lanes() -> int:
    try:
        from worker_counts import physical_cores
        cores = physical_cores()
    except Exception:
        cores = 4
    return max(4, min(16, cores))


LANES = _lanes()
REPLAY_WAIT_MS = 2500     # how long a replayed page's scripts get to draw
REPLAY_STEP_MS = 500      # how often replay looks in that time


def replay_verdict(looks):
    """Blank only if every look was blank; otherwise the first other answer
    ('uncertain', or None when the probe could not run), so the page is kept."""
    return next((look for look in looks if look != 'blank'), 'blank')


class CachePageValidation(QObject):
    """Check the rows, LANES at a time, and return their results in input
    order. progress(done, total) after each row."""

    finished = Signal(list)
    progress = Signal(int, int)

    def __init__(self, rows, fields, parent=None, lanes: int = LANES):
        super().__init__(parent)
        self._rows = rows
        self._results = [None] * len(rows)
        self._next = 0
        self._done = 0
        stores = {}
        self._lanes = [_PageCheck(self, fields, stores) for _ in range(max(1, min(lanes, len(rows))))]

    def start(self):
        if not self._rows:
            self.finished.emit([])
            return
        for lane in self._lanes:
            self._feed(lane)

    def _feed(self, lane):
        if self._next < len(self._rows):
            i = self._next
            self._next += 1
            lane.check(i, self._rows[i])

    def _lane_done(self, lane, index, result):
        self._results[index] = result
        self._done += 1
        self.progress.emit(self._done, len(self._rows))
        if self._done == len(self._rows):
            self.finished.emit(self._results)
        else:
            self._feed(lane)


class _PageCheck(QObject):
    """One lane: checks one row at a time, preview first, then replay."""

    def __init__(self, owner, fields, stores):
        super().__init__(owner)
        self._owner = owner
        self._fields = fields
        self._stores = stores
        self._view = None
        self._dialog = None
        self._generation = 0
        self._profile = QWebEngineProfile(self)
        self._requests = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._receive('unavailable'))

    def check(self, index, row):
        self._index = index
        self._row = row
        self._preview = 'unavailable'
        self._replay = False
        self._open()

    def _open(self):
        self._generation += 1
        try:
            if not cache_replay._prepared:
                raise RuntimeError('Offline web engine setup unavailable')
            if self._replay:
                index = self._row.get(self._fields['index'])
                url = self._row.get(self._fields['url'])
                if index not in self._stores:
                    self._stores[index] = replay_store.Store(index)
                store = self._stores[index]
                info = store.info(url)
                # Replay selects one body per URL. A different or ambiguous
                # capture cannot validate this row as blank.
                if not info or info.get('copies', 1) != 1:
                    raise ValueError('Replay body unavailable or ambiguous')
                self._dialog = cache_replay.open_replay(
                    None, index, url, self._row.get(self._fields['time']),
                    on_screen=False, store=store, quiet=True)
                self._view = self._dialog._replay_view
                self._expected = QUrl(cache_replay.to_scheme(url))
            else:
                path = Path(self._row['reconstructed_mhtml_path'])
                if not path.is_file():
                    raise FileNotFoundError(path)
                self._expected = QUrl.fromLocalFile(str(path.resolve()))
                requests = _PreviewRequests(self._expected, self._profile)
                self._profile.setUrlRequestInterceptor(requests)
                if self._requests is not None:
                    self._requests.deleteLater()
                self._requests = requests
                self._view = QWebEngineView()
                self._view.setPage(QWebEnginePage(self._profile, self._view))
                self._view.resize(1000, 700)
                settings = self._view.settings()
                for attr in ('JavascriptEnabled', 'PluginsEnabled',
                             'LocalContentCanAccessRemoteUrls', 'LocalContentCanAccessFileUrls',
                             'DnsPrefetchEnabled'):
                    settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, attr), False)
            self._view.loadStarted.connect(self._load_started)
            self._view.loadFinished.connect(self._loaded)
            self._timer.start(7000)
            if not self._replay:
                self._view.setUrl(self._expected)
        except Exception:
            self._receive('unavailable')

    def _load_started(self):
        self._generation += 1

    def _loaded(self, ok):
        if not ok:
            self._receive('unavailable')
            return
        generation = self._generation
        # Give scripts time to update the DOM after the load event. Replay
        # looks every REPLAY_STEP_MS up to REPLAY_WAIT_MS: content seen at any
        # look keeps the page at once; it is blank only if every look was.
        # One look at 2.5 s dropped a page that drew late when other pages
        # were checked beside it (LANES).
        self._looks = []
        QTimer.singleShot(REPLAY_STEP_MS if self._replay else 100,
                          self, lambda: self._inspect(generation))

    def _inspect(self, generation):
        if self._view is None or generation != self._generation:
            return
        if self._view.url() != self._expected:
            self._receive('unavailable')
            return
        self._view.page().runJavaScript(_PROBE, 1, lambda value: self._sample(generation, value))

    def _sample(self, generation, value):
        if generation != self._generation:
            return
        if not self._replay or value == 'content':
            self._receive(value)
            return
        self._looks.append(value)
        if len(self._looks) * REPLAY_STEP_MS < REPLAY_WAIT_MS:
            QTimer.singleShot(REPLAY_STEP_MS, self, lambda: self._inspect(generation))
            return
        self._receive(replay_verdict(self._looks))

    def _receive(self, value):
        self._generation += 1
        self._timer.stop()
        view, dialog = self._view, self._dialog
        self._view = self._dialog = None
        if view is not None:
            view.loadStarted.disconnect(self._load_started)
            view.loadFinished.disconnect(self._loaded)
            if dialog is None:
                view.deleteLater()
            else:
                dialog.close()
        if self._replay and value == 'blank':
            # The existing replay logs its replies. An empty fallback for
            # the main document is a failed check.
            url = self._row[self._fields['url']]
            if dialog is None or not any(result == 'served from cache' and address == url
                       for _, result, address, _ in dialog._replay_log):
                value = 'unavailable'
        if value == 'content':
            result = REPLAY if self._replay else PREVIEW
        elif not self._replay:
            self._preview = value
            self._replay = True
            QTimer.singleShot(0, self, self._open)
            return
        else:
            result = BLANK if self._preview == value == 'blank' else UNVERIFIED
        QTimer.singleShot(0, self, lambda: self._owner._lane_done(self, self._index, result))
