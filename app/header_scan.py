"""header_scan.py — magic-byte and text-content file type detection.

Reads zip entries directly by file offset, bypassing zipfile for speed
(FFS archives are always stored, never compressed).

Detected types match _get_file_type() category strings.

candidates passed to scan_entries are (ui_path, data_offset, file_size) triples.
file_size is the uncompressed byte count; it gates the full-text check.
"""

import struct

from zip_reader import ZipReader

# (signature, category) — first match wins. PNG/GIF are their own
# 'Graphic' category, not 'Picture' — added 2026-10-11, direct request:
# "i want you to seperate out png and gif into graphic type both via the
# ext and the header scan[,] so that the filter only need to use the
# type without filltering further and missing some images." Matches
# ffs-explorer.py's own _EXT_TO_TYPE split (GRAPHIC_EXTENSIONS below) so
# an extensionless PNG/GIF recovered only by these magic bytes gets the
# SAME Type the File Browser would show it if it still had its real
# extension — previously a real, documented gap (see media_viewer.py's
# _media_kind — that classifier used to fall back to 'picture' for ANY
# extensionless image since classify_magic had no Graphic/Picture split
# at all; closed now that this table has one).
_SIGNATURES: list[tuple[bytes, str | None]] = [
    # Chromium Simple Cache entry header magic 0xfcfb6d1ba7725c30 (little-endian) —
    # '<hash>_0'/'_1'/'_s' files of Chrome and Chromium WebViews (A-75).
    (b'\x30\x5c\x72\xa7\x1b\x6d\xfb\xfc', 'Web Cache'),
    (b'SQLite format 3\x00', 'Database'),
    (b'\xff\xd8\xff',        'Picture'),   # JPEG
    (b'\x00\x00\x00\x0cjP  \r\n\x87\n', 'Picture'),   # JPEG 2000 (JP2/JPX box)
    (b'\xff\x4f\xff\x51',    'Picture'),   # JPEG 2000 codestream (.j2k)
    (b'\x89PNG\r\n\x1a\n',  'Graphic'),   # PNG
    (b'GIF87a',              'Graphic'),
    (b'GIF89a',              'Graphic'),
    (b'II*\x00',             'Picture'),   # TIFF LE (also covers TIFF-based RAW: CR2/NEF/DNG)
    (b'MM\x00*',             'Picture'),   # TIFF BE
    (b'%PDF',                'Document'),
    (b'PK\x03\x04',         'Archive'),    # ZIP
    (b'PK\x05\x06',         'Archive'),    # empty ZIP
    (b'\x1f\x8b',           'Compressed'), # gzip
    (b'BZh',                'Compressed'), # bzip2
    (b'\xfd7zXZ\x00',       'Compressed'), # xz
    (b'SEGB',               'Biome Stream'),  # iOS Biome event stream (v1 & v2)
    (b'bplist',             'Property List'),
    (b'<?xml',              'XML'),
    (b'<html',              'Web / Data'),
    (b'<HTML',              'Web / Data'),
    (b'<!DOC',              'Web / Data'),
    (b'ID3',                'Audio'),     # MP3 with ID3
    (b'\xff\xfb',           'Audio'),     # MP3
    (b'\xff\xf3',           'Audio'),     # MP3
    (b'\xff\xf2',           'Audio'),     # MP3
    (b'OggS',              'Audio'),
    (b'fLaC',              'Audio'),
    (b'RIFF',              None),         # WAV or AVI — disambiguate below
]

_AUDIO_BRANDS = {b'M4A ', b'M4P ', b'f4a ', b'aac '}

