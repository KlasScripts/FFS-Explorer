"""chrome_cache.py — Chrome's HTTP disk cache (Simple Cache format), and
synthesizing a self-contained .mhtml document from a cached page plus
whatever of its own sub-resources also survive in the same cache.

Format reverse-engineered directly against real cache entries from this
project's own Android 14 JoshHickman casework (data/data/com.android.chrome/
cache/Cache/Cache_Data/*) — NOT the app_chrome/Default database directory
every other Chrome parser in this project reads from; this is a genuinely
different location. Verified end-to-end on two real, independently-known
cached pages (Chrome History already documented both titles): both
decompress to real HTML whose own <title> matches Chrome History's title
for that URL exactly.

On-disk entry layout, per file (each file is ONE Simple Cache entry,
version 5 seen on real data; the trailing "_0" in Chrome's own filenames is
this project's OWN convention only in that a "_s" suffix marks a sparse/
range-request entry, handled identically here — both are read whole):

    [SimpleFileHeader, 24 bytes: magic(Q) version(I) key_length(I)
     key_hash(I) reserved(I)]
    [key, key_length bytes -- the cache KEY, not just a URL, see
     _parse_cache_key]
    [STREAM 1 -- the response BODY, compressed however Content-Encoding
     says]
    [EOF record for stream 1]
    [STREAM 0 -- raw HTTP response headers (NUL-separated, exactly
     Chromium's own HttpResponseHeaders::raw_headers() serialization,
     status line first) followed by SSL certificate / connection metadata
     as a separate pickle blob -- not parsed here, not needed]
    [EOF record for stream 0]

The 24-byte header is confirmed one uint32 longer than the header this
project could find independently documented elsewhere (magic/version/
key_length/key_hash, 20 bytes) -- verified directly by finding the actual
key text was consistently truncated by exactly 4 bytes at the classic
20-byte offset, and exactly correct at 24, on two independent real
entries. Never trust a byte-offset claim about this format without
checking against real data the way this was checked.

EOF-record boundaries are located by searching for Simple Cache's own EOF
magic number, not by computing an expected offset — deliberately: it is a
reliable anchor regardless of any (real, observed) padding/reserved-field
quirks the header itself might have, the same reasoning the 24-vs-20-byte
header discovery above already demonstrated once.

Nothing here ever writes to the archive; every function takes bytes
already in memory and returns None (never raises) on anything that
doesn't parse as expected — a cache is exactly the kind of structure
where a single corrupt/partially-overwritten entry among thousands must
never take down the whole parser run.
"""

import re
import struct
import zlib
from urllib.parse import urljoin, urlparse

from artifact_runner import decompress_http_body as _decompress_body

_HEADER_MAGIC = 0xfcfb6d1ba7725c30
_EOF_MAGIC = struct.pack('<Q', 0xf4fa6f45970d41d8)
_HEADER_STRUCT = struct.Struct('<QIIII')   # magic, version, key_len, key_hash, reserved
_HEADER_SIZE = _HEADER_STRUCT.size          # 24 -- see module docstring


def _parse_cache_key(key: str) -> tuple[str | None, str]:
    """Chrome's HTTP Cache Partitioning (Network State Partitioning) key
    format, confirmed on real data: "<flags>/_dk_<top-level-site>
    <top-level-site> <resource-url>" for a partitioned entry (the
    top-level site appears twice — real cache-key behavior, not a
    parsing artifact, confirmed identically on every partitioned entry
    checked), or just a bare URL for an unpartitioned one (older/simpler
    entries — never assumed absent, only reported when genuinely not
    found). Returns (top_level_site_or_None, resource_url) — resource_url
    is always the LAST whitespace-separated token, which is what's
    actually cacheable/fetchable regardless of which key shape this is."""
    key = key.lstrip('\x00').strip()
    if '_dk_' in key:
        after = key.split('_dk_', 1)[1]
        parts = after.split(' ')
        if len(parts) >= 3:
            return parts[0], _strip_key_flags(parts[-1])
        if len(parts) == 2:
            return parts[0], _strip_key_flags(parts[-1])
    parts = key.split(' ')
    return None, _strip_key_flags(parts[-1] if parts else key)


# A key with no partition can still start with Chrome's flags prefix, e.g.
# "1/0/https://host/path" — found 2026-10-22 on roughly half the real records
# checked (CTF26, Android 14 JoshHickman). Only stripped when what follows is
# a real URL scheme, so a genuine path that happens to start with digits is
# never cut. The raw key stays available as 'key'.
_KEY_FLAGS = re.compile(r'^\d+/\d+/(?=[A-Za-z][A-Za-z0-9+.-]*:)')


def _strip_key_flags(resource: str) -> str:
    return _KEY_FLAGS.sub('', resource, count=1)


