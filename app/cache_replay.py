"""cache_replay.py — replay a cached web page with its scripts on, answering
every request from the phone's own cache and nothing from the network.

Opened from a cache report row (report declaration `replay_fields`, right-click
"Open replay (scripts on)"). The plain cached page (scripts off, the report's
Attachment) stays the evidence; this window is an aid to see what the page
looked like, and says so in a banner. Tested 2026-11-30/12-01: Google results
and an NHL article (Josh Hickman iOS 17 Safari cache), the gtlab test site
(iOS 27.2 Simulator), Google results pages from the Android Josh Chrome cache.

How the network is kept out (prepare_web_engine() at start-up, before the
QApplication; the window's own settings):
  - every http(s) request is redirected to the private scheme ffscache:// and
    answered from the report's replay store (app/replay_store.py); a URL not
    in the store gets an empty answer (a hard failure stalled whole pages);
    any other scheme (ws, wss, ftp, ...) is blocked; each is logged;
  - the whole app's web engine is pointed at a dead proxy (127.0.0.1:9, no
    loopback bypass), so a connection Chromium opens outside the request
    path (preconnect) has nowhere to go; DNS prefetch and background
    networking are off; WebRTC may use proxied connections only and
    RTCPeerConnection is removed from the page;
  - an off-the-record profile: nothing is written to disk.
The page's clock (JavaScript Date) is fixed at the cache time; its time zone
is this computer's, named in the banner.
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import os
import re
import time

SCHEME = b'ffscache'
_FLAGS = ('--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=<-loopback>',
          '--dns-prefetch-disable', '--disable-background-networking',
          '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
          '--webrtc-ip-handling-policy=disable_non_proxied_udp', '--no-pings')
_prepared = False


def prepare_web_engine() -> None:
    """Before the QApplication: seal the app's web engine off from the network
    and register the replay scheme. Every other web view in the app loads
    local files only, so the dead proxy changes nothing for them."""
    global _prepared
    if _prepared:
        return
    flags = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '')
    add = [f for f in _FLAGS if f.split('=')[0] not in flags]
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = ' '.join([flags] + add).strip()
    from PySide6.QtWebEngineCore import QWebEngineUrlScheme
    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.HostAndPort)
    scheme.setDefaultPort(80)
    scheme.setFlags(QWebEngineUrlScheme.Flag.SecureScheme | QWebEngineUrlScheme.Flag.CorsEnabled
                    | QWebEngineUrlScheme.Flag.FetchApiAllowed
                    | QWebEngineUrlScheme.Flag.ContentSecurityPolicyIgnored)
    QWebEngineUrlScheme.registerScheme(scheme)
    _prepared = True


def to_scheme(url: str) -> str:
    return 'ffscache:' + url.split(':', 1)[1]


def candidates(url: str) -> list[str]:
    """ffscache://host/path -> the cached https:// then http:// address."""
    if not url.startswith('ffscache:'):
        return [url]
    rest = url[len('ffscache:'):].split('#')[0]
    return ['https:' + rest, 'http:' + rest]


_JP2 = bytes.fromhex('0000000c6a5020200d0a870a')


def display_body(body: bytes, kind: str) -> tuple[bytes, str, str]:
    """(bytes, type, note). JPEG 2000 converted to PNG: Chromium cannot draw it."""
    if body[:12] == _JP2:
        try:
            from PIL import Image
            buf = io.BytesIO()
            Image.open(io.BytesIO(body)).save(buf, 'PNG')
            return buf.getvalue(), 'image/png', 'JPEG 2000 shown as PNG'
        except Exception:
            return body, kind, 'JPEG 2000 (not convertible)'
    return body, kind, ''


def _clock_script(ms: int) -> str:
    return ("(()=>{const T=%d,s=performance.now(),D=Date;"
            "function F(...a){if(!(this instanceof F))return new D(T+performance.now()-s).toString();"
            "return a.length?new D(...a):new D(T+performance.now()-s);}"
            "F.prototype=D.prototype;F.now=()=>T+performance.now()-s;F.parse=D.parse;F.UTC=D.UTC;Date=F;"
            "try{delete window.RTCPeerConnection;delete window.webkitRTCPeerConnection;"
            "window.RTCPeerConnection=undefined;window.webkitRTCPeerConnection=undefined;}catch(e){}"
            "try{navigator.sendBeacon=()=>false;}catch(e){}})();" % ms)