# Real still-image ftyp brands (HEIF family — ISO/IEC 23008-12 — plus
# AVIF), found and fixed 2026-09-22 while building the embedded-media
# scan feature: classify_magic's ftyp branch used to treat ANY non-audio
# brand as 'Video', which is wrong for HEIC/HEIF — the single most common
# real iOS photo format — since it shares the identical ftyp/ISOBMFF
# container with MP4/MOV. Confirmed directly against real data before
# fixing: real HEIC photos from this project's own IOS17 JoshHickman
# archive have brand b'heic'; real videos from the same and the Android
# 14 JoshHickman archive have b'qt  '/b'M4V '/b'isom'/b'mp42' — genuinely
# disjoint brand sets, not a guess. This only matters for a file with no
# reliable extension to fall back on (an ordinary .heic-named photo never
# reaches this magic-byte path at all) — but that's exactly the case an
# embedded-media sweep over an unlabeled SQL/plist blob hits every time.
IMAGE_FTYP_BRANDS = {b'heic', b'heix', b'heim', b'heis', b'hevc', b'hevx',
                      b'mif1', b'msf1', b'avif', b'avis'}

# Maximum file size for the full-content text check (512 KB).
TEXT_SIZE_LIMIT = 512 * 1024

# scan_entries' first read of a small file; the rest is read only if this
# much is all text.
_FIRST_READ = 4096

# Bytes that are valid in plain ASCII text: printable 0x20–0x7E plus
# tab, LF, CR.  translate(None, _TEXT_DELETE) strips these; anything
# left over is binary.
_TEXT_DELETE = bytes(range(0x20, 0x7F)) + b'\x09\x0A\x0D'


def classify_magic(header: bytes) -> str | None:
    """Return a category string from the first 16 bytes, or None."""
    if len(header) < 4:
        return None
    for sig, cat in _SIGNATURES:
        if header.startswith(sig):
            if cat is not None:
                return cat
            if len(header) >= 12:
                form = header[8:12]
                if form == b'WAVE':
                    return 'Audio'
                if form in (b'AVI ', b'AVIX'):
                    return 'Video'
                if form == b'WEBP':
                    return 'Picture'
            return None
    if len(header) >= 12 and header[4:8] == b'ftyp':
        brand = header[8:12]
        if brand in _AUDIO_BRANDS:
            return 'Audio'
        if brand in IMAGE_FTYP_BRANDS:
            return 'Picture'
        return 'Video'
    # JSON heuristic — checked last to minimise false positives.
    first = header.lstrip(b' \t\r\n')
    if first and first[0] in (ord('{'), ord('[')):
        return 'JSON'
    return None


def is_text(data: bytes) -> bool:
    """Return True if every byte in data is printable ASCII or whitespace.

    Public (not `_is_text`) — also used by sniff_media_kind's magic-byte
    fallback to classify a generic-named attachment (e.g. a vCard) that
    carries no recognizable binary signature."""
    if not data:
        return False
    # translate(None, delete) removes all valid-text bytes; non-empty result
    # means at least one binary byte is present.
    return len(data.translate(None, _TEXT_DELETE)) == 0


# ── Media-kind classification ───────────────────────────────────────────────
#
# Moved here from media_viewer.py 2026-08-25 (re-exported there unchanged,
# so existing `from media_viewer import sniff_media_kind` call sites keep
# working) so app_intelligence.py can reuse it for an accurate media-file
# count without pulling in media_viewer's own PySide6 imports — this
# module (and its own zip_reader dependency) is Qt-free, which
# app_intelligence.py must stay (it's used by the MCP server too, which
# needs to run on a plain background thread with no Qt requirement).

# .png/.gif are their OWN 'Graphic' category, separate from ordinary
# photo extensions — added 2026-10-11, direct request: "i want you to
# seperate out png and gif into graphic type both via the ext and the
# header scan[,] so that the filter only need to use the type without
# filltering further and missing some images." See _SIGNATURES above for
# the matching header-byte split, and ffs-explorer.py's _EXT_TO_TYPE,
# which maps this exact set to the 'Graphic' Type column value.
GRAPHIC_EXTENSIONS = frozenset({'.png', '.gif'})