def _parse_raw_headers(blob: bytes) -> tuple[str, dict[str, str]]:
    """blob is Chromium's own HttpResponseHeaders::raw_headers() format:
    status line, then NUL-separated "Name: Value" lines, no trailing
    terminator required here (caller already sliced up to the double-NUL
    that ends the block). Duplicate header names (real HTTP allows
    repeats, e.g. multiple Set-Cookie) are joined with '; ' rather than
    the last one silently winning — never drop a real header value."""
    lines = [l.decode('utf-8', errors='replace') for l in blob.split(b'\x00') if l]
    status_line = lines[0] if lines else ''
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ':' not in line:
            continue
        name, _, value = line.partition(':')
        name = name.strip().lower()
        value = value.strip()
        headers[name] = f'{headers[name]}; {value}' if name in headers else value
    return status_line, headers


def parse_simple_cache_entry(raw: bytes) -> dict | None:
    """Parse one Simple Cache entry file's raw bytes. Returns None if it
    doesn't structurally look like one at all (wrong magic, truncated) —
    every OTHER kind of problem (unresolvable headers, failed
    decompression) is reported as a field on the returned dict instead,
    since a partial read of a real cache entry is still real evidence,
    the same "partial beats none, but state it" principle sqlite_carve.py
    already applies to a truncated carved record.

    Returns {'url', 'top_level_site', 'status_line', 'headers' (dict,
    lowercased names), 'content_type', 'content_encoding', 'body' (bytes
    or None), 'body_error' (str or None), 'raw_body_length',
    'header_parse_error' (str or None, when stream 0 couldn't be located
    at all)}."""
    try:
        if len(raw) < _HEADER_SIZE:
            return None
        magic, version, key_len, key_hash, _reserved = _HEADER_STRUCT.unpack_from(raw, 0)
        if magic != _HEADER_MAGIC:
            return None
        key_start = _HEADER_SIZE
        key = raw[key_start:key_start + key_len].decode('utf-8', errors='replace')
        top_level_site, url = _parse_cache_key(key)
        raw_key = key

        body_start = key_start + key_len
        eof1 = raw.find(_EOF_MAGIC, body_start)
        if eof1 == -1:
            # No stream boundary found at all -- can't even isolate the
            # body from whatever follows. Real, not hypothetical: happens
            # for a genuinely truncated/partially-overwritten entry.
            return {
                'url': url, 'top_level_site': top_level_site, 'key': raw_key,
                'status_line': '', 'headers': {}, 'content_type': '',
                'content_encoding': '', 'body': None,
                'body_error': None, 'raw_body_length': 0,
                'header_parse_error': 'no stream boundary found (truncated entry)',
            }
        body = raw[body_start:eof1]

        status_line, headers, header_err = '', {}, None
        status_idx = raw.find(b'HTTP/1.', eof1)
        if status_idx == -1:
            header_err = 'HTTP status line not found after body stream'
        else:
            hdr_end = raw.find(b'\x00\x00', status_idx)
            if hdr_end == -1:
                header_err = 'header block had no terminator'
            else:
                status_line, headers = _parse_raw_headers(raw[status_idx:hdr_end])

        content_type = headers.get('content-type', '')
        content_encoding = headers.get('content-encoding', '')
        decoded_body, body_error = _decompress_body(body, content_encoding)

        return {
            'url': url,
            'key': raw_key,
            'top_level_site': top_level_site,
            'status_line': status_line,
            'headers': headers,
            'content_type': content_type,
            'content_encoding': content_encoding,
            'body': decoded_body,
            'body_error': body_error,
            'raw_body_length': len(body),
            'header_parse_error': header_err,
        }
    except Exception as exc:
        return {
            'url': None, 'top_level_site': None, 'status_line': '',
            'headers': {}, 'content_type': '', 'content_encoding': '',
            'body': None, 'body_error': None, 'raw_body_length': 0,
            'header_parse_error': f'unexpected error: {exc}',
        }


# ── Sparse entries ('<hash>_s'): media streamed in byte ranges ─────────────
# Chrome stores range-requested responses (video/audio playback) in a
# separate sparse file next to the '<hash>_0' record: the same 24-byte header
# and key, then chunks, each a 32-byte header — range magic (Q), offset in
# the resource (q), length (q), CRC-32 of the data (I), 4 bytes padding —
# followed by the data. Confirmed 2026-10-22 on 193 real sparse files
# (CTF26, Android 14 JoshHickman, Android 15 CTF25): 15,975 of 15,976 chunks
# match their CRC-32, and every file decodes exactly to its end.
_SPARSE_RANGE_MAGIC = 0xeb97bf016553676b
_SPARSE_RANGE = struct.Struct('<QqqI4x')     # 32 bytes
# Gaps are zero-filled so later chunks stay at their real offsets (MP4 boxes
# are position-dependent) — unless the cached chunks are scattered over a much
# bigger span, when only the contiguous part from offset 0 is rebuilt.
_SPARSE_MAX_SPAN_RATIO = 4
_SPARSE_MAX_SPAN_BYTES = 64 * 1024 * 1024


