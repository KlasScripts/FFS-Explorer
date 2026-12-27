"""embedded_media_scan.py — generic, schema-agnostic sweep for image/video
content embedded inside SQLite BLOB cells and plist NSData values, across
an entire archive.

Added 2026-09-22, per direct request: "one of the main things examiners
are looking for is media files that have illegal content ... some of them
are embedded such as in bplist and plist and blobs in sql db." Designed
collaboratively across several conversations before any code was written
— see CLAUDE.md's own writeup for the full design history (candidate
scoping vs. the existing header-scan tiers, live-vs-deleted recovery via
sqlite_carve.py's already-existing carving primitives, the HTTP-response-
wrapped-body case, and the real overflow-page limitation this module's
own docstrings below state plainly rather than gloss over).

Qt-free (same reasoning as app_intelligence.py: usable from a background
thread, and from the MCP server, with no Qt dependency).

── Why this is schema-agnostic, not per-table like sqlite_carve's own
`recoverable_tables` convention ────────────────────────────────────────

Every OTHER carving/recovery feature in this project (the per-app
deleted-records reports, record_source) is built around a PARSER that already knows which table
and columns matter for one specific app. This feature's whole point is
the opposite: find media in databases and plists this project has NO
parser for at all. SQLite's own on-disk record format is genuinely
self-describing per FIELD (each field's serial type encodes its own
type and byte length — see sqlite_carve.decode_value), so a BLOB-typed
field can be identified and extracted without ever knowing which table
or column it came from. This module leans on that directly rather than
requiring a declared schema.

── Live vs. deleted recovery, and a real, disclosed v1 gap ─────────────

LIVE data is read with a genuine SQL query (`SELECT rowid, * FROM table`,
via artifact_runner.open_db_readonly) rather than any raw page-walking —
SQLite's own engine transparently follows a BLOB's overflow-page chain,
so a full-size photo/video is recovered correctly regardless of how many
pages it spans.

DELETED data (freed pages, in-page freeblocks/gaps, and WAL frame
history) reuses sqlite_carve.py's own already-existing, already-verified
carving primitives (carve_freed_pages, carve_unallocated_region,
decode_leaf_page_cells applied directly to WAL frame images) completely
unmodified. Those primitives were built for recovering ordinary rows,
where a record that doesn't fully decode on-page is correctly treated as
untrustworthy and skipped (see decode_leaf_page_cells's own docstring).
Those paths therefore only recover deleted media small enough to fit in
one page's local payload (roughly page_size - 35 bytes): thumbnails,
stickers, tiny images.

Since 2026-10-23, scan_sqlite_overflow covers the rest: a deleted record
whose payload continued on overflow pages has its chain followed
(sqlite_carve.carve_overflowing_records). A result is "complete" (the
exact original bytes) only if every chain page is still free, nothing
on the leaf page overwrote the record's own bytes or pointer, and the
chain gives exactly the declared length ending in a 0 pointer; otherwise
it is a labelled PARTIAL prefix ("-carved-partial"), or nothing. Ground
truth (real images, real SQLite, known deletes): every complete result
was byte-identical to a deleted original and every partial a true
prefix; recovered = exactly the deleted records whose bytes SQLite had
not since overwritten (4 of 15 in a plain delete test, the rest having
had part of their bytes reused by SQLite's own page reorganising).
"""

import hashlib
import logging
import os
import re
import shutil
import sqlite3
import struct
import tempfile

import sqlite_carve as sc
from artifact_runner import decompress_http_body, open_db_readonly
import header_scan

# Below this, a blob is essentially never a real photo/video — cuts out
# the huge volume of small BLOB-typed bookkeeping values (ids, hashes,
# short protobuf messages) every real database is full of, before ever
# running a magic-byte check against them.
MIN_MEDIA_BYTES = 256

_SQLITE_MAIN_EXTENSIONS = frozenset({'.db', '.sqlite', '.sqlite3', '.db3'})
_SQLITE_SIDECAR_SUFFIXES = ('-wal', '-shm', '-journal')
_PLIST_EXTENSION = '.plist'

# The note on a live database hit read from the main file alone because its
# -wal could not be applied (embedded_media_hits.notes). From 2026-11-17 to
# 2026-11-19 it was the end of the hit's location instead, in brackets;
# db_utils moves it to notes when a case is opened.
WAL_NOT_APPLIED_NOTE = 'main file without its WAL: the WAL could not be applied'

# Reasons a file is not, or not fully, scanned (note_problem).
NOT_READ = 'the file could not be read'
_CACHE_LAYOUT = "the web cache record's layout does not add up"

# The note on a PARTIAL carve (scan_sqlite_overflow); db_utils builds the
# same note from an older row's location.
from db_utils import embedded_media_partial_note as partial_note   # noqa: E402

_MEDIA_MAGIC_KIND = {'Picture': 'image', 'Graphic': 'image', 'Video': 'video'}

_HTTP_STATUS_RE = re.compile(rb'^HTTP/\d\.\d \d{3}')


def scan_logic_version() -> str:
    """Short content hash of this module's own source — the staleness
    key for the generic processing_registry table (db_utils.py,
    capability='embedded_media_scan'), same auto-derived technique
    leveldb_decode_logic_version()/app_intelligence.scan_logic_version()
    already use for the identical problem (a cached "already processed"
    marker silently going stale the moment the underlying scan logic
    improves, with no signal anything's wrong). Never hand-authored, so
    it can't drift from what's actually on disk — the NEXT
    classify_media_blob/scan_sqlite_deleted improvement automatically
    makes every previously-scanned file eligible for reprocessing again,
    rather than needing this bumped by hand and inevitably forgotten
    once."""
    from source_version import source_version
    return source_version(__file__)


# ── candidate discovery (no I/O — mirrors _count_header_candidates' own
#    "count before touching bytes" idiom in ffs-explorer.py) ───────────

def classify_scan_candidate(ui_path: str, header_type_overrides: dict) -> str | None:
    """'sqlite' | 'plist' | None for one file — by extension, or by the
    same header-scan-derived type override the file browser's own Type
    column already uses for an extensionless/mistyped file. A bare
    '-wal'/'-shm'/'-journal' sidecar is deliberately excluded here even
    though _get_file_type's own fallback types it 'Database' too — it
    isn't independently openable, it's handled as part of its own main
    db's scan (see extract_sqlite_with_sidecars).

    Real, disclosed v1 gap: an XML-format (as opposed to binary) plist
    with no '.plist' extension is not covered — header_scan's own magic-
    byte table classifies '<?xml' as 'XML', not 'Property List', and
    telling a genuine XML plist apart from an arbitrary XML file without
    reading its content would cost real I/O this enumeration step is
    meant to avoid. Virtually every real plist on both iOS and Android
    carries the '.plist' extension regardless of format, so this is a
    narrow gap, not a systematic one."""
    name = ui_path.rsplit('/', 1)[-1]
    if name.lower().endswith(_SQLITE_SIDECAR_SUFFIXES):
        return None
    ext = os.path.splitext(name)[1].lower()
    override = header_type_overrides.get(ui_path)
    if ext in _SQLITE_MAIN_EXTENSIONS or override == 'Database':
        return 'sqlite'
    if ext == _PLIST_EXTENSION or override == 'Property List':
        return 'plist'
    return None


# Chromium "Simple Cache" record files: '<16 hex>_0' (e.g. Cache_Data/
# 000e5b778df2e766_0). Chrome and every app embedding a Chromium WebView or
# browser engine use this format (on real Android archives: Chrome, Edge,
# Opera, Brave, DuckDuckGo, Instagram, Imgur, WeChat, ...). The name only
# nominates a candidate; scan_container('cache') then requires the format's
# own magic (chrome_cache.parse_simple_cache_entry) before trusting it.
# '_s' is the sparse file holding range-fetched media (video) for '_0'.
_SIMPLE_CACHE_NAME = re.compile(r'^[0-9a-f]{16}_[0s]$')

_VIDEO_TYPES = {'video/mp4': '.mp4', 'video/webm': '.webm', 'video/mp2t': '.m2ts',
                'video/quicktime': '.mov', 'video/3gpp': '.3gp', 'video/x-matroska': '.mkv'}