MEDIA_EXTENSIONS = frozenset({
    '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.heic', '.heif',
    # JPEG 2000: decoded in worker processes (jp2_decode)
    '.jp2', '.j2k', '.j2c', '.jpc', '.jpf', '.jpx',
    '.mov', '.mp4', '.m4v', '.3gp', '.avi',
    # WhatsApp iOS caches a separate pre-generated preview image per media
    # item under this literal extension (no second extension underneath —
    # confirmed against a real extraction: the file IS a complete JPEG,
    # magic bytes ff d8 ff e0 ... "JFIF"/"Exif", not a container or a
    # renamed full-size original) alongside (or sometimes instead of) the
    # full media file. Without this, the Media Browser's own folder-listing
    # filter (_load_media_from_file_model, extension-gated for performance
    # — it never falls back to sniffing magic bytes the way the Artifact
    # Report thumbnail pipeline already does) skips it entirely.
    '.thumb',
    # TIFF/RAW — added 2026-10-11, direct request ("i am also happy for
    # you to in[c]lu[d]e the raw/tiff as pictures"): these already showed
    # as Type="Picture" in the File Browser (PICTURE_EXTENSIONS) but were
    # invisible to the Media Browser until now, since this set — not that
    # one — gates whether a folder listing even considers a file "media"
    # at all. CR2/NEF/DNG are TIFF-based RAW formats, same II*/MM* magic
    # bytes as plain TIFF (see _SIGNATURES above).
    '.tiff', '.tif', '.raw', '.cr2', '.nef', '.dng',
})
VIDEO_THUMB_EXTENSIONS = frozenset({'.mov', '.mp4', '.m4v', '.3gp', '.avi'})
AUDIO_EXTENSIONS = {
    '.mp3', '.m4a', '.aac', '.wav', '.flac', '.aiff', '.aif',
    '.caf', '.opus', '.ogg', '.amr', '.wma',
}
TEXT_ATTACHMENT_EXTENSIONS = frozenset({'.txt', '.vcf'})
# .mhtml/.mht (Chrome's Offline Pages archive format, and the older MS
# spelling of the same MIME-multipart-HTML format) split into their OWN
# 'webpage' kind 2026-09-01 -- originally folded into TEXT_ATTACHMENT_
# EXTENSIONS on 2026-08-27 (see git history) because the generic magic-
# byte/is_text fallback below failed on real archives for two different
# reasons (most exceed TEXT_SIZE_LIMIT -- one real example was 3.6MB; a
# small 151KB one still failed is_text()'s pure-ASCII check over a single
# embedded UTF-8 euro sign in inline CSS, an all-but-unavoidable trait of
# real rendered web content). That fixed classification, but the actual
# VIEWER (artifact_media.MediaFullViewDialog) still only offered the raw
# MIME source either way; 'webpage' now renders the archive as an actual
# page instead (see MediaFullViewDialog._build_webpage) — QWebEngineView
# handles MHTML's multipart/related structure (inline images/CSS as
# separate MIME parts) directly, which is the whole reason the format
# exists, so this is a strictly better view of the exact same bytes, not
# a different/lossy one.
WEBPAGE_ARCHIVE_EXTENSIONS = frozenset({'.mhtml', '.mht'})

# classify_magic() categories this function knows how to fold into its own
# 'image'/'video'/'pdf' vocabulary. 'Document' today only ever comes from
# the %PDF signature (see _SIGNATURES above) — revisit this mapping if
# that table ever grows a second Document-category entry. 'Graphic' maps
# to the same 'image' kind as 'Picture' here — this function's own
# vocabulary doesn't need the finer Picture-vs-Graphic split the Type
# column does, but it DOES need the key present, or an extensionless
# PNG/GIF (classify_magic now returns 'Graphic' for those, not 'Picture'
# — see _SIGNATURES) would silently stop being recognized as an image at
# all through this path.
_MAGIC_KIND = {'Picture': 'image', 'Graphic': 'image', 'Video': 'video',
               'Audio': 'audio', 'Document': 'pdf'}