def is_sparse(raw: bytes) -> bool:
    """A Simple Cache header whose key is followed by a sparse range."""
    if not looks_like_record(raw):
        return False
    key_len = _HEADER_STRUCT.unpack_from(raw, 0)[2]
    pos = _HEADER_SIZE + key_len
    return len(raw) >= pos + 8 and struct.unpack_from('<Q', raw, pos)[0] == _SPARSE_RANGE_MAGIC


def parse_sparse_entry(raw: bytes) -> dict | None:
    """Decode a '<hash>_s' sparse file. Returns {'key', 'url',
    'top_level_site', 'chunks' (count), 'bad_crc' (count), 'covered' (bytes
    cached), 'span' (end of the furthest chunk), 'gaps' (count), 'starts_at_0',
    'data' (rebuilt bytes, or None), 'prefix_only' (True when only the part
    from offset 0 was rebuilt), 'parse_error' (str or None)}; None if *raw*
    isn't a sparse entry. Chunks failing their CRC are still used and
    counted, not dropped — partial evidence beats none, stated."""
    if not is_sparse(raw):
        return None
    _magic, _ver, key_len, _hash, _res = _HEADER_STRUCT.unpack_from(raw, 0)
    key = raw[_HEADER_SIZE:_HEADER_SIZE + key_len].decode('utf-8', errors='replace')
    site, url = _parse_cache_key(key)
    pos = _HEADER_SIZE + key_len
    chunks, bad_crc, err = [], 0, None
    while pos + _SPARSE_RANGE.size <= len(raw):
        magic, offset, length, crc = _SPARSE_RANGE.unpack_from(raw, pos)
        if magic != _SPARSE_RANGE_MAGIC or offset < 0 or length < 0:
            err = f'unexpected bytes at {pos:,}'
            break
        data = raw[pos + _SPARSE_RANGE.size:pos + _SPARSE_RANGE.size + length]
        if len(data) < length:
            err = f'chunk at {pos:,} truncated'
            data = data
        if zlib.crc32(data) != crc:
            bad_crc += 1
        chunks.append((offset, data))
        pos += _SPARSE_RANGE.size + length
        if err:
            break
    chunks.sort(key=lambda c: c[0])
    covered = sum(len(d) for _, d in chunks)
    span = max((o + len(d) for o, d in chunks), default=0)
    gaps = sum(1 for (a, da), (b, _) in zip(chunks, chunks[1:]) if a + len(da) < b)
    if chunks and chunks[0][0] > 0:
        gaps += 1
    out = {'key': key, 'url': url, 'top_level_site': site, 'chunks': len(chunks),
           'bad_crc': bad_crc, 'covered': covered, 'span': span, 'gaps': gaps,
           'starts_at_0': bool(chunks) and chunks[0][0] == 0, 'data': None,
           'prefix_only': False, 'parse_error': err}
    if not chunks:
        return out
    if span > _SPARSE_MAX_SPAN_RATIO * covered and span > _SPARSE_MAX_SPAN_BYTES:
        buf = bytearray()
        for offset, data in chunks:
            if offset > len(buf):
                break
            buf[offset:offset + len(data)] = data
        out['data'] = bytes(buf) if buf else None
        out['prefix_only'] = True
    else:
        buf = bytearray(span)
        for offset, data in chunks:
            buf[offset:offset + len(data)] = data
        out['data'] = bytes(buf)
    return out


def looks_like_record(raw: bytes) -> bool:
    """True if *raw* starts with a Simple Cache entry's own magic number."""
    return len(raw) >= _HEADER_SIZE and _HEADER_STRUCT.unpack_from(raw, 0)[0] == _HEADER_MAGIC


def format_record_text(raw: bytes) -> str | None:
    """The record's own information as readable text, for the File
    Browser's Text tab (any app's Simple Cache record — added 2026-10-22,
    owner request: double-clicking a cache record shows its information
    there). Everything parse_simple_cache_entry found, plus anything it
    couldn't: a truncated record or failed decompression is stated, not
    hidden. None if *raw* isn't a Simple Cache record at all."""
    if not looks_like_record(raw):
        return None
    if is_sparse(raw):
        return _format_sparse_text(raw)
    rec = parse_simple_cache_entry(raw)
    if rec is None:
        return None
    body = rec.get('body')
    lines = [
        'Chromium Simple Cache record',
        '',
        f"URL:              {rec.get('url') or '(not recorded)'}",
        f"Cache key:        {rec.get('key') or '(not recorded)'}",
        f"Top-level site:   {rec.get('top_level_site') or '(none)'}",
        f"HTTP status:      {rec.get('status_line') or '(not found)'}",
        f"Content-Type:     {rec.get('content_type') or '(none)'}",
        f"Content-Encoding: {rec.get('content_encoding') or '(none)'}",
        f"Record file size: {len(raw):,} bytes",
        f"Body (stored):    {rec.get('raw_body_length', 0):,} bytes",
        f"Body (decoded):   {len(body):,} bytes" if body is not None else 'Body (decoded):   (not available)',
    ]
    if rec.get('body_error'):
        lines.append(f"Body problem:     {rec['body_error']}")
    if rec.get('header_parse_error'):
        lines.append(f"Header problem:   {rec['header_parse_error']}")
    headers = rec.get('headers') or {}
    lines += ['', f"Response headers ({len(headers)}):"]
    width = max((len(k) for k in headers), default=0)
    lines += [f"  {k.ljust(width)}  {v}" for k, v in headers.items()]
    return '\n'.join(lines)