def _sparse_video_kind(data: bytes, content_type: str) -> str | None:
    """Extension for rebuilt sparse-cache bytes that are video, else None.
    The record's Content-Type decides first (a response's own declaration);
    otherwise the bytes: anything classify_media_blob calls video, plus WebM
    (EBML) and MPEG-TS (0x47 sync every 188 bytes), which header_scan doesn't
    know. Audio and HLS playlists are not video."""
    ct = (content_type or '').split(';')[0].strip().lower()
    if ct.startswith('video/'):
        return _VIDEO_TYPES.get(ct, '.mp4')
    if ct.startswith(('audio/', 'application/vnd.apple.mpegurl', 'application/x-mpegurl')):
        return None
    got = classify_media_blob(data)
    if got and got[0] == 'video':
        return got[1]
    if data[:4] == b'\x1a\x45\xdf\xa3':
        return '.webm'
    if len(data) > 376 and data[0] == 0x47 and data[188] == 0x47 and data[376] == 0x47:
        return '.m2ts'
    return None


def is_simple_cache_record(ui_path: str) -> bool:
    return bool(_SIMPLE_CACHE_NAME.match(ui_path.rsplit('/', 1)[-1]))


def cache_record_format(ui_path: str) -> str | None:
    """Which web cache format *ui_path* is a record of, by its path:
    'chromium' (Simple Cache, Chrome and every Chromium WebView), 'webkit'
    (WebKit network cache: every iOS browser and in-app web view, A-75) or
    'firefox' (Gecko cache2: Firefox for Android). None for anything else.
    The path only nominates a record; its decoder must accept the bytes."""
    import firefox_cache
    import webkit_cache
    if is_simple_cache_record(ui_path):
        return 'chromium'
    if webkit_cache.is_record_path(ui_path):
        return 'webkit'
    if firefox_cache.is_entry_path(ui_path):
        return 'firefox'
    return None


def is_cache_record(ui_path: str) -> bool:
    return cache_record_format(ui_path) is not None


_WEBKIT_BLOB_LOCATION = re.compile(r'Blobs/([0-9A-F]{40})')


def cache_body_files(record: str, location: str) -> tuple[str, ...]:
    """The archive files that hold nothing but the body a cache hit was
    taken from, so they are not counted a second time as the user's own
    pictures (User Media): a Firefox entry (its body is at the start of the
    file, so the header scan types it as a picture) and a WebKit record's
    -blob file and its byte-identical copy in Blobs/. A Chromium record is
    typed Web Cache by name and needs nothing here."""
    fmt = cache_record_format(record)
    if fmt == 'firefox':
        return (record,)
    if fmt == 'webkit':
        m = _WEBKIT_BLOB_LOCATION.search(location or '')
        if m:
            import webkit_cache
            return webkit_cache.blob_paths(record, m.group(1))
    return ()


def enumerate_cache_records(full_metadata: dict, scan_folders: tuple | None = None,
                            scan_excludes: tuple = ()) -> list[str]:
    """Web cache record candidates (cache_record_format), scoped exactly
    like enumerate_candidates."""
    out = []
    for ui_path in full_metadata:
        if scan_folders is not None and not ui_path.startswith(scan_folders):
            continue
        if scan_folders is not None and scan_excludes and ui_path.startswith(scan_excludes):
            continue
        if is_cache_record(ui_path):
            out.append(ui_path)
    return out


def enumerate_candidates(full_metadata: dict, header_type_overrides: dict,
                         scan_folders: tuple | None = None,
                         scan_excludes: tuple = ()) -> tuple[list[str], list[str]]:
    """(sqlite_ui_paths, plist_ui_paths), both lists, no I/O.

    *scan_folders*, if given, restricts candidates to ui_paths starting
    with one of those prefixes — the SAME app/user-accessible tuple
    ffs-explorer.py's _header_candidate_matches already scopes header-
    scan tiers 1/2 to (FfsAdapter.scan_folders()) — so this scan's own
    "app/user-accessible areas only" choice means exactly what an
    examiner already understands that phrase to mean elsewhere in this
    app. None means everywhere (tier-3-style, unscoped). *scan_excludes*
    (FfsAdapter.scan_excludes()) carves confirmed-noise subfolders back
    out of *scan_folders* — ignored when *scan_folders* is None, since
    an unscoped sweep has no "within scope" notion to carve anything out
    of."""
    sqlite_paths, plist_paths = [], []
    for ui_path in full_metadata:
        if scan_folders is not None and not ui_path.startswith(scan_folders):
            continue
        if scan_folders is not None and scan_excludes and ui_path.startswith(scan_excludes):
            continue
        kind = classify_scan_candidate(ui_path, header_type_overrides)
        if kind == 'sqlite':
            sqlite_paths.append(ui_path)
        elif kind == 'plist':
            plist_paths.append(ui_path)
    return sqlite_paths, plist_paths


# ── media classification ─────────────────────────────────────────────

def _find_header_body_boundary(blob: bytes, max_header: int = 8192) -> int | None:
    window = blob[:max_header]
    idx = window.find(b'\r\n\r\n')
    if idx != -1:
        return idx + 4
    idx = window.find(b'\n\n')
    if idx != -1:
        return idx + 2
    return None


def unwrap_http_response(blob: bytes) -> tuple[bytes, dict[str, str]] | None:
    """If *blob* looks like a raw captured HTTP response (status line,
    then header lines, then a blank line, then the body) — some apps
    cache network responses this way rather than as a clean media file
    — returns (body_bytes, headers_dict); else None.

    Deliberately a NEW, small parser, not a reuse of chrome_cache.py's
    own header parsing: that format is Chromium's own NUL-separated
    HttpResponseHeaders::raw_headers() serialization inside a Simple
    Cache container, a genuinely different on-disk shape from a literal
    HTTP/1.x wire-format response text — only the body DEcompression
    step (Content-Encoding-driven) is actually shared logic, via
    artifact_runner.decompress_http_body."""
    if not _HTTP_STATUS_RE.match(blob[:16]):
        return None
    boundary = _find_header_body_boundary(blob)
    if boundary is None:
        return None
    header_text = blob[:boundary].decode('latin-1', errors='replace')
    lines = header_text.split('\r\n') if '\r\n' in header_text else header_text.split('\n')
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ':' not in line:
            continue
        name, _, value = line.partition(':')
        headers[name.strip().lower()] = value.strip()
    body = blob[boundary:]
    content_encoding = headers.get('content-encoding', '')
    decoded, _err = decompress_http_body(body, content_encoding)
    return (decoded if decoded is not None else body), headers


def _ext_for_media(header: bytes) -> str:
    """A concrete file extension for the extracted output file — a
    presentational detail, not a second copy of the real classification
    decision (which stays in header_scan.classify_magic/IMAGE_FTYP_BRANDS
    throughout)."""
    if header.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if header.startswith((b'GIF87a', b'GIF89a')):
        return '.gif'
    if header.startswith(b'RIFF') and header[8:12] == b'WEBP':
        return '.webp'
    if header.startswith((b'II*\x00', b'MM\x00*')):
        return '.tiff'
    if header[4:8] == b'ftyp':
        if header[8:12] in header_scan.IMAGE_FTYP_BRANDS:
            return '.heic'
        return '.mp4'
    if header.startswith(b'RIFF') and header[8:12] in (b'AVI ', b'AVIX'):
        return '.avi'
    return '.bin'


