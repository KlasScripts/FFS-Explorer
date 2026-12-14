"""safari_cache.py — one pass over Safari's WebKit cache for the
"Safari Cache - Media" and "Safari Cache - Pages" reports. Qt-free.

Reads the record files straight from the archive (the reserved
`_zip_names` / `_read_zip_bytes` keys a container report gets), in either
location:
  Library/Caches/WebKit/NetworkCache/Version 16/                (iOS 17)
  Library/Caches/com.apple.mobilesafari/WebKit/NetworkCache/Version 17/  (iOS 27.2)
Decoding is app/webkit_cache.py. Each media body is written to the report's
files folder (a JPEG 2000 body also gets a PNG copy for display, the
original kept beside it); each HTML page becomes a plain .mhtml (no
scripts) of the page plus the cached files it names by exact URL
(chrome_cache.build_synthetic_mhtml). Pages and media are cross-referenced
by exact URL only: a cached image whose page lists a different size of it
is not linked.

What it rests on (tests/test_webkit_cache.py, gtlab run safari-cache-gt-1201):
the record's site is the top-level site of the page the user was on (a
cross-site image was stored under the page's site); the store time matched
the test server's log within 2 ms; never-fetched files were absent.
"""

from __future__ import annotations

import os
import re

import webkit_cache as wk

_ROOT_RE = re.compile(r'/Library/Caches/(?:com\.apple\.mobilesafari/)?WebKit/NetworkCache/Version \d+/Records/')
_EXT = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif', 'image/webp': '.webp',
        'image/jp2': '.jp2', 'image/avif': '.avif', 'image/heic': '.heic', 'video/mp4': '.mp4',
        'image/svg+xml': '.svg'}
_CACHE: dict = {}


def _is_media(kind: str) -> bool:
    return kind.startswith(('image/', 'video/', 'audio/'))


def _safe(url: str) -> str:
    return re.sub(r'[^A-Za-z0-9._-]+', '_', url.split('://', 1)[-1])[:80]


def _title(html: bytes) -> str:
    m = re.search(rb'<title[^>]*>(.*?)</title>', html, re.I | re.S)
    if not m:
        return ''
    import html as _html
    return _html.unescape(m.group(1).decode('utf-8', 'replace')).strip()


def _urls_in_html(html: bytes, base: str) -> set[str]:
    """Every absolute URL the page names: markup references (chrome_cache's
    find_referenced_urls) plus srcset entries and quoted absolute URLs
    anywhere in the HTML (scripts, JSON), HTML entities undone."""
    import html as _html
    import chrome_cache
    found = set(chrome_cache.find_referenced_urls(html, base))
    text = _html.unescape(html.decode('utf-8', 'replace'))
    for m in re.finditer(r'srcset="([^"]+)"', text):
        for part in m.group(1).split(','):
            ref = part.strip().split(' ')[0]
            if ref and not ref.startswith('data:'):
                joined = chrome_cache._join(base, ref)
                if joined is not None:
                    found.add(joined)
    for m in re.finditer(r'https?://[^\s"\'<>\\)]+', text):
        found.add(m.group(0))
    return found


def _urls_in_text(body: bytes, base: str) -> set[str]:
    """URLs in a script or JSON file: absolute ones, and quoted paths
    starting with '/' (resolved against the file's own URL)."""
    text = body.decode('utf-8', 'replace').replace('\\/', '/')
    found = set(re.findall(r'https?://[^\s"\'<>\\)]+', text))
    import chrome_cache
    for m in re.finditer(r'["\'](/[^"\'\s<>]{1,300})["\']', text):
        joined = chrome_cache._join(base, m.group(1))
        if joined is not None:
            found.add(joined)
    return found


