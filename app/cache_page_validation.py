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


class CachePageValidation(QObject):
    """Check one row at a time and return its results in input order."""

    finished = Signal(list)

    def __init__(self, rows, fields, parent=None):
        super().__init__(parent)
        self._rows = rows
        self._fields = fields
        self._results = []
        self._stores = {}
        self._view = None
        self._dialog = None
        self._generation = 0
        self._profile = QWebEngineProfile(self)
        self._requests = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self._receive('unavailable'))

    def start(self):
        self._advance()

    def _advance(self):
        if len(self._results) == len(self._rows):
            self.finished.emit(self._results)
            return
        self._row = self._rows[len(self._results)]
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
        # Give scripts time to update the DOM after the load event.
        QTimer.singleShot(2500 if self._replay else 100,
                          self, lambda: self._inspect(generation))

    def _inspect(self, generation):
        if self._view is None or generation != self._generation:
            return
        if self._view.url() != self._expected:
            self._receive('unavailable')
            return
        self._view.page().runJavaScript(_PROBE, 1, lambda value: self._sample(generation, value))

    def _sample(self, generation, value):
        if generation == self._generation:
            self._receive(value)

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
        self._results.append(result)
        QTimer.singleShot(0, self, self._advance)
