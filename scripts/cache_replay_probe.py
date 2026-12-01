"""cache_replay_probe.py — developer probe, not part of the app.

Replays one cached Safari page in the app's own QtWebEngine with JavaScript
ON, answering every request from the phone's WebKit cache and nothing from the
network. Written 2026-11-30 to test whether cached pages can be shown well
enough to place a cached image on the page it came from (Josh Hickman iOS 17:
the Google results page and an NHL article both replayed fully).

  venv/bin/python scripts/cache_replay_probe.py "<extracted .../NetworkCache/Version 16>" <url prefix> <out.png>

The folder must be extracted from the archive first (copies, never the
original). Prints what was served, substituted and refused.

NOT a finished network seal: requests are redirected to a private scheme and
answered from the cache, but DNS prefetch, WebRTC and other Chromium paths are
not yet blocked or measured. Use only on a machine where that is acceptable.
Known artefacts: scripts see the clock fixed at the cache time and the Mac's
time zone; the page's address is ffscache:// not https://.
"""
import sys, os, re, io, json
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path[:0]=[ROOT, os.path.join(ROOT, 'app')]
from app.webkit_cache import iter_records, sniff_type
from PySide6.QtCore import QUrl, QTimer, Qt, QBuffer, QByteArray, QIODevice
from PySide6.QtWebEngineCore import (QWebEngineUrlScheme, QWebEngineUrlSchemeHandler, QWebEngineUrlRequestInterceptor,
    QWebEngineProfile, QWebEnginePage, QWebEngineSettings, QWebEngineUrlRequestJob, QWebEngineScript)
SCHEME=b'ffscache'
sch=QWebEngineUrlScheme(SCHEME); sch.setSyntax(QWebEngineUrlScheme.Syntax.HostAndPort)
sch.setDefaultPort(80)
sch.setFlags(QWebEngineUrlScheme.Flag.SecureScheme | QWebEngineUrlScheme.Flag.CorsEnabled |
             QWebEngineUrlScheme.Flag.FetchApiAllowed | QWebEngineUrlScheme.Flag.ContentSecurityPolicyIgnored)
QWebEngineUrlScheme.registerScheme(sch)
from PySide6.QtWidgets import QApplication
from PySide6.QtWebEngineWidgets import QWebEngineView
from PIL import Image
if __name__ != '__main__':
    raise SystemExit('run as a script')
ARGS=[a for a in sys.argv[1:] if not a.startswith('--')]
CHROME='--chrome' in sys.argv          # ARGS[0] is an extracted Chrome Cache_Data folder
NO_JS='--no-js' in sys.argv            # same render, scripts off (for comparison)
VERSION_DIR, PREFIX, OUT = ARGS[0], ARGS[1], ARGS[2]
def chrome_records(folder):
    from app.chrome_cache import parse_simple_cache_entry
    import datetime as _dt
    for name in sorted(os.listdir(folder)):
        if not name.endswith('_0'): continue
        e=parse_simple_cache_entry(open(os.path.join(folder,name),'rb').read())
        if not e or not e.get('body') or not e.get('url'): continue
        body=e['body']            # parse_simple_cache_entry has already undone Content-Encoding
        mtime=os.path.getmtime(os.path.join(folder,name))
        yield {'url':e['url'],'partition':e.get('top_level_site'),'mime':(e.get('content_type') or '').split(';')[0].strip() or None,
               'body':body,'body_size':len(body),'consistent':True,'time':_dt.datetime.fromtimestamp(mtime,_dt.timezone.utc)}
R=(list(chrome_records(VERSION_DIR)) if CHROME else
   [r for _, r, _ in iter_records(VERSION_DIR) if r and r['consistent'] and r['body_size']>0])
best={}
for r in R:
    if r['url'] not in best or r['body_size']>best[r['url']]['body_size']: best[r['url']]=r
def img_id(u):   # same image, other size: nhle.com's URL scheme only (probe)
    m=re.search(r'media\.d3\.nhle\.com/.*/([^/]+?)\.\w+$', u); return m.group(1) if m else None
by_id={}
for u,r in best.items():
    if img_id(u): by_id.setdefault(img_id(u), r)
LOG=[]
stats={'served':0,'refused':0,'substituted':0,'refused_hosts':{}}
def candidates(qurl):
    """ffscache://host/path -> the cached https:// or http:// address."""
    s=qurl.toString()
    if not s.startswith('ffscache:'): return [s]
    rest=s[len('ffscache:'):]
    return ['https:'+rest, 'http:'+rest]