def _format_sparse_text(raw: bytes) -> str:
    sp = parse_sparse_entry(raw) or {}
    span, covered = sp.get('span', 0), sp.get('covered', 0)
    if sp.get('chunks') and sp.get('starts_at_0') and not sp.get('gaps'):
        coverage = f"{covered:,} bytes from offset 0, no gaps"
    else:
        coverage = (f"{covered:,} of {span:,} bytes cached, {sp.get('gaps', 0)} gap(s)"
                    + (" — only the part from offset 0 was rebuilt" if sp.get('prefix_only') else
                       " — gaps rebuilt as zero bytes"))
    lines = [
        'Chromium Simple Cache sparse entry (media fetched in byte ranges)',
        '',
        f"URL:              {sp.get('url') or '(not recorded)'}",
        f"Cache key:        {sp.get('key') or '(not recorded)'}",
        f"Top-level site:   {sp.get('top_level_site') or '(none)'}",
        f"File size:        {len(raw):,} bytes",
        f"Chunks:           {sp.get('chunks', 0):,}",
        f"Cached content:   {coverage}",
        f"CRC-32 check:     " + ("all chunks match" if not sp.get('bad_crc')
                                 else f"{sp['bad_crc']} chunk(s) FAILED (data kept)"),
    ]
    if sp.get('parse_error'):
        lines.append(f"Problem:          {sp['parse_error']}")
    lines += ['', "The HTTP headers (content type, total size, dates) are in the",
              "matching '<same hash>_0' record in this folder."]
    return '\n'.join(lines)


# ── HTML reference extraction + MHTML synthesis ─────────────────────────────

# Deliberately a lightweight regex scan, not a real HTML/CSS parser — this
# project has no HTML-parsing dependency anywhere else and adding one just
# for this would be disproportionate. Covers the attributes that actually
# carry a fetchable sub-resource URL in ordinary markup; a page relying on
# JS to construct resource URLs at runtime (common on real, especially
# heavily-scripted, sites) is a known, expected gap — this synthesizes what
# a static reference scan can find, not a full browser fetch, which is
# exactly the "data may be missing" limitation inherent to reconstructing
# from a cache rather than replaying a real page load.
_REF_RE = re.compile(
    rb'''(?:src|href)\s*=\s*["']([^"'#][^"']*)["']''', re.IGNORECASE)
_CSS_URL_RE = re.compile(rb'''url\(\s*["']?([^"')]+)["']?\s*\)''', re.IGNORECASE)


def _join(base_url: str, ref: str) -> str | None:
    """urljoin, or None for a reference it can't read (e.g. "http://[::1",
    an unclosed IPv6 bracket: ValueError). Such a reference can't name a
    cached file, so it is skipped; before 2026-12-13 one of these in one
    page stopped the whole report (Safari Cache on the iOS 16.5 image)."""
    try:
        return urljoin(base_url, ref)
    except ValueError:
        return None


def find_referenced_urls(html: bytes, base_url: str) -> list[str]:
    """Every local resource URL a page's own markup references (img/
    script/link src|href, plus CSS url()), resolved to absolute against
    *base_url*. De-duplicated, order-preserving. Data URIs and fragment-
    only references are skipped (data: has nothing to look up in the
    cache; a bare "#anchor" resolves to base_url itself, never a real
    sub-resource)."""
    seen, out = set(), []
    for pattern in (_REF_RE, _CSS_URL_RE):
        for m in pattern.finditer(html):
            raw_ref = m.group(1).decode('utf-8', errors='replace').strip()
            if not raw_ref or raw_ref.startswith('data:'):
                continue
            absolute = _join(base_url, raw_ref)
            if absolute is None:
                continue
            if absolute not in seen:
                seen.add(absolute)
                out.append(absolute)
    return out


def _mime_boundary() -> str:
    import uuid
    return f'----MultipartBoundary--{uuid.uuid4().hex}{uuid.uuid4().hex[:16]}----'


