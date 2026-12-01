"""replay_store.py — the cached files a page replay may serve. Qt-free.

A cache report (Safari Cache - Pages / Media, Chrome Cache - Pages) writes
every cached response body it decoded into `<report files>/replay/` with an
`index.json`:

  {"version": 1, "source": "...", "records": {url: {"file", "type", "site", "time"}}}

The replay window (app/cache_replay.py) answers a page's requests only from
this store. Bodies are copies of what the cache held after decoding
(Content-Encoding undone); nothing is added. One body per URL: when a URL is
cached more than once (Chrome keys a resource per top-level site) the
largest body is kept, and `copies` says how many there were.
"""

from __future__ import annotations

import json
import os

INDEX = 'index.json'
VERSION = 1


def write(folder: str, records, source: str) -> str | None:
    """records: iterable of dicts with url, body, type, site, time. Returns
    the index path, or None when nothing was written."""
    if not folder:
        return None
    store = os.path.join(folder, 'replay')
    os.makedirs(store, exist_ok=True)
    index_path = os.path.join(store, INDEX)
    best: dict[str, dict] = {}
    copies: dict[str, int] = {}
    for r in records:
        url, body = r.get('url'), r.get('body')
        if not url or body is None:
            continue
        copies[url] = copies.get(url, 0) + 1
        if url not in best or len(body) > len(best[url]['body']):
            best[url] = r
    index = {}
    for n, (url, r) in enumerate(sorted(best.items())):
        name = f'{n:06d}.bin'
        path = os.path.join(store, name)
        if not os.path.exists(path):
            with open(path, 'wb') as f:
                f.write(r['body'])
        index[url] = {'file': name, 'type': r.get('type') or '', 'site': r.get('site'),
                      'time': r.get('time'), 'copies': copies[url]}
    with open(index_path, 'w', encoding='utf-8') as f:
        json.dump({'version': VERSION, 'source': source, 'records': index}, f)
    return index_path


class Store:
    """Read side: url -> (bytes, type) from a written store."""

    def __init__(self, index_path: str):
        with open(index_path, encoding='utf-8') as f:
            data = json.load(f)
        if data.get('version') != VERSION:
            raise ValueError(f'replay store version {data.get("version")} not supported')
        self.folder = os.path.dirname(index_path)
        self.source = data.get('source', '')
        self.records = data.get('records', {})

    def get(self, url: str):
        rec = self.records.get(url)
        if rec is None:
            return None
        with open(os.path.join(self.folder, rec['file']), 'rb') as f:
            return f.read(), rec.get('type') or 'application/octet-stream'

    def info(self, url: str) -> dict | None:
        return self.records.get(url)