def classify_media_blob(blob: bytes) -> tuple[str, str, dict | None] | None:
    """(kind, extension, http_headers_or_None) for a candidate bytes
    value that is genuinely recognizable media, or None. Tries raw magic
    bytes first (the common case — most embedded media isn't wrapped in
    anything), then the HTTP-response-unwrap fallback before giving up.

    The MIN_MEDIA_BYTES floor is applied to each CANDIDATE representation
    separately (the raw blob, and — independently — the unwrapped/
    decompressed body), never to an intermediate wrapper length: a real
    photo stored Content-Encoding: gzip could compress to far fewer bytes
    than the photo itself, so gating on the wrapped blob's own raw length
    before attempting to unwrap it would wrongly reject a real hit purely
    because compression made it small. Real, disclosed narrow gap this
    still doesn't close: every caller in this module pre-filters by
    `len(value) < min_size` on the WRAPPER bytes before ever calling this
    function at all (see scan_sqlite_live/scan_sqlite_deleted/
    scan_plist_bytes), for the ordinary and far more common reason of not
    running this check against every tiny bookkeeping blob a real
    database is full of — so a compressed-media-under-MIN_MEDIA_BYTES
    case is still missed end to end. Accepted for v1: real HTTP servers
    essentially never gzip an already-compressed image/video response in
    the first place (there's no benefit to compressing a JPEG/MP4 a
    second time), so this narrows to a genuinely rare real-world shape,
    not the common case this feature exists for."""
    cat = header_scan.classify_magic(blob[:16])
    kind = _MEDIA_MAGIC_KIND.get(cat)
    if kind and len(blob) >= MIN_MEDIA_BYTES:
        return kind, _ext_for_media(blob[:16]), None
    unwrapped = unwrap_http_response(blob)
    if unwrapped is not None:
        body, headers = unwrapped
        cat2 = header_scan.classify_magic(body[:16])
        kind2 = _MEDIA_MAGIC_KIND.get(cat2)
        if kind2 and len(body) >= MIN_MEDIA_BYTES:
            return kind2, _ext_for_media(body[:16]), headers
    return None


# ── extraction (content-addressed, dedupes identical blobs for free) ───

def extract_media_bytes(scan_dir: str, data: bytes, ext: str) -> tuple[str, str]:
    """Writes *data* to scan_dir/<sha256[:2]>/<sha256><ext> (skipping the
    write if that exact content is already there — same idempotent-
    extraction convention as nested_archive.py's own already_extracted
    check). Returns (sha256_hex, local_path). Content-addressed naming
    means the SAME image found via two different routes (e.g. present in
    both a live row and an old WAL frame) is written once, not twice."""
    digest = hashlib.sha256(data).hexdigest()
    sub = os.path.join(scan_dir, digest[:2])
    os.makedirs(sub, exist_ok=True)
    path = os.path.join(sub, digest + ext)
    if not os.path.isfile(path):
        # Written under a temporary name, then renamed: the sweep runs in
        # several processes (scan_job), which can find the same image at
        # once, and a reader must never see a half-written file.
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)
    return digest, path


_MEDIA_EXTS = frozenset(('.jpg', '.jpeg', '.png', '.gif', '.webp', '.heic', '.heif', '.tif', '.tiff',
                         '.bmp', '.avif', '.mp4', '.m4v', '.mov', '.webm', '.avi', '.3gp', '.mkv', '.m2ts'))


def compute_display_name(ui_path: str, source_kind: str, location: str,
                         hit: dict) -> str:
    """The naming scheme confirmed directly with the user, 2026-09-22:
    - SQLite, live:      <dbname>-<column>-<rowid><ext>
    - SQLite, carved/recovered: <dbname>-carved<ext> — deliberately no
      column/rowid (per direct instruction "if carved then just db name
      and carved") since a recovered hit's own rowid/column identity is
      inherently less certain than a live row's.
    - Plist:             the embedded field's own key name (the plist's
      dotted key path's LAST segment — e.g. "photo" from
      "wrapper.nested_container.<nested-bplist>.photo") + <ext>.

    This computes the BASE name only — collision disambiguation across
    a container's own several hits (e.g. two "carved" hits from the same
    db) is the injection step's job (ffs-explorer.py's
    _inject_embedded_media), since only it knows every sibling name at
    once. A literal '/' in any source name (a real column name, or a
    plist key) is replaced with U+2215 (division slash) — the same
    visually-similar substitution already used elsewhere in this project
    (leveldb_viewer.py's own display-name sanitization) so a display name
    is never mistaken for a real nested path."""
    ext = hit.get('ext', '.bin')
    if source_kind == 'cache':
        # The URL's last path segment (query/fragment dropped), with the
        # real media extension appended when the URL doesn't already end in
        # one; the record's own name if the URL has no usable segment.
        from urllib.parse import urlparse, unquote
        url = hit.get('url') or ''
        seg = unquote(urlparse(url).path.rsplit('/', 1)[-1]) if url else ''
        seg = seg.strip() or ui_path.rsplit('/', 1)[-1]
        if os.path.splitext(seg)[1].lower() not in _MEDIA_EXTS:
            seg += ext
        return seg.replace('/', '∕')
    if source_kind == 'plist':
        segment = (location.rsplit('.', 1)[-1] if location else '').strip('<>[]')
        if segment.startswith('unreferenced $objects'):
            segment = 'unreferenced'      # a left-over keyed-archive object (_nska_values)
        elif not segment or segment.startswith('nested-bplist'):
            segment = 'embedded'
        name = f"{segment}{ext}"
    else:
        dbname = ui_path.rsplit('/', 1)[-1] or 'database'
        base = f"{dbname}-{hit['table']}" if hit.get('recovered') and hit.get('table') else dbname
        if hit.get('partial'):
            name = f"{base}-carved-partial{ext}"
        elif hit.get('recovered'):
            name = f"{base}-carved{ext}"
        else:
            # <db>-<table>-<column>-<rowid>: the table is part of the name
            # (owner request, 2026-10-23) because a rowid only means
            # something within its table — e.g. msgstore.db's
            # message_thumbnail rowid IS a message _id, but the legacy
            # message_thumbnails table (same 'thumbnail' column) is keyed by
            # message key, so its rowid matches no message.
            column = hit.get('column') or 'value'
            table = hit.get('table')
            rowid = hit.get('rowid')
            rowid = rowid if rowid is not None else '?'
            name = (f"{dbname}-{table}-{column}-{rowid}{ext}" if table
                    else f"{dbname}-{column}-{rowid}{ext}")
    return name.replace('/', '∕')


def live_sqlite_display_name(ui_path: str, location: str, ext: str) -> str | None:
    """The current name for a live SQLite hit saved under an older naming,
    rebuilt from its saved location ('<table>.<column> (rowid=N)'). None if
    the location isn't that shape."""
    m = re.match(r'^([^.]+)\.(.+) \(rowid=(.*)\)$', location or '')
    if not m:
        return None
    dbname = ui_path.rsplit('/', 1)[-1] or 'database'
    return f"{dbname}-{m.group(1)}-{m.group(2)}-{m.group(3)}{ext}".replace('/', '∕')


# ── SQLite: live content (real SQL query — overflow handled by SQLite
#    itself, so a full-size photo/video is always recovered intact) ────

# SQLite's own names for a failure of this computer (disk full, no memory),
# not of the evidence: the file is scanned again next time.
_PASSING_SQLITE = ('SQLITE_FULL', 'SQLITE_NOMEM')


def note_problem(problems: list | None, what: str, exc: Exception | None = None) -> None:
    """Add "*what* (the error)" to *problems*, the reasons a file was not
    fully scanned (scan_container). A failure of this computer, not of the
    file, is raised again instead: the file must not count as scanned."""
    if isinstance(exc, (OSError, MemoryError)) or str(
            getattr(exc, 'sqlite_errorname', None)) in _PASSING_SQLITE:
        raise exc
    # without the name of the scan's own copy of the database
    said = re.sub(r'^db\.sqlite( \[[^]]*\])?: ', '', str(exc)) or type(exc).__name__
    text = f'{what} ({said})' if exc is not None else what
    if problems is not None and text not in problems:
        problems.append(text)


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _table_rows(conn, table: str, virtual: bool):
    """(column names, cursor of (row label, *values)) for one table, or None
    for a virtual table SQLite has no module for (its content is in tables
    of its own, which are read). The label is the rowid, or the primary key
    of a WITHOUT ROWID table."""
    try:
        info = conn.execute(f'PRAGMA table_info({_quoted(table)})').fetchall()
    except sqlite3.OperationalError:
        if virtual:
            return None
        raise
    cols = [r[1] for r in info]
    if not cols:
        return None
    col_list = ', '.join(map(_quoted, cols))
    try:
        return cols, conn.execute(f'SELECT rowid, {col_list} FROM {_quoted(table)}')
    except sqlite3.OperationalError as exc:
        if virtual:
            return None
        if 'no such column: rowid' not in str(exc):
            raise
    key = [cols.index(r[1]) for r in sorted(info, key=lambda r: r[5]) if r[5]]
    rows = conn.execute(f'SELECT {col_list} FROM {_quoted(table)}')
    return cols, ((_key_label([row[k] for k in key]), *row) for row in rows)