def build_synthetic_mhtml(main_url: str, main_html: bytes,
                          resources: dict[str, tuple[bytes, str]],
                          title: str = '') -> bytes:
    """Assemble a real multipart/related .mhtml document from a
    reconstructed page (*main_html*) plus whatever of its referenced
    sub-resources were actually found elsewhere in the SAME cache
    (*resources*: {absolute_url: (raw_bytes, content_type)}). Uses
    Content-Location per MIME part to identify each resource by its
    OWN original URL — exactly how a real Chrome-generated .mhtml
    archive already links its own parts (confirmed directly against a
    real Chrome Offline Pages archive earlier in this project — see
    artifact_media.py's _build_webpage) — rather than rewriting the
    HTML's own attribute values to point at Content-IDs, which risks
    corrupting anything JS-driven in the markup. QWebEngineView resolves
    references by matching against Content-Location, so this needs no
    HTML rewriting at all: the reconstructed page's markup is embedded
    completely unmodified, byte for byte.

    Marked plainly as a RECONSTRUCTION, not a real Chrome-generated
    snapshot — the top-level headers say so explicitly, and a resource
    the cache no longer has (evicted, never cached, blocked by an
    extension, etc.) is simply absent, the same "absence isn't evidence
    it never existed" caveat this project's whole chrome_offline_pages.py
    description already carries for Chrome's OWN snapshot mechanism."""
    boundary = _mime_boundary()
    parts = []

    main_part = (
        f'Content-Type: text/html; charset=utf-8\r\n'
        f'Content-Transfer-Encoding: binary\r\n'
        f'Content-Location: {main_url}\r\n\r\n'
    ).encode('ascii') + main_html + b'\r\n'
    parts.append(main_part)

    import base64
    for url, (raw_bytes, content_type) in resources.items():
        b64 = base64.b64encode(raw_bytes)
        # MIME requires base64 payload wrapped at 76 chars/line.
        wrapped = b'\r\n'.join(b64[i:i + 76] for i in range(0, len(b64), 76))
        part = (
            f'Content-Type: {content_type or "application/octet-stream"}\r\n'
            f'Content-Transfer-Encoding: base64\r\n'
            f'Content-Location: {url}\r\n\r\n'
        ).encode('ascii') + wrapped + b'\r\n'
        parts.append(part)

    body = (f'\r\n--{boundary}\r\n').encode('ascii').join([b''] + parts) + \
           f'\r\n--{boundary}--\r\n'.encode('ascii')

    header = (
        f'From: <Saved by Claude (ios-ffs-browser reconstruction, NOT a real '
        f'Chrome snapshot -- assembled from separately cached resources; '
        f'anything the cache no longer holds is simply absent, not confirmed '
        f'never loaded)>\r\n'
        f'Snapshot-Content-Location: {main_url}\r\n'
        f'Subject: {title}\r\n'
        f'MIME-Version: 1.0\r\n'
        f'Content-Type: multipart/related;\r\n'
        f'\ttype="text/html";\r\n'
        f'\tboundary="{boundary}"\r\n\r\n'
    ).encode('utf-8')

    return header + body


# ── Full directory pass, shared by both split reports ───────────────────────
#
# artifacts/android/chrome_cache_media.py ("Chrome Cache - Media") and
# chrome_cache_pages.py ("Chrome Cache - Pages") each call parse_all_entries
# and filter/project the SAME full parse down to their own rows, rather than
# each re-implementing the entry-decode/reconstruction loop -- two
# independent parser RUNS (each pays the ~3,000-entry decode cost once, see
# CLAUDE.md for the measured ~1s/run), never two copies of the actual
# decode/reconstruct LOGIC. Originally one merged parser with a custom
# nested-tree UI, then a custom flat-table UI with three filtered views under
# one node; split into two genuinely separate top-level reports per direct
# instruction -- "changing chrome cache to two report rather than nested ...
# chrome cache - media and chrome cache - pages."