def _parse(paths: dict, names, read, container: str, base: str):
    """Every cache record read and decoded, media linked to the pages that
    name them (directly, or through the page's own scripts and data files):
    (rows, by_url, page_found) where page_found[i] lists the (url, record)
    parts page i's rebuilt copy would hold. Shared by Safari Cache - Media
    and - Pages in one run through paths['_run_shared'] (2026-12-13, speed
    only); nothing is written here."""
    under = [n for n in names if n.startswith(container)]
    records = [n for n in under if _ROOT_RE.search(n)
               and '/Resource/' in n and not n.endswith('-blob') and not n.endswith('/')]
    # a set: "in names" on the archive's whole name list took 15 s for the
    # iOS 16.5 image's 7,470 records (2026-12-13)
    blobs = {n for n in under if n.endswith('-blob')}
    rows = []
    for physical in records:
        data = read(physical)
        if data is None:
            continue
        blob = read(physical + '-blob') if (physical + '-blob') in blobs else None
        try:
            rec = wk.parse_record(data, blob)
        except (wk.RecordError, ValueError):
            rows.append({'url': None, 'error': 'not decodable', 'raw_ui_path': base + '/' + physical[len(container):]})
            continue
        body = rec['body'] or b''
        kind = wk.sniff_type(body, rec['mime']) if body else (rec['mime'] or '')
        rows.append({
            'url': rec['url'], 'site': rec['partition'], 'cached': rec['time'].timestamp() if rec['time'] else None,
            'stated_type': rec['mime'], 'content_type': kind, 'body_size': rec['body_size'],
            'body_stored': 'in the record' if rec['body_inline'] else 'separate blob file',
            'consistent': rec['consistent'], 'version': rec['version'], 'body': body,
            'raw_ui_path': base + '/' + physical[len(container):],
        })

    by_url: dict[str, dict] = {}
    for r in rows:
        if r.get('url') and r.get('body') and (r['url'] not in by_url or len(r['body']) > len(by_url[r['url']]['body'])):
            by_url[r['url']] = r

    for r in rows:
        r.update({'decoded_media_path': None, 'original_media_path': None, 'display_note': None,
                  'referenced_by_pages': [], 'referenced_via_page_data': [], 'title': None, 'reconstructed_mhtml_path': None,
                  'assets_named': None, 'assets_in_cache': None, 'static_text_chars': None})

    import chrome_cache
    page_found: dict[int, list] = {}
    for i, r in enumerate(rows):
        if not r.get('body') or r['content_type'] not in ('text/html', 'application/xhtml+xml'):
            continue
        html = r['body']
        named = _urls_in_html(html, r['url'])
        found = []
        for u in named:
            a = by_url.get(u)
            if a is None or a is r:
                continue
            found.append((u, a))
            if _is_media(a['content_type']):
                a['referenced_by_pages'].append(r['url'])
        # The page's own cached scripts and data files (JSON) can name media
        # the HTML does not (script-built pages): linked, but kept apart.
        # Two steps at most: page -> script -> data file (app.js fetching
        # /api/items.json in the gtlab test site).
        scripted = ('application/json', 'text/javascript', 'application/javascript', 'application/x-javascript')
        frontier, seen = [u for u, _a in found], {u for u, _a in found}
        for _depth in range(2):
            next_frontier = []
            for u in frontier:
                a = by_url.get(u)
                if a is None or not (a['content_type'] or '').startswith(scripted):
                    continue
                for ref in _urls_in_text(a['body'], r['url']):
                    m = by_url.get(ref)
                    if m is None:
                        continue
                    if _is_media(m['content_type']):
                        if r['url'] not in m['referenced_by_pages'] and r['url'] not in m['referenced_via_page_data']:
                            m['referenced_via_page_data'].append(r['url'])
                    elif ref not in seen:
                        seen.add(ref)
                        next_frontier.append(ref)
            frontier = next_frontier
        r['title'] = _title(html)
        r['assets_named'] = len(named)
        r['assets_in_cache'] = len({u for u, _a in found})
        r['static_text_chars'] = chrome_cache._visible_static_text_length(html)
        page_found[i] = found
    return rows, by_url, page_found