def sniff_media_kind(ext: str, data: bytes) -> str | None:
    """'image' | 'video' | 'audio' | 'pdf' | 'text' | 'webpage' | None, extension
    first (cheap, no decode needed), falling back to the same magic-byte/
    printable-text classification used app-wide to type an unrecognized
    file (classify_magic / is_text, above) when the extension doesn't say
    — confirmed necessary on real data: Google Messages' MMS cache files
    are always named 'conversation_..._part_..._.bin' regardless of the
    actual content (mp4/jpeg/png/pdf/vcf all seen under that same generic
    name), so an extension-only check silently drops every one of them.
    'pdf'/'text' exist so a Report-table attachment viewer
    (artifact_media.MediaFullViewDialog) can show a real text preview, or
    an honest 'no in-app preview' panel for a PDF, instead of a false
    'could not decode as image' error for a non-image attachment.
    'webpage' (Chrome Offline Pages' .mhtml/.mht archives — see
    WEBPAGE_ARCHIVE_EXTENSIONS' own comment) gets an actual rendered page
    in that same dialog rather than raw MIME source.

    The extension-only branches never touch *data* — pass b'' when only
    checking a recognized extension (the common case; see
    app_intelligence._walk_container's media-count fast path, which never
    reads a file's bytes at all unless the extension alone doesn't
    resolve)."""
    if ext in VIDEO_THUMB_EXTENSIONS:
        return 'video'
    if ext in AUDIO_EXTENSIONS:
        return 'audio'
    if ext in MEDIA_EXTENSIONS:
        return 'image'
    if ext == '.pdf':
        return 'pdf'
    if ext in WEBPAGE_ARCHIVE_EXTENSIONS:
        return 'webpage'
    if ext in TEXT_ATTACHMENT_EXTENSIONS:
        return 'text'
    if not data:
        return None
    kind = _MAGIC_KIND.get(classify_magic(data[:16]))
    if kind:
        return kind
    if len(data) <= TEXT_SIZE_LIMIT and is_text(data):
        return 'text'
    return None


# Worker processes (owner request 2026-11-28: use every core). The check of
# one file is a few microseconds of Python, so on threads the scan stayed at
# about 1.3 cores whatever the thread count (IOS17, tier 1, Mac: 2.8 s on 2
# threads, 2.6 s on 10). Files go to the workers in jobs of JOB_FILES; below
# PROCESS_MIN_FILES starting the pool costs more than it saves. How many:
# the disk-heavy setting (zip_reader.THREAD_WORKERS, worker_counts.py).
PROCESS_MIN_FILES = 20_000
JOB_FILES = 2_000
_lowered = False


def _classify(read, item) -> str | None:
    """The type of one (ui_path, data_offset, file_size) entry, reading
    through read(offset, size, max_bytes): the first _FIRST_READ bytes and
    classify_magic(); only a file small enough for the text check
    (TEXT_SIZE_LIMIT) whose first bytes are all text has the rest read."""
    _ui_path, data_offset, file_size = item
    small = 0 < file_size <= TEXT_SIZE_LIMIT
    head = read(data_offset, file_size, _FIRST_READ if small else 16)
    detected = classify_magic(head)
    if detected is None and small and is_text(head):
        if file_size > len(head):
            rest = read(data_offset + len(head), file_size - len(head), None)
            if rest and not is_text(rest):   # (is_text(b'') is False)
                return None
        detected = 'Text'
    return detected


def scan_job(zip_path: str, items: list) -> list:
    """Worker-process entry point: [(ui_path, type or None)] for *items*,
    read through one file handle, in the order given (archive order)."""
    global _lowered
    if not _lowered:
        import child_priority
        child_priority.lower_this_process()      # the window is served first
        _lowered = True
    out = []
    with open(zip_path, 'rb') as fh:
        def read(offset, size, max_bytes):
            n = min(size, max_bytes) if max_bytes is not None else size
            if n <= 0:
                return b''
            fh.seek(offset)
            return fh.read(n)
        for item in items:
            out.append((item[0], _classify(read, item)))
    return out


