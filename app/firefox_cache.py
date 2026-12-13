"""firefox_cache.py — decode Firefox (Gecko) cache2 entries: Firefox for
Android's HTTP cache, and any other app built on GeckoView.

Qt-free. Reads one entry's bytes; never touches the archive itself.

Where: data/data/org.mozilla.firefox/cache/<profile>.default/cache2/
  entries/<40 hex>   one cached response (name = SHA-1 of its key)
  doomed/<number>    an entry Firefox was deleting (renamed here first)
  index              the cache's own index (not needed to read an entry)

Entry layout (CacheFileMetadata, version 3), read from the Android 14
JoshHickman image (2026-12-12: all 3,702 entries decoded with every byte
accounted for, see is_consistent):
  body                       the response body, as received
  u32 metadata hash
  u16 per 256 KiB body chunk  chunk hashes (none for an empty body)
  u32 version (3), u32 fetch count, u32 last fetched, u32 last modified,
  u32 frecency, u32 expiration time, u32 key size, u32 flags
  key (key size bytes) + NUL  e.g. ":https://site/img.jpg", "a,:https://..."
                              or "O^partitionKey=...,a,:https://..."
  elements                   NUL-terminated name/value pairs:
                             "request-method", "response-head" (status line
                             + headers), "security-info", "net-response-
                             time-onstart", ...
  u32 metadata offset        = the body's size
All integers big-endian. Times are Unix seconds (UTC).

What the fields mean:
- last fetched: when Firefox last read this entry (a later visit to a page
  that used it updates it); last modified: when the entry was last written.
  Neither is proof the user looked at the item: background and ad requests
  are cached too.
- fetch count: how many times the entry was used.
- The body is stored as the server sent it: a Content-Encoding (gzip, br,
  deflate) in response-head means it is still compressed.
"""

from __future__ import annotations

import datetime as _dt
import re
import struct

CHUNK_SIZE = 256 * 1024
KNOWN_VERSIONS = (3,)
_HEADER = struct.Struct('>8I')          # version .. flags
_ENTRY_NAME = re.compile(r'^[0-9A-F]{40}$')


class EntryError(ValueError):
    """The bytes do not follow the cache2 entry layout."""


_DOOMED_NAME = re.compile(r'^\d+$')


def is_entry_path(ui_path: str) -> bool:
    """A cache2 entry file: .../cache2/entries/<40 hex>, or one Firefox was
    deleting when the phone was imaged: .../cache2/doomed/<number> (an entry
    is renamed there before it is removed; the same layout). The entry's
    decoder still has to accept the bytes."""
    head, _, name = ui_path.rpartition('/')
    if head.endswith('/cache2/entries'):
        return bool(_ENTRY_NAME.match(name))
    return head.endswith('/cache2/doomed') and bool(_DOOMED_NAME.match(name))