def _key_label(values: list) -> str:
    """A WITHOUT ROWID row's primary key, short enough to name it."""
    parts = [v.hex() if isinstance(v, bytes) else str(v) for v in values]
    return 'key ' + ', '.join(p if len(p) <= 40 else p[:40] + '…' for p in parts)


def scan_sqlite_live(db_path: str, min_size: int = MIN_MEDIA_BYTES,
                     failed: dict | None = None):
    """Yields dicts for every LIVE blob-shaped column value across every
    real table in db_path that classifies as genuine media. One
    `SELECT rowid, *` per table (not one query per column) — pulls every
    column's value into Python and filters by isinstance(bytes) there,
    trading a bit of extra TEXT-column materialization for a single
    full-table pass per table instead of one per column.

    A table that can't be read, or only up to some row, ends there and the
    next is read: *failed* gets {table: the error}. Raises only when the
    list of tables itself can't be read."""
    conn = open_db_readonly(db_path)
    conn.row_factory = None
    # text is not looked at: one badly encoded value must not end the table
    conn.text_factory = lambda b: b.decode('utf-8', errors='replace')
    try:
        tables = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'").fetchall()
        for table, sql in tables:
            virtual = (sql or '').lstrip().upper().startswith('CREATE VIRTUAL')
            try:
                got = _table_rows(conn, table, virtual)
                if got is not None:
                    yield from _live_hits(table, *got, min_size)
            except sqlite3.Error as exc:
                if failed is not None:
                    failed[table] = exc
    finally:
        conn.close()


def _live_hits(table: str, cols: list, rows, min_size: int):
    for row in rows:
        for col, value in zip(cols, row[1:]):
            if not isinstance(value, (bytes, bytearray)) or len(value) < min_size:
                continue
            result = classify_media_blob(bytes(value))
            if result is None:
                continue
            kind, ext, http_headers = result
            yield {
                'table': table, 'column': col, 'rowid': row[0],
                'blob': bytes(value), 'kind': kind, 'ext': ext,
                'http_headers': http_headers,
                'recovered': False, 'recovery_source': 'live',
            }


# ── SQLite: deleted content (freed pages, in-page freeblocks/gaps, and
#    WAL frame history — see the module docstring for the real,
#    disclosed overflow-page limitation this path has) ─────────────────

def _live_leaf_pages(raw: bytes, page_size: int, problems: list | None = None) -> set[int]:
    """Every page number currently part of SOME table's live b-tree —
    needed so carve_unallocated_region knows which pages to check for
    in-page freeblocks/gaps (a partial single-row delete on a page still
    otherwise in active use, as opposed to a WHOLE freed page, which
    carve_freed_pages covers separately). The main file as stored (its own
    page topology) is read in memory, only for sqlite_master's rootpage."""
    leaves: set[int] = set()
    try:
        with sc._readonly_connection(raw) as conn:
            roots = conn.execute(
                "SELECT name, rootpage FROM sqlite_master WHERE type='table' "
                "AND rootpage > 0").fetchall()
    except Exception as exc:
        note_problem(problems, 'deleted records inside live pages not looked for', exc)
        return leaves
    for name, root in roots:
        try:
            leaves.update(sc.walk_table_leaf_pages(raw, page_size, root))
        except Exception as exc:
            note_problem(problems, f'deleted records inside the pages of table {name} '
                                   'not looked for', exc)
    return leaves


def _scan_wal_frames_for_media(wal_bytes: bytes, page_size: int, min_size: int):
    """Generic (schema-agnostic) WAL-history sweep — deliberately NOT
    sqlite_carve.carve_wal_history_for_table, which is scoped to one
    already-known table's own leaf-page set; this checks every frame's
    own page-type byte directly, the same way carve_freed_pages checks a
    freed page's type byte, since decode_leaf_page_cells already works
    identically on a live page, a freed page, or a WAL frame image (see
    its own docstring)."""
    if len(wal_bytes) < 32:
        return
    for frame in sc.iter_wal_frames(wal_bytes, page_size):
        page_no = frame['page']
        image = frame['image']
        header_offset = 100 if page_no == 1 else 0
        if len(image) < header_offset + 8:
            continue
        if image[header_offset] != 0x0D:   # not a table-leaf page image
            continue
        try:
            cells = sc.decode_leaf_page_cells(image, page_no, header_offset)
        except ValueError:
            continue
        for cell in cells:
            for value in cell.get('values', []):
                if not isinstance(value, (bytes, bytearray)) or len(value) < min_size:
                    continue
                result = classify_media_blob(bytes(value))
                if result is None:
                    continue
                kind, ext, http_headers = result
                yield {
                    'rowid': cell.get('rowid'), 'blob': bytes(value),
                    'kind': kind, 'ext': ext, 'http_headers': http_headers,
                    'recovered': True, 'recovery_source': 'wal_frame',
                    'page': page_no, 'wal_frame_offset': frame['frame_offset'],
                }


def scan_sqlite_deleted(raw: bytes, wal_bytes: bytes | None = None,
                        min_size: int = MIN_MEDIA_BYTES, problems: list | None = None):
    """Yields dicts for every deleted/historical blob-shaped record value
    found in freed pages, in-page freeblocks/gaps, or (if *wal_bytes* is
    given) WAL frame history, that classifies as genuine media. See the
    module docstring for the real overflow-page gap this has today."""
    try:
        header = sc.parse_db_header(raw)
    except ValueError:
        return
    page_size = header['page_size']

    candidates = []
    try:
        candidates.extend(sc.carve_freed_pages(raw, page_size, header))
    except Exception as exc:
        note_problem(problems, 'freed pages not looked through', exc)
    live_leaves = _live_leaf_pages(raw, page_size, problems)
    if live_leaves:
        try:
            candidates.extend(sc.carve_unallocated_region(
                raw, page_size, list(live_leaves)))
        except Exception as exc:
            note_problem(problems, 'free space inside live pages not looked through', exc)

    for cell in candidates:
        for value in cell.get('values', []):
            if not isinstance(value, (bytes, bytearray)) or len(value) < min_size:
                continue
            result = classify_media_blob(bytes(value))
            if result is None:
                continue
            kind, ext, http_headers = result
            yield {
                'rowid': cell.get('rowid'), 'blob': bytes(value),
                'kind': kind, 'ext': ext, 'http_headers': http_headers,
                'recovered': True,
                'recovery_source': cell.get('source', 'freed_page'),
                'page': cell.get('page'),
            }

    if wal_bytes:
        yield from _scan_wal_frames_for_media(wal_bytes, page_size, min_size)


def scan_sqlite_overflow(raw: bytes, wal_bytes: bytes | None = None,
                         min_size: int = MIN_MEDIA_BYTES, known: list | None = None):
    """Deleted media too big for one page: the record's overflow chain is
    followed (sqlite_carve.carve_overflowing_records, which checks every
    chain page is still free and nothing on the page overwrote the record).
    - complete: the exact original bytes ('recovery_source' ends
      'overflow chain');
    - partial: a true prefix, cut where the record's bytes were overwritten
      or its chain reached a reused page; flagged 'partial', named
      '-carved-partial', kept only if it still starts as media.
    Media identical to (or, for a partial, a prefix of) *known* live media
    or an earlier result is skipped: e.g. WAL history repeats live rows."""
    known = list(known or [])
    seen = {hashlib.sha256(b).digest() for b in known}
    partials = []
    for rec in sc.carve_overflowing_records(raw, wal_bytes, min_blob=min_size):
        for _col, blob, size in sc.blob_columns(rec['payload'], min_size):
            complete = rec['status'] == 'complete' and len(blob) == size
            if len(blob) < min_size:
                continue
            got = classify_media_blob(blob)
            if got is None:
                continue
            kind, ext, http_headers = got
            if complete:
                digest = hashlib.sha256(blob).digest()
                if digest in seen:
                    continue
                seen.add(digest)
                known.append(blob)
                source = f"{rec['source']}, overflow chain"
            else:
                partials.append((rec, blob, size, kind, ext, http_headers))
                continue
            yield {'rowid': rec['rowid'], 'blob': blob, 'kind': kind, 'ext': ext,
                   'http_headers': http_headers, 'recovered': True,
                   'recovery_source': source, 'page': rec['page']}
    kept: list[bytes] = []
    for rec, blob, size, kind, ext, http_headers in sorted(partials, key=lambda p: -len(p[1])):
        if any(k.startswith(blob) for k in known + kept):
            continue                  # a copy of media already found whole (or longer)
        kept.append(blob)
        yield {'rowid': rec['rowid'], 'blob': blob, 'kind': kind, 'ext': ext,
               'http_headers': http_headers, 'recovered': True, 'partial': True,
               'recovery_source': (f"{rec['source']}, overflow chain, PARTIAL "
                                   f"{len(blob):,} of {size:,} bytes: {rec['status']}"),
               # the location names where it was found, like a complete
               # carve's; how much survives is its note (2026-11-19; before,
               # the location ended in the PARTIAL text, as recovery_source
               # still does)
               'location_source': f"{rec['source']}, overflow chain",
               'notes': partial_note(f"{len(blob):,}", f"{size:,}", rec['status']),
               'page': rec['page']}