def _scan_in_processes(zip_path, candidates, processes, progress_cb, cancel_check):
    """{ui_path: type} on *processes* worker processes, or None when a pool
    cannot be started (the caller then uses threads). Entries a dead worker
    held are scanned on this process's threads, never dropped."""
    try:
        import multiprocessing as mp
        from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
        pool = ProcessPoolExecutor(processes, mp_context=mp.get_context('spawn'))
    except Exception:
        return None
    items = sorted(candidates, key=lambda c: c[1])     # each job reads forward
    jobs = [items[k:k + JOB_FILES] for k in range(0, len(items), JOB_FILES)]
    results: dict[str, str] = {}
    left = []
    remaining = len(items)
    cancelled = False
    try:
        it = iter(jobs)
        pending = {}

        def top_up():
            for job in it:
                pending[pool.submit(scan_job, zip_path, job)] = job
                if len(pending) >= processes * 3:
                    break
        top_up()
        while pending:
            finished, _ = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
            if cancel_check and cancel_check():
                cancelled = True
                return results
            for fut in finished:
                job = pending.pop(fut)
                try:
                    for ui_path, detected in fut.result():
                        if detected:
                            results[ui_path] = detected
                except Exception:
                    left.extend(job)
                remaining -= len(job)
                if progress_cb:
                    progress_cb(remaining)
            top_up()
    finally:
        procs = list((getattr(pool, '_processes', None) or {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        if cancelled:
            for proc in procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
    if left:
        results.update(_scan_on_threads(zip_path, left, None, cancel_check, 200))
    return results


def _scan_on_threads(zip_path, candidates, progress_cb, cancel_check, batch_size):
    reader = ZipReader(zip_path)

    def read(offset, size, max_bytes):
        return reader.read_at(offset, size, max_bytes=max_bytes)
    results: dict[str, str] = {}
    _pcb = (lambda d, t: progress_cb(t - d)) if progress_cb else None
    for (ui_path, _, __), detected in reader.run_parallel(
            candidates, lambda item: _classify(read, item),
            progress_cb=_pcb,
            cancel_check=cancel_check,
            batch_size=batch_size):
        if detected:
            results[ui_path] = detected
    return results


def scan_entries(
    zip_path: str,
    candidates: list[tuple[str, int, int]],
    progress_cb=None,
    cancel_check=None,
    batch_size: int = 200,
    processes: int | None = None,
) -> dict[str, str]:
    """Return {ui_path: detected_type} for entries with a positively identified type.

    candidates: list of (ui_path, data_offset, file_size).
      data_offset — byte position where the entry's raw data starts in zip_path.
      file_size   — uncompressed size in bytes; controls the text-check limit.

    For each entry: reads the first _FIRST_READ bytes and runs classify_magic();
    only a file small enough for the text check (TEXT_SIZE_LIMIT) whose first
    bytes are all text has the rest read, for the full-content text check.
    Same results as reading the whole small file at once, but most files are
    settled by their first bytes: on IOS17, 2,000 sampled candidates read
    14 MB instead of 77 MB, no result different.

    On *processes* worker processes (default: the disk-heavy setting,
    zip_reader.THREAD_WORKERS) from PROCESS_MIN_FILES files, else on that
    many threads; the same _classify either way.

    progress_cb(remaining: int) called after each batch.
    """
    import zip_reader
    n = processes if processes is not None else zip_reader.THREAD_WORKERS
    if n > 1 and len(candidates) >= PROCESS_MIN_FILES:
        results = _scan_in_processes(zip_path, candidates, n, progress_cb, cancel_check)
        if results is not None:
            return results
    return _scan_on_threads(zip_path, candidates, progress_cb, cancel_check, batch_size)
