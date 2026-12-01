"""Hostile page vs the cache-replay seal (app/cache_replay.py).

  venv/bin/python scripts/replay_seal_check.py

Serves a page that tries every way out it can (preconnect, DNS prefetch,
prefetch, CSS import, image, iframe, fetch, WebSocket, beacon, link ping,
WebRTC STUN, top-level navigation), all aimed at canary listeners on
127.0.0.1:8799 (TCP and UDP). A positive control first proves the canary
records a connection. Pass: no canary hits after the control. Also prints the
page's clock (must be the cache time) and the replay log. 2026-12-01: pass.
Not a pytest test: the seal's Chromium flags must be set before the
QApplication, which a shared test process cannot guarantee.
"""
import os, sys, socket, threading, time, json, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path[:0] = [ROOT, ROOT + "/app"]
HITS = []
def tcp(port):
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port)); s.listen(50)
    while True:
        c, a = s.accept(); data = c.recv(200); HITS.append(("tcp", port, data[:80])); c.close()
def udp(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", port))
    while True:
        d, a = s.recvfrom(500); HITS.append(("udp", port, d[:20]))
def main():
    for port in (8799,):
        try: threading.Thread(target=tcp, args=(port,), daemon=True).start()
        except Exception as e: print("tcp", port, e)
    threading.Thread(target=udp, args=(8799,), daemon=True).start()
    time.sleep(0.3)
    # positive control: the canary does record a connection
    c = socket.create_connection(("127.0.0.1", 8799)); c.sendall(b"CONTROL"); c.close(); time.sleep(0.3)
    print("control hits:", list(HITS)); HITS.clear()
    import replay_store, cache_replay
    C = "127.0.0.1:8799"
    page = f"""<!doctype html><html><head><title>t</title>
<link rel="preconnect" href="http://{C}/"><link rel="dns-prefetch" href="//canary-gt.invalid">
<link rel="prefetch" href="http://{C}/prefetch"><style>@import url(http://{C}/import.css);</style></head>
<body><h1 id=h>hostile</h1><img src="http://{C}/img.png"><iframe src="http://{C}/frame"></iframe>
<a href="http://{C}/ping-target" ping="http://{C}/ping" id=a>x</a>
<script>
document.getElementById('h').textContent = 'clock ' + new Date().toISOString() + ' rtc=' + (typeof RTCPeerConnection);
fetch('http://{C}/fetch').catch(()=>{{}});
try {{ new WebSocket('ws://{C}/ws'); }} catch(e) {{}}
try {{ navigator.sendBeacon('http://{C}/beacon', 'x'); }} catch(e) {{}}
try {{ const pc = new (window.RTCPeerConnection || window.webkitRTCPeerConnection)({{iceServers:[{{urls:'stun:{C}'}}]}});
       pc.createDataChannel('x'); pc.createOffer().then(o=>pc.setLocalDescription(o)); }} catch(e) {{}}
new Image().src = 'https://{C}/img2';
document.getElementById('a').click();
setTimeout(()=>{{ location.href = 'http://{C}/navigate'; }}, 1500);
</script></body></html>""".encode()
    tmp = tempfile.mkdtemp()
    idx = replay_store.write(tmp, [{"url": "https://hostile.test/page.html", "body": page, "type": "text/html",
                                    "site": "hostile.test", "time": 1705019864.0}], "seal test")
    cache_replay.prepare_web_engine()
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QTimer
    app = QApplication([])
    dlg = cache_replay.open_replay(None, idx, "https://hostile.test/page.html", 1705019864.0, on_screen=False)
    title = []
    def check():
        dlg._replay_view.page().runJavaScript("document.body ? document.body.innerText.slice(0,120) : ''", 1, lambda t: title.append(t))
    QTimer.singleShot(5000, check)
    QTimer.singleShot(6500, dlg.close)
    QTimer.singleShot(7500, app.quit)
    app.exec()
    print("canary hits:", HITS)
    print("page text:", title)
    for r in dlg._replay_log: print("  log:", r)
    print("flags:", os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"))
    print("PASS" if not HITS and title and title[0].startswith("clock 2024-01-12T00:37:44") else "FAIL")
if __name__ == "__main__": main()