# ── plist: recursive NSData walk, including a nested embedded bplist
#    (a real case — see leveldb_viewer.py's own confirmed example of an
#    NSData field that is itself a second, embedded bplist) ────────────

# How many plists inside plists (a bplist stored as data in another) are
# followed; past that the inner bytes are classified as they are.
_MAX_NESTED_PLISTS = 8


def _parse_plist(raw: bytes):
    """The plist's top object, or None: plistlib, then the tolerant reader
    for a binary plist one bad CFDate makes plistlib reject (A-42), the
    same two steps as artifact_runner.decode_plist_blob."""
    import plistlib
    try:
        return plistlib.loads(raw)
    except Exception:
        from artifact_runner import _read_binary_plist_tolerantly
        return _read_binary_plist_tolerantly(raw)


def _plist_values(raw: bytes, prefix: tuple = (), _nest: int = 0):
    """(path, bytes, notes) for every data value in a plist file or blob,
    or None if *raw* is not a plist; *notes* is a list of short facts for
    the hit's Notes (embedded_media_hits.notes). A keyed archive is walked over its object
    table (_nska_values), a plain plist as the tree it is (_tree_values)."""
    top = _parse_plist(raw)
    if top is None:
        return None
    if isinstance(top, dict) and top.get('$archiver') == 'NSKeyedArchiver':
        return _nska_values(top, prefix, _nest)
    return _tree_values(top, prefix, _nest)


def _leaf_values(b: bytes, path: tuple, nest: int, notes: list = ()):
    """A data value: the values inside it when it is itself a binary plist
    (labelled '<nested-bplist>'; the outer value's notes go first, said of
    the plist holding it), else the bytes themselves."""
    if b.startswith(b'bplist00') and nest < _MAX_NESTED_PLISTS:
        inner = _plist_values(b, path + ('<nested-bplist>',), nest + 1)
        if inner is not None:
            outer = [f'the plist holding it is {n}' for n in notes]
            for ipath, value, inotes in inner:
                yield ipath, value, outer + inotes
            return
    yield path, b, list(notes)


def _tree_values(obj, prefix: tuple, nest: int):
    """(path, bytes) for every data value in a decoded plain plist, keys
    and [i] indexes as the path. The whole tree, however deep (until
    2026-11-19 the walk stopped 8 levels down). A plain plist holds no
    shared values, so no notes."""
    stack = [(obj, prefix)]
    while stack:
        o, path = stack.pop()
        if isinstance(o, (bytes, bytearray)):
            yield from _leaf_values(bytes(o), path, nest)
        elif isinstance(o, dict):
            stack.extend(reversed([(v, path + (str(k),)) for k, v in o.items()]))
        elif isinstance(o, (list, tuple)):
            stack.extend(reversed([(v, path + (f'[{i}]',)) for i, v in enumerate(o)]))


def _nska_values(top: dict, prefix: tuple, nest: int):
    """(path, bytes) for every data value in a keyed archive
    (NSKeyedArchiver), each object visited once, without expanding the
    object graph.

    Expanding it (nska_deserialize, as reports do) copies a shared object
    into every place that references it, so the work can grow without
    bound: IOS17 2026-11-19, a 110 KB archive took 5.7 s (9.6 million
    library calls), and 46 plists took 30 s of the sweep's 34 s on plists.
    Media needs only the bytes, and each sits once in $objects.

    Labels are the path the expanded tree gives the object's first
    appearance, by nska_deserialize's own rules: a depth-first walk in key
    order, NSDictionary by its keys, NSArray/NSSet as [i], any other object
    by its fields except $class (so NSMutableData ends in .NS.data), and
    the $top names as nska_deserialize sets them out. An object held in
    several places is one hit, at its first place (the expanded tree gave
    one per place), with a note of how many other references point to it:
    object fields or array slots, each counted once (where the objects
    above it are shared too, the expanded tree shows it in more places
    than that). Objects nothing in $top reaches (left over in the
    table) are walked after, labelled '<unreferenced $objects[N]>';
    expanding never showed them, so their media was not found before
    2026-11-19."""
    from plistlib import UID
    objects = top.get('$objects')
    if not isinstance(objects, list):
        return
    n = len(objects)
    visited = set()
    refs: dict = {}        # object index -> references to it seen
    found = []             # (owner object index or None, path, bytes)

    def classname(o):
        c = o.get('$class')
        if isinstance(c, UID) and 0 <= c.data < n and isinstance(objects[c.data], dict):
            return objects[c.data].get('$classname')
        return None

    def resolved(v):
        """A UID's target, as nska_deserialize turns it into a key."""
        while isinstance(v, UID):
            if not 0 <= v.data < n:
                return None
            v = objects[v.data]
        if isinstance(v, dict) and classname(v) in ('NSString', 'NSMutableString') and 'NS.string' in v:
            return v['NS.string']
        return None if v == '$null' else v

    def children(o, path):
        """(value, path) pairs of one object or inline value, in order."""
        if isinstance(o, dict):
            cn = classname(o)
            keys, vals = o.get('NS.keys'), o.get('NS.objects')
            if (cn in ('NSDictionary', 'NSMutableDictionary') and isinstance(keys, list)
                    and isinstance(vals, list) and len(keys) == len(vals)):
                out, seen = [], set()
                for k, v in zip(keys, vals):
                    k = resolved(k)
                    try:
                        if k in seen:      # nska_deserialize keeps the first
                            continue
                        seen.add(k)
                    except TypeError:      # an unhashable key: nska_deserialize drops it
                        continue
                    out.append((v, path + (str(k),)))
                return out
            if cn in ('NSArray', 'NSMutableArray', 'NSSet', 'NSMutableSet') and isinstance(vals, list):
                return [(v, path + (f'[{i}]',)) for i, v in enumerate(vals)]
            if cn in ('NSString', 'NSMutableString', 'NSDate', 'NSUUID'):
                return []
            return [(v, path + (str(k),)) for k, v in o.items() if k != '$class']
        if isinstance(o, list):
            return [(v, path + (f'[{i}]',)) for i, v in enumerate(o)]
        return []

    def walk(start, path):
        stack = [(start, path, None)]
        while stack:
            o, p, owner = stack.pop()
            if isinstance(o, UID):
                if not 0 <= o.data < n:
                    continue
                refs[o.data] = refs.get(o.data, 0) + 1
                if o.data in visited:
                    continue
                visited.add(o.data)
                owner = o.data
                o = objects[o.data]
            if isinstance(o, (bytes, bytearray)):
                found.append((owner, p, bytes(o)))
            else:
                stack.extend(reversed([(v, cp, owner) for v, cp in children(o, p)]))

    roots = top.get('$top')
    names = list(roots) if isinstance(roots, dict) else []
    for i, name in enumerate(names):
        root = roots[name]
        target = resolved(root) if isinstance(root, UID) else root
        p = prefix + ((f'[{i}]',) if len(names) > 1 else ())
        # nska_deserialize names a dict or list root only when it isn't 'root'
        # (and always names any other value)
        if not (isinstance(target, (dict, list)) and str(name).lower() == 'root'):
            p += (str(name),)
        walk(root, p)
    for i in range(1, n):          # $objects[0] is '$null'
        if i not in visited:
            walk(UID(i), prefix + (f'<unreferenced $objects[{i}]>',))
            refs[i] -= 1           # the walk's own start is not a reference
    for owner, p, value in found:
        # the value's own object, or the object holding it inline (NSData's
        # NS.data): shared when more than one reference points to it
        others = refs.get(owner, 0) - 1 if owner is not None else 0
        notes = ([f'also referenced in {others} other place{"s" if others > 1 else ""} '
                  'in this plist'] if others > 0 else [])
        yield from _leaf_values(value, p, nest, notes)