def _extract_title(html: bytes) -> str:
    m = re.search(rb"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if not m:
        return ""
    return m.group(1).decode("utf-8", errors="replace").strip()


_HEAD_RE = re.compile(rb'<head\b[^>]*>.*?</head>', re.I | re.S)
_SCRIPT_RE = re.compile(rb'<script\b[^>]*>.*?</script>', re.I | re.S)
_STYLE_RE = re.compile(rb'<style\b[^>]*>.*?</style>', re.I | re.S)
_TAG_RE = re.compile(rb'<[^>]+>')


def _visible_static_text_length(html: bytes) -> int:
    """Best-effort estimate of how much text a JS-DISABLED render of this
    page would actually show -- <head> (title/meta, never rendered body
    text), <script>, and <style> content are stripped before counting,
    the same three things a real renderer never displays as page text
    either. Exists specifically to flag which reconstructed pages are
    worth opening at all: prompted directly after a report that "most of
    the mhtml do not work" -- investigated by actually rendering every
    one of this case's own 141 real reconstructions in a real headless
    QWebEngineView with the SAME JavaScript-disabled lockdown the real
    viewer uses (MediaFullViewDialog._build_webpage), not guessed at.
    Result: NOT a reconstruction bug -- of 141, exactly 23 pages have
    any real static body content, and all 23 render with real matching
    text; the other 118 are genuinely empty outside a <script> tag (ad-
    auction payloads, tracking-sync JS, React/SPA app shells like
    Discord/Calendly whose entire body is one empty <div id="root">) --
    correctly blank once JS is off, the same known "JS-driven content is
    a gap" limitation this module's own find_referenced_urls already
    documents, just now surfaced per-row instead of discovered by
    opening each one. This exact 40-char threshold, applied to this
    exact heuristic, was cross-checked against the real render of all
    141 real pages in this project's own Android 14 JoshHickman case and
    matched EVERY ONE (23 flagged "has content" / 23 actually rendered
    text, 118 / 118 blank) -- not assumed accurate."""
    stripped = _HEAD_RE.sub(b'', html)
    stripped = _SCRIPT_RE.sub(b'', stripped)
    stripped = _STYLE_RE.sub(b'', stripped)
    text = _TAG_RE.sub(b' ', stripped)
    return len(b' '.join(text.split()))


def _safe_filename(url: str) -> str:
    import hashlib
    return hashlib.sha1(url.encode("utf-8", errors="replace")).hexdigest()


def _parse_http_date(date_header):
    """RFC 2822 HTTP Date header -> Unix epoch seconds (int), or None if
    absent/unparseable. This is the response's own Date header (when Chrome
    fetched/revalidated it), the only real timestamp a Simple Cache entry's
    own headers carry -- not a claim about when the examiner's device first
    cached it (no such field survives in what this format exposes)."""
    if not date_header:
        return None
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(date_header)
        return int(dt.timestamp())
    except Exception:
        return None


def _guess_media_ext(content_type: str) -> str:
    import mimetypes
    bare = (content_type or '').split(';', 1)[0].strip().lower()
    ext = mimetypes.guess_extension(bare) if bare else None
    return ext or '.bin'


def _parsed_cache(paths: dict, cache_ui_prefix: str, cache_physical_prefix: str):
    """(parsed, url_index, page_refs, page_title_by_url, page_asset_urls,
    asset_referenced_by) for one Cache_Data folder: every entry read and
    parsed, and each html page's references worked out once. Kept in
    paths['_run_shared'] so Chrome Cache - Media and - Pages in one run
    read and parse the cache once (2026-12-13, speed only; the entries are
    only read after this returns)."""
    shared = paths.get("_run_shared")
    key = ("chrome_cache_parsed", cache_physical_prefix)
    if shared is not None and key in shared:
        # the second report: the bodies (over a GB on a big cache) are
        # not kept for the rest of the run
        return shared.pop(key)
    zip_names = paths.get("_zip_names") or []
    # "_0" = an ordinary entry (headers+body, possibly merged into one
    # file -- see this module's own docstring); "_s" = a sparse/range-
    # request entry (e.g. byte-range video caching), read the identical
    # way. index/index-dir files are Simple Cache's own lookup index, not
    # individual resource entries -- skipped, not missed: they carry no
    # single resource's own headers/body to show.
    entry_names = [
        n for n in zip_names
        if n.startswith(cache_physical_prefix) and (n.endswith("_0") or n.endswith("_s"))
    ]
    read_many = paths.get("_read_zip_many")
    if read_many is not None:
        items = read_many(entry_names)
    else:
        read_bytes = paths["_read_zip_bytes"]
        items = ((n, read_bytes(n)) for n in entry_names)

    # First pass: parse every entry and index by its own resource URL, so
    # a later page's own reference scan can look siblings up by URL
    # regardless of which order entries happen to be enumerated in.
    parsed = []
    url_index = {}
    for physical_path, data in items:
        if data is None:
            continue
        entry = parse_simple_cache_entry(data)
        if entry is None or not entry.get("url"):
            continue
        # Stored in true ui_path form (app_base's own convention + this
        # entry's bare filename), NOT the physical_path just used to read
        # it -- this is what later gets persisted as raw_ui_path and read
        # again by the GUI's OWN _read_zip_bytes (hex_viewer.py), which
        # expects a ui_path and resolves it through the adapter itself;
        # handing it an already-physical path would double-resolve to
        # something that doesn't exist.
        basename = physical_path.rsplit("/", 1)[-1]
        entry["_ui_path"] = cache_ui_prefix + basename
        parsed.append(entry)
        url_index[entry["url"]] = entry

    # Second pass, page-only: every image/video URL that ANY html page's
    # own reference scan resolved to a sibling in this same cache -- both
    # directions built together (page->assets AND asset->pages) so
    # there's exactly one definition of "linked to a page" that both
    # reports agree with, not two separately-derived ones that could
    # drift apart.
    page_refs: dict[str, list] = {}                # page url -> find_referenced_urls
    page_asset_urls: dict[str, list[str]] = {}     # page url -> [asset urls]
    asset_referenced_by: dict[str, list[str]] = {} # asset url -> [page urls]
    page_title_by_url: dict[str, str] = {}         # page url -> its own <title>
    for entry in parsed:
        content_type = entry.get("content_type") or ""
        if "text/html" not in content_type.lower() or not entry.get("body"):
            continue
        page_title_by_url[entry["url"]] = _extract_title(entry["body"])
        refs = find_referenced_urls(entry["body"], entry["url"])
        page_refs[id(entry)] = refs
        assets = []
        for ref_url in refs:
            sibling = url_index.get(ref_url)
            if not sibling or not sibling.get("body"):
                continue
            sib_type = (sibling.get("content_type") or "").lower()
            if sib_type.startswith("image/") or sib_type.startswith("video/"):
                assets.append(ref_url)
                asset_referenced_by.setdefault(ref_url, []).append(entry["url"])
        page_asset_urls[entry["url"]] = assets
    out = (parsed, url_index, page_refs, page_title_by_url, page_asset_urls, asset_referenced_by)
    if shared is not None:
        shared[key] = out
    return out


def parse_all_entries(paths: dict, keep: str | None = None) -> list[dict]:
    """Full pass over Cache_Data: parses every Simple Cache entry, builds
    the page->asset AND asset->page(s) cross-reference (the latter is
    chrome_cache_media.py's own `referenced_by_pages` column -- "so the
    examiner can search the pages table for it", per direct request),
    writes each successfully-decoded image/video body out as a real local
    file (`decoded_media_path`, needed because the RAW cache entry is still
    wrapped in Simple Cache's own container + whatever Content-Encoding
    applied, not directly decodable as an image), and each successfully-
    reconstructed HTML page out as a real .mhtml (`reconstructed_mhtml_path`,
    same reasoning as chrome_offline_pages.py's own real snapshots — see
    build_synthetic_mhtml above). Returns ONE row per cache entry with every
    field either split report needs; each just filters this down to its own
    content-type, rather than re-deriving any of it.

    Expects the SAME reserved `paths` keys artifact_runner.py's own
    run_artifact() sets up for a directory-enumerating parser (see
    artifact_runner.py's own comment on _zip_names/_read_zip_bytes/
    _app_base_ui_path/_parser_files_dir/_adapter) -- returns [] if any are
    missing, the same "nothing to do" contract chrome_cache_media.py/
    chrome_cache_pages.py's own run() already expects from the OLD single
    merged parser this replaces.

    *keep* ("media" / "pages" / None for both): which report is asking, so
    only that report's files are written (see below); its rows are the
    same either way. The read and parse are shared by the run's two Chrome
    cache reports (_parsed_cache)."""
    import os

    zip_names = paths.get("_zip_names") or []
    read_bytes = paths.get("_read_zip_bytes")
    app_base = paths.get("_app_base_ui_path", "")
    parser_dir = paths.get("_parser_files_dir")
    adapter = paths.get("_adapter")
    if not zip_names or read_bytes is None or not app_base or adapter is None:
        return []

    # _zip_names is the archive's own PHYSICAL namelist (see
    # artifact_runner.py's own comment on that reserved key) -- a bare
    # ui_path-style prefix like f"{app_base}/cache/..." never matches it
    # directly on a real archive (confirmed: this exact mistake was made
    # and caught here before shipping -- a zip_extras-format archive's
    # physical entries carry a "Dump/" root the ui_path convention
    # doesn't). Resolve the SAME prefix through the adapter first, the
    # same conversion every other extraction path in this project already
    # goes through, and filter the physical names against THAT instead.
    cache_ui_prefix = f"{app_base}/cache/Cache/Cache_Data/"
    cache_physical_prefix = adapter.resolve(cache_ui_prefix.rstrip("/")) + "/"
    (parsed, url_index, page_refs, page_title_by_url, page_asset_urls,
     asset_referenced_by) = _parsed_cache(paths, cache_ui_prefix, cache_physical_prefix)

    # keep: which report's own files to write into its folder -- "media"
    # (decoded pictures/videos) or "pages" (.mhtml copies and the replay
    # store); None writes both, as before. Each report's rows only use its
    # own, so writing the other's was a second copy on disk (2026-12-13).
    write_pages = keep in (None, "pages")
    write_media = keep in (None, "media")

    replay_index = None
    if parser_dir and write_pages:
        import replay_store
        replay_index = replay_store.write(parser_dir, (
            {'url': e['url'], 'body': e.get('body'), 'type': (e.get('content_type') or '').split(';')[0].strip(),
             'site': e.get('top_level_site'), 'time': None} for e in parsed if e.get('body')),
            'Chrome Simple Cache')

    out = []
    for entry in parsed:
        content_type = entry.get("content_type") or ""
        is_html = "text/html" in content_type.lower()
        is_media = content_type.lower().startswith(("image/", "video/"))
        reconstructed_path = ""
        decoded_media_path = ""
        refs_found = refs_resolved = None
        render_note = ""

        if is_html and entry.get("body") and parser_dir and write_pages:
            refs = page_refs[id(entry)]
            resources = {}
            for ref_url in refs:
                sibling = url_index.get(ref_url)
                if sibling and sibling.get("body"):
                    resources[ref_url] = (sibling["body"], sibling.get("content_type") or "")
            refs_found = len(refs)
            refs_resolved = len(resources)
            title = _extract_title(entry["body"])
            if _visible_static_text_length(entry["body"]) < 40:
                render_note = (
                    "No visible static content -- renders blank with "
                    "JavaScript disabled (script/ad-tech shell)")
            elif not any((ct or "").lower().startswith("text/css")
                        for _, ct in resources.values()):
                # A real, separate failure mode from the one above: real
                # text content exists, but NO stylesheet resolved for this
                # page -- confirmed directly against a real GTD ground-
                # truth pair (chrome-bbc-google-001): BBC's own site
                # ships zero <link rel="stylesheet"> in its static markup
                # at all (its actual styling is CSS-in-JS, injected by
                # the same JavaScript this viewer deliberately disables)
                # -- rendered SOLID BLACK top to bottom despite the DOM
                # text matching the real page exactly (confirmed via
                # toPlainText()). A page whose CSS ships as an ordinary
                # external stylesheet (confirmed on a real MLB article,
                # ONE resolved text/css part) renders correctly styled by
                # contrast -- so "zero resolved text/css" is a real,
                # verified signal, not a guess, though a page styled
                # ENTIRELY via inline <style> with no external stylesheet
                # reference at all would false-positive here (rare on
                # real sites, not observed in this verification).
                render_note = (
                    "No stylesheet resolved -- has real text content but "
                    "may render unstyled/plain (styling likely delivered "
                    "via JavaScript on this site, or its stylesheet "
                    "simply wasn't found in this same cache)")
            try:
                mhtml = build_synthetic_mhtml(
                    entry["url"], entry["body"], resources, title=title)
                dest = os.path.join(parser_dir, _safe_filename(entry["url"]) + ".mhtml")
                with open(dest, "wb") as f:
                    f.write(mhtml)
                reconstructed_path = dest
            except OSError:
                reconstructed_path = ""
        elif is_media and entry.get("body") and parser_dir and write_media:
            # Same idea as the .mhtml reconstruction above, for a raw
            # image/video body -- write the already-decompressed bytes out
            # as their own real local file so media_viewer.ThumbnailWorker
            # (which now reads a parser-generated LOCAL file directly, see
            # its own os.path.isabs() branch) can actually thumbnail/open
            # it; the RAW cache entry (raw_ui_path) is not itself
            # image/video-decodable, still wrapped in Simple Cache's own
            # container plus whatever Content-Encoding applied.
            ext = _guess_media_ext(content_type)
            dest = os.path.join(parser_dir, _safe_filename(entry["url"]) + ext)
            try:
                with open(dest, "wb") as f:
                    f.write(entry["body"])
                decoded_media_path = dest
            except OSError:
                decoded_media_path = ""

        page_title = _extract_title(entry["body"]) if is_html and entry.get("body") else ""
        # Delimited, not JSON -- artifact_db.py stores every column as
        # plain TEXT (see its own docstring); URLs never legitimately
        # contain a literal newline, so "\n"-joined is unambiguous.
        child_asset_urls = "\n".join(page_asset_urls.get(entry["url"], []))
        referencing_pages = asset_referenced_by.get(entry["url"], [])
        referenced_by_pages = "\n".join(referencing_pages)
        # Positionally parallel to referenced_by_pages (line N is that
        # page's own <title>, possibly empty) rather than combined into
        # one string -- title/url as separate columns is this project's
        # own established convention (see chrome_cache_pages.py's own
        # url/title columns).
        referenced_by_page_titles = "\n".join(
            page_title_by_url.get(u, "") for u in referencing_pages)

        out.append({
            "url": entry["url"],
            "title": page_title,
            "top_level_site": entry.get("top_level_site") or "",
            "status_line": entry.get("status_line") or "",
            "content_type": content_type,
            "content_encoding": entry.get("content_encoding") or "",
            "raw_body_length": entry.get("raw_body_length") or 0,
            "body_decoded_length": len(entry["body"]) if entry.get("body") else None,
            "body_error": entry.get("body_error") or "",
            "header_parse_error": entry.get("header_parse_error") or "",
            "response_date": entry.get("headers", {}).get("date") or "",
            "response_date_epoch": _parse_http_date(entry.get("headers", {}).get("date")),
            "references_found": refs_found,
            "references_resolved": refs_resolved,
            "reconstructed_mhtml_path": reconstructed_path,
            "decoded_media_path": decoded_media_path,
            "render_note": render_note,
            "child_asset_urls": child_asset_urls,
            "referenced_by_pages": referenced_by_pages,
            "referenced_by_page_titles": referenced_by_page_titles,
            "raw_ui_path": entry["_ui_path"],
            "replay_index": replay_index if (is_html and reconstructed_path) else None,
        })
    return out