def open_replay(parent, index_path: str, url: str, cached_time, *, on_screen: bool = True,
                store=None, quiet: bool = False):
    """Show the replay window for *url* from the store at *index_path*."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QUrl
    from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton,
                                   QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout)
    from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile, QWebEngineScript,
                                         QWebEngineSettings, QWebEngineUrlRequestInterceptor,
                                         QWebEngineUrlRequestJob, QWebEngineUrlSchemeHandler)
    from PySide6.QtWebEngineWidgets import QWebEngineView
    import replay_store

    if store is None:
        store = replay_store.Store(index_path)
    log: list[tuple[str, str, str, str]] = []      # (utc, result, url, note)

    def note(result, u, extra=''):
        log.append((_dt.datetime.now(_dt.timezone.utc).strftime('%H:%M:%S.%f')[:-3], result, u, extra))
        if not quiet:
            refresh_log()

    class Handler(QWebEngineUrlSchemeHandler):
        def requestStarted(self, job):
            asked = job.requestUrl().toString()
            got, served_url = None, None
            for u in candidates(asked):
                got = store.get(u)
                if got is not None:
                    served_url = u
                    break
            buf = QBuffer(job)
            if got is None:
                kind = b'text/css' if '.css' in asked else b'application/javascript' if '.js' in asked \
                    else b'application/octet-stream'
                buf.setData(QByteArray(b''))
                buf.open(QIODevice.OpenModeFlag.ReadOnly)
                job.reply(kind, buf)
                note('not in cache (empty answer)', candidates(asked)[0])
                return
            body, kind, extra = display_body(got[0], got[1])
            buf.setData(QByteArray(body))
            buf.open(QIODevice.OpenModeFlag.ReadOnly)
            job.reply((kind or 'application/octet-stream').encode('ascii', 'replace'), buf)
            note('served from cache', served_url, extra)

    class Redirect(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            u = info.requestUrl()
            scheme = u.scheme()
            if scheme in ('http', 'https'):
                info.redirect(QUrl(to_scheme(u.toString())))
            elif scheme not in ('ffscache', 'data', 'blob', 'about'):
                info.block(True)
                note(f'blocked ({scheme})', u.toString())

    class ValidationPage(QWebEnginePage):
        def javaScriptAlert(self, _origin, _message):
            pass

        def javaScriptConfirm(self, _origin, _message):
            return False

        def javaScriptPrompt(self, _origin, _message, _default):
            return (False, '')

        def chooseFiles(self, _mode, _old_files, _accepted_types):
            return []

    dlg = QDialog(parent)
    dlg.setWindowTitle('Replay (scripts on) - not the evidence')
    dlg.resize(1200, 900)
    lay = QVBoxLayout(dlg)
    when = (_dt.datetime.fromtimestamp(cached_time, _dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
            if isinstance(cached_time, (int, float)) else 'unknown')
    zone = time.strftime('%Z (UTC%z)')
    banner = QLabel(
        f"<b>Replay, not the evidence.</b> The page's own scripts ran inside FFS Explorer "
        f"against the phone's cached files only ({store.source}); nothing was fetched from the "
        f"internet. Files not in the cache got an empty answer (see the log). Script clock fixed "
        f"at the cache time {when}; time zone is this computer's: {zone}. Script-drawn text "
        f"(e.g. relative dates) depends on both. The plain cached page in the report is the "
        f"evidence.")
    banner.setWordWrap(True)
    banner.setStyleSheet('background:#fff4ce;color:#3d3000;padding:6px;border:1px solid #e0c060;')
    lay.addWidget(banner)

    split = QSplitter(Qt.Orientation.Vertical)
    profile = QWebEngineProfile()                  # no storage name: off the record
    handler, redirect = Handler(dlg), Redirect(dlg)
    profile.installUrlSchemeHandler(SCHEME, handler)
    profile.setUrlRequestInterceptor(redirect)
    ms = int((cached_time if isinstance(cached_time, (int, float)) else time.time()) * 1000)
    script = QWebEngineScript()
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(True)
    script.setSourceCode(_clock_script(ms))
    profile.scripts().insert(script)
    view = QWebEngineView()
    page = (ValidationPage if quiet else QWebEnginePage)(profile, view)
    view.setPage(page)
    if quiet:
        page.setAudioMuted(True)
    st = page.settings()
    st.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
    st.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
    st.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
    st.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
    st.setAttribute(QWebEngineSettings.WebAttribute.DnsPrefetchEnabled, False)
    st.setAttribute(QWebEngineSettings.WebAttribute.WebRTCPublicInterfacesOnly, True)
    split.addWidget(view)

    table = QTableWidget(0, 4)
    table.setHorizontalHeaderLabels(['Time (UTC)', 'Result', 'Address', 'Note'])
    table.horizontalHeader().setStretchLastSection(True)
    split.addWidget(table)
    split.setSizes([700, 200])
    lay.addWidget(split, 1)

    def refresh_log():
        table.setRowCount(len(log))
        for i, row in enumerate(log):
            for j, v in enumerate(row):
                table.setItem(i, j, QTableWidgetItem(v))

    buttons = QHBoxLayout()
    summary = QLabel('')
    buttons.addWidget(summary, 1)

    def export():
        path, _ = QFileDialog.getSaveFileName(dlg, 'Export replay log', 'replay_log.csv', 'CSV (*.csv)')
        if not path:
            return
        with open(path, 'w', newline='', encoding='utf-8') as f:
            w = csv.writer(f)
            w.writerow(['page', url])
            w.writerow(['store', index_path])
            w.writerow(['clock', when])
            w.writerow(['time zone', zone])
            w.writerow([])
            w.writerow(['time_utc', 'result', 'address', 'note'])
            w.writerows(log)

    exp = QPushButton('Export log…')
    exp.clicked.connect(export)
    buttons.addWidget(exp)
    close = QPushButton('Close')
    close.clicked.connect(dlg.close)
    buttons.addWidget(close)
    lay.addLayout(buttons)

    def on_loaded(_ok):
        served = sum(1 for r in log if r[1] == 'served from cache')
        missing = sum(1 for r in log if r[1].startswith('not in cache'))
        blocked = sum(1 for r in log if r[1].startswith('blocked'))
        summary.setText(f'{served} served from the cache, {missing} not in the cache, {blocked} blocked')

    view.loadFinished.connect(on_loaded)

    def release(_=0):
        # The page must go before its profile (Qt warns otherwise).
        page.deleteLater()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, profile.deleteLater)
    dlg.finished.connect(release)
    dlg._replay_keep = (profile, handler, redirect, page, view)   # keep alive with the dialog
    view.setUrl(QUrl(to_scheme(url)))
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    if not on_screen:                               # tests, page validation
        dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        # never keeps the app running after the main window closes
        dlg.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
    dlg._replay_log, dlg._replay_view = log, view
    dlg.show()
    return dlg