def scan_plist_bytes(raw: bytes, min_size: int = MIN_MEDIA_BYTES, label: str = ''):
    """Yields dicts for every NSData-shaped value in *raw* (a whole
    plist FILE's bytes, binary or XML) that classifies as genuine media."""
    yield from _plist_hits(_plist_values(raw) or (), min_size)


def _plist_hits(values, min_size: int = MIN_MEDIA_BYTES):
    for path, value, notes in values:
        if len(value) < min_size:
            continue
        result = classify_media_blob(value)
        if result is None:
            continue
        kind, ext, http_headers = result
        yield {
            'plist_path': '.'.join(path), 'blob': value,
            'kind': kind, 'ext': ext, 'http_headers': http_headers,
            'recovered': False, 'recovery_source': 'plist',
            'notes': '; '.join(notes),
        }


# Strongest first: which of several records holding the same image is listed.
_METHOD_RANK = {m: i for i, m in enumerate((
    'checkpoint_deleted', 'checkpoint_older', 'wal_frame', 'unfinished_write',
    'unfinished_delete', 'freeblock', 'page_gap', 'overflow', 'journal', 'freed_page',
    'header_rebuilt', 'header_signature', 'header_schema'))}


def scan_sqlite_recovered(raw: bytes, wal_bytes: bytes | None = None,
                          journal_bytes: bytes | None = None, known: list | None = None,
                          min_size: int = MIN_MEDIA_BYTES, copies_of_known: dict | None = None,
                          keep_tables: list | None = None, problems: list | None = None):
    """Deleted and older media of a database through sqlite_recovery, the
    way reports call it (committed view, checkpoint view, -wal, -journal),
    every table: a list of hit dicts, or None when SQLite cannot open the
    database (the caller then carves its bytes directly).

    One hit per image: an image held by several records (the same row in
    several WAL frames, or a freed page matched to every table of its
    width) is listed once, at its strongest record (table certain first,
    then whole before cut off, then method), its location naming that
    record and its notes saying how sure that is and how many other
    records hold it. Media equal to live media (*known*) is left out, as is
    a cut-off image that is the start of one found whole; *copies_of_known*,
    if given, is filled with {sha256 hex: records holding it} for those, so
    the live hit can say so. Every table's records are carved exactly as
    the Database tab carves them (sqlite_recovery.recovery_files +
    records_for_files) and, if *keep_tables* is a list, appended to it as
    (table, records, notes, ncols) for casecache.db, so the tab shows them
    without carving again. A table that can't be carved is named in
    *problems* and the others go on."""
    import sqlite_reader
    import sqlite_recovery as rv
    try:
        sc.parse_db_header(raw)
    except ValueError:
        return None                    # not a database SQLite can open
    known = list(known or [])
    tmp = tempfile.mkdtemp(prefix='ffs_emr_')
    try:
        try:
            prepared = rv.recovery_files(raw, wal_bytes, journal_bytes, tmp)
        except (sqlite3.Error, ValueError) as exc:
            note_problem(problems, 'deleted records looked for byte by byte only', exc)
            prepared = None
        if prepared is None:
            return None
        files, tables = prepared
        conn = open_db_readonly(files['db'])        # the committed view's copy, for column names
        try:
            found: dict = {}            # sha256 -> [(rank, table, column, record, blob)]
            for table in tables:
                try:
                    recs, rnotes, ncols = rv.records_for_files(files, table)
                except Exception as exc:
                    note_problem(problems, f'deleted records of table {table} not recovered', exc)
                    continue
                if keep_tables is not None:
                    keep_tables.append((table, recs, rnotes, ncols))
                cols = sc.record_column_names(conn, table) if recs else []
                for r in recs:
                    for i, v in enumerate(r['values']):
                        if not isinstance(v, (bytes, bytearray)) or len(v) < min_size:
                            continue
                        got = classify_media_blob(bytes(v))
                        if got is None:
                            continue
                        blob = bytes(v)
                        cut = bool(r.get('truncated')) or (r.get('overflow_status') not in (None, 'complete'))
                        rank = (0 if r.get('table_certain') else 1, 1 if cut else 0,
                                _METHOD_RANK.get(r['method'], 99))
                        col = cols[i] if i < len(cols) else f'column{i + 1}'
                        found.setdefault(hashlib.sha256(blob).digest(), []).append(
                            (rank, table, col, r, blob, got, cut))
        finally:
            conn.close()
            rv._CHILD_FILES.pop(files['key'], None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    known_sha = {hashlib.sha256(b).digest() for b in known}
    whole = known + [c[0][4] for c in found.values() if not min(c, key=lambda x: x[0])[6]]
    out = []
    for sha, cands in found.items():
        if sha in known_sha:
            if copies_of_known is not None:
                copies_of_known[sha.hex()] = len(cands)
            continue
        rank, table, col, r, blob, (kind, ext, http_headers), cut = min(cands, key=lambda x: x[0])
        if cut and any(len(w) > len(blob) and w.startswith(blob) for w in whole):
            continue
        rid = r.get('rowid')
        where = f"{r.get('file') or 'main'} offset {r['offset']}" if r.get('offset') is not None else (r.get('file') or 'main')
        frame = f", WAL frame {r['frame_index']}" if r.get('frame_index') is not None else ''
        location = (f"{table}.{col} (rowid={rid if rid is not None else '?'}; {r['method']}; "
                    f"{where}; page {r.get('page')}{frame})")
        notes = [n for n in [rv.describe(r)] if n]
        if cut:
            notes.append(f"cut off: {len(blob):,} bytes of the image survive"
                         + (f" ({r['overflow_status']})" if r.get('overflow_status') not in (None, 'complete') else ''))
        if len(cands) > 1:
            n_other = len(cands) - 1
            notes.append(f"also in {n_other} other record{'s' if n_other > 1 else ''} of this database")
        out.append({'rowid': rid, 'blob': blob, 'kind': kind, 'ext': ext, 'http_headers': http_headers,
                    'recovered': True, 'partial': cut, 'table': table, 'column': col,
                    'recovery_source': r['method'], 'page': r.get('page'),
                    'location': location, 'notes': '; '.join(notes)})
    return out


# ── manual, single-file entry point ("Search for Embedded Media" ──────
#    context-menu action) plus the shared per-container orchestration
#    both that and the bulk EmbeddedMediaScanWorker use ──────────────

def classify_container_type(raw: bytes) -> str | None:
    """'sqlite' | 'plist' | 'cache' | None, from the file's OWN real magic bytes —
    ignoring any pre-existing extension/Type label entirely. Added
    2026-09-23 for the manual, single-file "Search for Embedded Media"
    context-menu action (ffs-explorer.py), which deliberately re-checks
    the real header even for a file already confidently typed some other
    way — "just in case wrong ext" was the direct request.

    A real, closed gap versus classify_scan_candidate's own BULK
    enumeration (see that function's own docstring for why it's scoped
    the way it is): a bulk scan deliberately avoids reading file content
    at all for cost reasons (checking thousands of candidates cheaply),
    so it only ever recognizes a binary plist via a header-scan override
    (bplist00 magic) or the '.plist' extension — genuinely missing a real
    XML-format plist with no '.plist' extension. This function reads the
    real bytes already in hand for the ONE file a manual check is run
    against, so it can also recognize a genuine XML plist directly (a
    real '<?xml' declaration followed by a real '<plist' element, not
    just any XML file) — the third of the three real container types
    this feature looks for, alongside SQLite and binary plist."""
    if raw[:16] == b'SQLite format 3\x00':
        return 'sqlite'
    if raw[:6] == b'bplist':
        return 'plist'
    head = raw[:512].lstrip()
    if head[:5] == b'<?xml' and b'<plist' in head:
        return 'plist'
    # A Chromium Simple Cache record or sparse file (any app, any name):
    # its own magic number (2026-10-23 — the manual action used to turn
    # web cache records away as unsupported).
    import chrome_cache
    if chrome_cache.looks_like_record(raw):
        return 'cache'
    return None


def _build_hit_row(ui_path: str, source_kind: str, location: str,
                   scan_dir: str, hit: dict, scan_scope: str) -> dict:
    """One embedded_media_hits row dict, ready for db_utils.
    save_embedded_media_hits — shared by scan_container below and (until
    2026-09-23) duplicated inline in EmbeddedMediaScanWorker._build_row."""
    sha, path = extract_media_bytes(scan_dir, hit['blob'], hit['ext'])
    headers = hit.get('http_headers') or {}
    return {
        'source_ui_path': ui_path,
        'source_kind': source_kind,
        'location': location,
        'display_name': compute_display_name(ui_path, source_kind, location, hit),
        'media_kind': hit['kind'],
        'extracted_path': path,
        'sha256': sha,
        'byte_length': len(hit['blob']),
        'recovered': int(bool(hit.get('recovered'))),
        'recovery_source': hit.get('recovery_source'),
        'http_wrapped': int(bool(hit.get('http_headers'))),
        'content_type_hint': headers.get('content-type'),
        'scan_scope': scan_scope,
        'notes': hit.get('notes') or None,
    }


# ── one candidate per worker process (EmbeddedMediaScanWorker) ─────────
#
# The sweep is Python work on bytes already in memory (on IOS17's six
# largest databases: reading 0.3 s, scanning 16 s), so threads don't help
# (GIL: 8 threads 17.7 s against 16.0 s for one) but processes do (4
# processes 8.8 s, start-up included). Each job names where its bytes are
# and the worker process reads them itself, so nothing large crosses
# between processes.

_proc_handles: dict = {}


def read_source(source) -> bytes | None:
    """Bytes for one source: ('zip', zip_path, data_offset, size) for a
    stored entry of the main archive (direct seek; FFS archives are never
    compressed), ('nested', stored_path, entry_path) for a file unpacked
    from a nested archive (zip_reader.read_nested_entry). None if absent
    or unreadable. A process keeps one handle per archive."""
    if source is None:
        return None
    try:
        if source[0] == 'zip':
            _, path, offset, size = source
            fh = _proc_handles.get(path)
            if fh is None or fh.closed:
                fh = _proc_handles[path] = open(path, 'rb')
            fh.seek(offset)
            data = fh.read(size)
            return data if len(data) == size else None
        if source[0] == 'nested':
            from zip_reader import read_nested_entry
            return read_nested_entry(source[1], source[2])
    except OSError:
        return None
    return None


def scan_job(job: tuple) -> tuple[str, list | None, list | None, list]:
    """Scan one candidate; the entry point for a worker process.

    *job*: (kind, ui_path, scan_dir, scan_scope, main, wal, partner[,
    journal]), each source a read_source() source or None. Returns (ui_path,
    rows, kept, problems); rows is None when the file couldn't be read or
    this computer failed (disk full, no memory), so the caller doesn't
    record it as done and the next run retries it; kept is a database's
    carved tables for casecache.db, already encoded here
    (sqlite_recovery.encode_many: cache_put_encoded items), or None;
    problems says why the file is not, or not fully, scanned.
    Encoded in the worker so the window's process never runs the JSON
    encoding (one long C call holding Python's lock)."""
    kind, ui_path, scan_dir, scan_scope, main, wal, partner = job[:7]
    journal = job[7] if len(job) > 7 else None
    problems: list[str] = []
    raw = read_source(main)
    if raw is None:
        return ui_path, None, None, [NOT_READ]
    beside = {}
    for what, source in (('-wal', wal), ('-journal', journal), ('partner', partner)):
        beside[what] = read_source(source)
        if source is not None and beside[what] is None:
            note_problem(problems, f'its {what} file could not be read')
    keep: list = []
    kept = None
    try:
        rows = scan_container(kind, ui_path, raw, scan_dir, scan_scope, wal_bytes=beside['-wal'],
                              partner_bytes=beside['partner'], journal_bytes=beside['-journal'],
                              keep_tables=keep if kind == 'sqlite' else None, problems=problems)
        if keep:
            import sqlite_recovery
            db_key = sqlite_recovery.db_cache_key(ui_path, raw, beside['-wal'], beside['-journal'])
            kept = sqlite_recovery.encode_many(
                [(db_key, t, recs, notes, ncols) for t, recs, notes, ncols in keep]) or None
    except (sqlite3.Error, OSError, MemoryError) as exc:      # note_problem raised it
        return ui_path, None, None, [f'scanning stopped ({str(exc) or type(exc).__name__})']
    return ui_path, rows, kept, problems


def scan_container(kind: str, ui_path: str, raw: bytes, scan_dir: str,
                   scan_scope: str, wal_bytes: bytes | None = None,
                   partner_bytes: bytes | None = None,
                   journal_bytes: bytes | None = None,
                   keep_tables: list | None = None,
                   problems: list | None = None) -> list[dict]:
    """Scan one already-classified container's raw bytes for embedded
    media and return ready-to-save embedded_media_hits row dicts, for the
    sweep and the single-file "Search for Embedded Media".

    *kind* is 'sqlite', 'plist' or 'cache' (from classify_scan_candidate's
    bulk, extension/override-based check, or classify_container_type's
    real-header check above — this function only cares which one was
    decided, not how). *problems*, a list, gets the reason for everything
    that could not be looked at; what was found before and after it is
    still returned. OSError, MemoryError and SQLite's own out-of-space
    errors are raised (note_problem): the scan is to be repeated."""
    if not raw:
        problems = None               # an empty file: nothing in it to miss
    scan = {'sqlite': _scan_sqlite, 'plist': _scan_plist}.get(kind, _scan_cache)
    rows: list[dict] = []
    try:
        scan(rows, problems, ui_path, raw, scan_dir, scan_scope, wal_bytes=wal_bytes,
             partner_bytes=partner_bytes, journal_bytes=journal_bytes, keep_tables=keep_tables)
    except Exception as exc:
        note_problem(problems, 'the scan ended early', exc)
    return _unique_rows(rows)


def _scan_plist(rows: list, problems, ui_path: str, raw: bytes, scan_dir: str,
                scan_scope: str, **_beside) -> None:
    values = _plist_values(raw)
    if values is None:
        note_problem(problems, 'not readable as a property list')
        return
    for hit in _plist_hits(values):
        rows.append(_build_hit_row(ui_path, 'plist', hit['plist_path'], scan_dir, hit, scan_scope))


def _scan_cache(rows: list, problems, ui_path: str, raw: bytes, scan_dir: str,
                scan_scope: str, partner_bytes=None, **_beside) -> None:
    """A web cache record: its body is the cached HTTP response, so at most
    one hit, carrying the URL for the child's "Source URL" column."""
    if cache_record_format(ui_path) in ('webkit', 'firefox'):
        rows += _scan_webkit_or_firefox(ui_path, raw, scan_dir, scan_scope, partner_bytes, problems)
        return
    # a Chromium Simple Cache record (any app)
    import chrome_cache
    if chrome_cache.is_sparse(raw):
        # '<hash>_s': media fetched in byte ranges, rebuilt at its real
        # offsets. *partner_bytes* is the matching '<hash>_0' record,
        # whose headers carry the Content-Type.
        rec = chrome_cache.parse_sparse_entry(raw)
        data = rec.get('data') if rec else None
        partner = chrome_cache.parse_simple_cache_entry(partner_bytes) if partner_bytes else None
        content_type = (partner or {}).get('content_type') or ''
        ext = _sparse_video_kind(data, content_type) if data else None
        got = ('video', ext) if ext else None
        body, headers, where = data, {'content-type': content_type}, 'sparse ranges'
    else:
        rec = chrome_cache.parse_simple_cache_entry(raw)
        body = rec.get('body') if rec else None
        got = classify_media_blob(body) if body else None
        headers, where = dict((rec or {}).get('headers') or {}), 'body'
        if rec and rec.get('content_type'):
            headers.setdefault('content-type', rec['content_type'])
    if rec is None:
        note_problem(problems, 'not readable as a web cache record')
    if got is None:
        return
    hit = {'blob': body, 'kind': got[0], 'ext': got[1], 'http_headers': headers, 'url': rec.get('url')}
    row = _build_hit_row(ui_path, 'cache', where, scan_dir, hit, scan_scope)
    row['source_url'] = rec.get('url')
    rows.append(row)


def _live_sqlite_hits(raw: bytes, wal_bytes: bytes | None, problems) -> list[dict]:
    """The live media of a database, as the app reads it: the committed view
    (sqlite_reader: the -wal applied). SQLite needs a real file for that, to
    follow a BLOB's overflow chain.

    What can't be read with the WAL applied, the whole database or single
    tables, is read again from the main file alone, the checkpoint view, and
    each hit only that gives says so in its notes: its media are real bytes
    in the file but may since have been changed or deleted by the WAL."""
    import sqlite_reader
    tmp_dir = tempfile.mkdtemp(prefix='ffs_em_')
    try:
        st = sqlite_reader.stage('db.sqlite', raw, wal=wal_bytes, parent=tmp_dir)
        failed: dict = {}
        whole = None
        live: list[dict] = []
        try:
            live = list(scan_sqlite_live(st.path, failed=failed))
        except sqlite3.Error as exc:
            whole = exc
        if st.has_wal and (whole is not None or failed):
            for name in (st.path + '-wal', st.path + '-shm'):
                if os.path.exists(name):
                    os.unlink(name)
            seen = {(h['table'], h['column'], h['rowid'], h['blob']) for h in live}
            try:
                for hit in scan_sqlite_live(st.path):
                    if (whole is not None or hit['table'] in failed) and (
                            hit['table'], hit['column'], hit['rowid'], hit['blob']) not in seen:
                        hit['notes'] = WAL_NOT_APPLIED_NOTE
                        live.append(hit)
            except sqlite3.Error:
                pass                      # said below, with the first error
        if whole is not None:
            note_problem(problems, 'its live rows were read without the WAL, or not at all'
                         if st.has_wal else 'its live rows could not be read', whole)
        for table, exc in failed.items():
            note_problem(problems, f'table {table} not fully read', exc)
        return live
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _scan_sqlite(rows: list, problems, ui_path: str, raw: bytes, scan_dir: str, scan_scope: str,
                 wal_bytes=None, journal_bytes=None, keep_tables=None, **_beside) -> None:
    if raw[:16] != b'SQLite format 3\x00':
        note_problem(problems, 'not a SQLite database, or an encrypted one')
    live = _live_sqlite_hits(raw, wal_bytes, problems if raw[:16] == b'SQLite format 3\x00' else None)
    for hit in live:
        location = (f"{hit['table']}.{hit['column']} ({hit['rowid']})" if isinstance(hit['rowid'], str)
                    else f"{hit['table']}.{hit['column']} (rowid={hit['rowid']})")
        rows.append(_build_hit_row(ui_path, 'sqlite', location, scan_dir, hit, scan_scope))
    seen_blobs = [hit['blob'] for hit in live]      # to skip recovered copies of it

    # Deleted and older media: the carver reports and the Database tab use
    # (sqlite_recovery, every table), so a carved image has the same table,
    # method and file offset everywhere (2026-11-19; before, the sweep had
    # its own carving and said only 'rowid=N (page N, method)'). Only for a
    # database SQLite cannot open does the byte-level carving below run.
    copies: dict = {}
    carved = scan_sqlite_recovered(raw, wal_bytes, journal_bytes, seen_blobs,
                                   copies_of_known=copies, keep_tables=keep_tables,
                                   problems=problems)
    for row in rows:
        # a live image also in deleted or older records: one hit, noted
        n = copies.get(row['sha256'])
        if n:
            note = (f"also in {n} deleted or older record{'s' if n > 1 else ''} "
                    "of this database")
            row['notes'] = f"{row['notes']}; {note}" if row.get('notes') else note
    if carved is not None:
        for hit in carved:
            rows.append(_build_hit_row(ui_path, 'sqlite', hit['location'], scan_dir, hit, scan_scope))
        return
    for what, scan in (
            ('deleted records not looked for',
             lambda: scan_sqlite_deleted(raw, wal_bytes=wal_bytes, problems=problems)),
            ('deleted media larger than a page not looked for',
             lambda: scan_sqlite_overflow(raw, wal_bytes=wal_bytes, known=seen_blobs))):
        try:
            for hit in scan():
                location = (f"rowid={hit.get('rowid')} (page {hit.get('page')}, "
                            f"{hit.get('location_source') or hit.get('recovery_source')})")
                rows.append(_build_hit_row(ui_path, 'sqlite', location, scan_dir, hit, scan_scope))
        except Exception as exc:
            note_problem(problems, what, exc)


def _scan_webkit_or_firefox(ui_path: str, raw: bytes, scan_dir: str, scan_scope: str,
                            partner_bytes: bytes | None, problems: list | None = None) -> list[dict]:
    """One WebKit record (*partner_bytes*: its -blob file, when the body is
    not inline) or one Firefox cache2 entry: at most one hit, its body, with
    the URL for the child's "Source URL" column. A record whose layout does
    not add up is left alone (no hit, a problem), never decoded on a guess. The
    format's own times go in the hit's notes; the child's time columns are
    the record file's (A-75)."""
    fmt = cache_record_format(ui_path)
    if fmt == 'webkit':
        import webkit_cache
        try:
            rec = webkit_cache.parse_record(raw, partner_bytes)
        except (webkit_cache.RecordError, struct.error) as exc:
            note_problem(problems, 'not readable as a web cache record', exc)
            return []
        if not rec['consistent'] or not rec['body']:
            if not rec['body_inline'] and partner_bytes is None:
                note_problem(problems, 'its content is in a -blob file that is not there')
            elif not rec['consistent']:
                note_problem(problems, _CACHE_LAYOUT)
            return []
        body, url = rec['body'], rec['url']
        location = ('body' if rec['body_inline']
                    else f"body in -blob (Blobs/{rec['body_hash'].upper()})")
        headers = {'content-type': rec['mime']} if rec['mime'] else {}
        notes = []
        if rec['time']:
            notes.append(f"stored by WebKit {rec['time'].strftime('%Y-%m-%d %H:%M:%S')} UTC")
        if rec['partition']:
            notes.append(f"loaded under site {rec['partition']}")
    else:
        import firefox_cache
        try:
            rec = firefox_cache.parse_entry(raw)
        except (firefox_cache.EntryError, struct.error) as exc:
            note_problem(problems, 'not readable as a web cache record', exc)
            return []
        if not rec['consistent']:
            note_problem(problems, _CACHE_LAYOUT)
            return []
        body = firefox_cache.decoded_body(rec)
        if not body:
            return []
        url, location = rec['url'], 'body'
        headers = dict(rec['headers'])
        notes = []
        if rec['last_fetched']:
            notes.append(f"last fetched by Firefox "
                         f"{rec['last_fetched'].strftime('%Y-%m-%d %H:%M:%S')} UTC")
        notes.append(f"fetch count {rec['fetch_count']}")
    got = classify_media_blob(body)
    if got is None:
        return []
    media_kind, ext, _wrapped = got
    hit = {'blob': body, 'kind': media_kind, 'ext': ext, 'http_headers': headers,
           'url': url, 'notes': '; '.join(notes) or None}
    row = _build_hit_row(ui_path, 'cache', location, scan_dir, hit, scan_scope)
    row['source_url'] = url
    return [row]


def _unique_rows(rows: list[dict]) -> list[dict]:
    """Each (location, media) once, the first kept — exactly the row
    embedded_media_hits keeps (UNIQUE(source_ui_path, location, sha256),
    INSERT OR IGNORE). Deleted media is often found again at the same place
    (one row in several WAL frames, or in a freed page and the WAL), and the
    sweep's counts used to include every find: on IOS17 the screen said 989
    recovered pictures while the case held 280 (2026-11-01; Windows and Mac
    stored byte-identical rows). The stored rows are unchanged by this."""
    seen: set = set()
    out = []
    for r in rows:
        key = (r['source_ui_path'], r['location'], r['sha256'])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out