def body_for(u):
    r=best.get(u)
    if r is None and img_id(u) in by_id: r=by_id[img_id(u)]; stats['substituted']+=1
    if r is None: return None
    b=r['body']; ct=sniff_type(b, r['mime'])
    if ct=='image/jp2':   # Chromium cannot draw JPEG 2000: converted copy, display only
        o=io.BytesIO(); Image.open(io.BytesIO(b)).save(o,'PNG'); b=o.getvalue(); ct='image/png'
    return b, ct
class Handler(QWebEngineUrlSchemeHandler):
    def requestStarted(self, job):
        cands=[c.split('#')[0] for c in candidates(job.requestUrl())]
        got=None
        for u in cands:
            got=body_for(u)
            if got is not None: break
        if got is None:
            LOG.append(('NO','',0,u[:110])); stats['refused']+=1; h=re.sub(r'^https?://([^/]+).*',r'\1',u)[:40]; stats['refused_hosts'][h]=stats['refused_hosts'].get(h,0)+1
            # Not in the cache: answer empty (never fetched). A hard failure stalled Qt's load.
            ct=b'text/css' if '.css' in u else b'application/javascript' if '.js' in u else b'application/octet-stream'
            buf=QBuffer(job); buf.setData(QByteArray(b'')); buf.open(QIODevice.OpenModeFlag.ReadOnly); job.reply(ct, buf); return
        stats['served']+=1; LOG.append(('OK',got[1],len(got[0]),u[:110]))
        buf=QBuffer(job); buf.setData(QByteArray(got[0])); buf.open(QIODevice.OpenModeFlag.ReadOnly)
        job.reply(got[1].encode(), buf)
class Redirect(QWebEngineUrlRequestInterceptor):
    def interceptRequest(self, info):
        u=info.requestUrl()
        if u.scheme() in ('https','http'):
            info.redirect(QUrl('ffscache:'+u.toString().split(':',1)[1]))
        elif u.scheme() not in ('ffscache','data','blob','about','qrc'):
            stats['refused']+=1; info.block(True)
app=QApplication([])
prof=QWebEngineProfile()          # off-the-record: nothing written to disk
h=Handler(); prof.installUrlSchemeHandler(SCHEME, h)
red=Redirect(); prof.setUrlRequestInterceptor(red)
prefix = PREFIX
main=max([r for r in R if r['url'].startswith(prefix) and (r['mime'] or '')=='text/html'], key=lambda r:r['body_size'])
# Fix the page's clock at the cache time (JS Date), so scripts don't see today.
ms=int(main['time'].timestamp()*1000)
js=QWebEngineScript(); js.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
js.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld); js.setRunsOnSubFrames(True)
js.setSourceCode("""(()=>{const T=%d, s=performance.now(), D=Date;
function F(...a){ if(!(this instanceof F)) return new D(T+performance.now()-s).toString(); return a.length?new D(...a):new D(T+performance.now()-s);}
F.prototype=D.prototype; F.now=()=>T+performance.now()-s; F.parse=D.parse; F.UTC=D.UTC; Date=F;})();""" % ms)
prof.scripts().insert(js)
class Page(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, msg, line, src):
        if len(MSGS)<15: MSGS.append(f'{level.name}: {msg[:160]} @ {src[-60:]}:{line}')
MSGS=[]
view=QWebEngineView(); page=Page(prof, view); view.setPage(page)
st=page.settings()
st.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, not NO_JS)
st.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
st.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
view.resize(1170,2000); view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True); view.show()
def done():
    if getattr(done,'ran',False): return
    done.ran=True
    view.grab().save(OUT)
    stats['visible_text_chars']=TEXT[0]
    stats['refused_hosts']=dict(sorted(stats['refused_hosts'].items(), key=lambda kv:-kv[1])[:6])
    print(json.dumps(stats)); print('\n'.join(MSGS)); print('\n'.join(map(str,LOG))); app.quit()
TEXT=[None]
def measure():
    page.runJavaScript("document.body ? document.body.innerText.trim().length : 0", 1, lambda n: TEXT.__setitem__(0, n))
view.loadFinished.connect(lambda ok: (QTimer.singleShot(4000, measure), QTimer.singleShot(5000, done)))
view.setUrl(QUrl('ffscache:'+main['url'].split(':',1)[1]))
QTimer.singleShot(60000, done); app.exec()