def collect(paths: dict, keep: str | None = None) -> list[dict]:
    """One row per cache record (media and pages alike); [] when the
    archive has no WebKit cache in this container.

    *keep* ("media" / "pages" / None for both): which report is asking, so
    only that report's files are written into its folder -- the decoded
    media, or the rebuilt pages and the replay store. Each report's rows
    only use its own (2026-12-13: writing both was a second copy). The
    reading and decoding are shared by the run's two reports (_parse)."""
    names = paths.get('_zip_names') or []
    read = paths.get('_read_zip_bytes')
    adapter = paths.get('_adapter')
    base = paths.get('_app_base_ui_path', '')
    out_dir = paths.get('_parser_files_dir')
    if not names or read is None or adapter is None or not base:
        return []
    key = (id(names), base, out_dir, keep)
    if key in _CACHE:
        return _CACHE[key]
    container = adapter.resolve(base) + '/'
    shared = paths.get('_run_shared')
    skey = ('safari_cache_parsed', container)
    if shared is not None and skey in shared:
        parsed = shared.pop(skey)            # the second report: let the bodies go
    else:
        parsed = _parse(paths, names, read, container, base)
        if shared is not None:
            shared[skey] = parsed
    src, by_url, page_found = parsed
    write_media = keep in (None, 'media')
    write_pages = keep in (None, 'pages')
    # this report's own copies of the rows (the paths below are its own)
    rows = [dict(r) for r in src]

    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    for i, r in enumerate(rows):
        if not out_dir or not write_media or not r.get('body') or not _is_media(r['content_type']):
            continue
        ext = _EXT.get(r['content_type'], '.bin')
        path = os.path.join(out_dir, f'{i:05d}_{_safe(r["url"])}{ext}')
        if not os.path.exists(path):
            with open(path, 'wb') as f:
                f.write(r['body'])
        r['decoded_media_path'] = path
        if r['content_type'] == 'image/jp2':
            # shown as it is: the app decodes JPEG 2000 itself, in worker
            # processes (jp2_decode); no PNG copy is written (2026-12-02:
            # the Pillow conversion ran in the app's own process)
            r['original_media_path'] = path
            r['display_note'] = 'JPEG 2000: decoded by FFS Explorer, the cached file as it is'

    import chrome_cache
    if out_dir and write_pages:
        for i, r in enumerate(rows):
            if i not in page_found:
                continue
            path = os.path.join(out_dir, f'{i:05d}_{_safe(r["url"])}.mhtml')
            if not os.path.exists(path):
                found = {}
                for u, a in page_found[i]:
                    body, kind = a['body'], a['content_type']
                    if kind == 'image/jp2':
                        # a browser page cannot show JPEG 2000: a PNG of it, made in
                        # a worker process (jp2_decode), for the rebuilt page only
                        import jp2_decode
                        png = jp2_decode.to_png(body)
                        if png:
                            body, kind = png, 'image/png'
                    found[u] = (body, kind or 'application/octet-stream')
                mhtml = chrome_cache.build_synthetic_mhtml(r['url'], r['body'], found, title=r['title'])
                mhtml = mhtml.replace(b'NOT a real Chrome snapshot', b'NOT a real Safari page snapshot', 1)
                with open(path, 'wb') as f:
                    f.write(mhtml)
            r['reconstructed_mhtml_path'] = path

    replay_index = None
    if out_dir and write_pages:
        import replay_store
        replay_index = replay_store.write(out_dir, (
            {'url': r['url'], 'body': r.get('body'), 'type': r['content_type'], 'site': r['site'],
             'time': r['cached']} for r in rows if r.get('url') and r.get('body')), 'Safari WebKit cache')
    for r in rows:
        r.pop('body', None)
        r['replay_index'] = replay_index if r.get('reconstructed_mhtml_path') else None
    _CACHE.clear()
    _CACHE[key] = rows
    return rows