def _when(secs: int):
    if not secs:
        return None
    try:
        return _dt.datetime.fromtimestamp(secs, _dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def url_from_key(key: str) -> str:
    """The URL in a cache key: the part after the first ':' that follows
    the key's flags (",a," anonymous, "O^..." origin attributes, "~<id>"
    post id...). Keys are 'flags:URL', the flags never containing ':'
    except inside "O^" attributes, which end at the first ','."""
    k = key
    if k.startswith('O^'):
        comma = k.find(',')
        k = k[comma + 1:] if comma >= 0 else ''
    colon = k.find(':')
    return k[colon + 1:] if colon >= 0 else key


def _parse_response_head(head: str) -> tuple[str, dict]:
    lines = head.replace('\r\n', '\n').split('\n')
    status = lines[0].strip() if lines else ''
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, sep, value = line.partition(':')
        if sep and name.strip():
            headers.setdefault(name.strip().lower(), value.strip())
    return status, headers


def parse_entry(data: bytes) -> dict:
    """Decode one entry. 'consistent' is True only when every part of the
    metadata lines up exactly with the file's length, so an entry whose
    layout differs from the one above is never decoded silently."""
    if len(data) < 4 + _HEADER.size + 1 + 4:
        raise EntryError('entry too short')
    meta_off = struct.unpack_from('>I', data, len(data) - 4)[0]
    if meta_off > len(data) - 4:
        raise EntryError('metadata offset past end of entry')
    n_chunks = (meta_off + CHUNK_SIZE - 1) // CHUNK_SIZE
    o = meta_off + 4 + 2 * n_chunks
    if o + _HEADER.size > len(data):
        raise EntryError('metadata header past end of entry')
    (version, fetch_count, last_fetched, last_modified, frecency,
     expiration, key_size, flags) = _HEADER.unpack_from(data, o)
    o += _HEADER.size
    if o + key_size + 1 > len(data) - 4:
        raise EntryError('key past end of entry')
    key_b = data[o:o + key_size]
    key_nul = data[o + key_size] == 0
    o += key_size + 1
    elems_b = data[o:len(data) - 4]
    parts = elems_b.split(b'\x00')
    # NUL-terminated pairs: the bytes end in NUL and split into an even
    # number of strings plus the empty tail after the last NUL
    elements_ok = (elems_b == b'' or (elems_b.endswith(b'\x00')
                                       and (len(parts) - 1) % 2 == 0))
    elements: dict[str, str] = {}
    if elements_ok:
        for i in range(0, len(parts) - 1, 2):
            elements[parts[i].decode('latin-1')] = parts[i + 1].decode('latin-1')
    key = key_b.decode('utf-8', 'replace')
    status, headers = _parse_response_head(elements.get('response-head', ''))
    return {
        'version': version,
        'key': key,
        'url': url_from_key(key),
        'fetch_count': fetch_count,
        'last_fetched': _when(last_fetched),
        'last_modified': _when(last_modified),
        'expiration': _when(expiration) if expiration != 0xFFFFFFFF else None,
        'frecency': frecency,
        'flags': flags,
        'request_method': elements.get('request-method'),
        'status': status,
        'headers': headers,
        'content_type': headers.get('content-type', '').split(';')[0].strip() or None,
        'elements': elements,
        'body': data[:meta_off],
        'consistent': (version in KNOWN_VERSIONS and key_nul and elements_ok),
    }


def decoded_body(rec: dict) -> bytes | None:
    """The body with any Content-Encoding removed (None if it can't be)."""
    body = rec.get('body') or b''
    enc = (rec.get('headers') or {}).get('content-encoding', '').strip().lower()
    if not enc or enc == 'identity':
        return body
    import artifact_runner
    out, _error = artifact_runner.decompress_http_body(body, enc)
    return out


def looks_like_entry(data: bytes) -> bool:
    try:
        return parse_entry(data)['consistent']
    except (EntryError, struct.error):
        return False


def format_entry_text(data: bytes) -> str | None:
    """An entry's own information as readable text, for the File Browser's
    Text tab. None if *data* isn't a cache2 entry."""
    if not looks_like_entry(data):
        return None
    r = parse_entry(data)
    fmt = lambda t: t.strftime('%Y-%m-%d %H:%M:%S UTC') if t else '(not recorded)'
    body = decoded_body(r)
    lines = [
        'Firefox (Gecko) cache entry',
        '',
        f"URL:              {r['url'] or '(not recorded)'}",
        f"Cache key:        {r['key']}",
        f"HTTP status:      {r['status'] or '(not found)'}",
        f"Content-Type:     {r['content_type'] or '(none)'}",
        f"Content-Encoding: {r['headers'].get('content-encoding') or '(none)'}",
        f"Last fetched:     {fmt(r['last_fetched'])}",
        f"Last modified:    {fmt(r['last_modified'])}",
        f"Fetch count:      {r['fetch_count']}",
        f"Entry file size:  {len(data):,} bytes",
        f"Body (stored):    {len(r['body']):,} bytes",
        f"Body (decoded):   {len(body):,} bytes" if body is not None
        else 'Body (decoded):   (could not be decompressed)',
        '',
        'Last fetched is when Firefox last used the entry, not proof it was '
        'viewed: adverts and background requests are cached too.',
    ]
    head = r['elements'].get('response-head')
    if head:
        lines += ['', 'Response headers:', head.strip()]
    return '\n'.join(lines)
