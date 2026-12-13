"""nested_archive.py — extracts a single embedded/nested archive (ZIP or
gzip) from an FFS zip's raw bytes, repacks/decompresses it into
case_dir/nested_archives/, and records it in casecache.db.

Added 2026-08-30. Qt-free core logic factored out of
ffs-explorer.py's own NestedArchiveWorker._process_one (the examiner's
manual "Extract as Nested Archive" / batch action in ProcessDialog) so
there is exactly ONE implementation of "how to extract a nested archive"
— shared by that GUI action and by artifact_runner.py's own
requires_nested_extraction (a parser declaring it needs a SPECIFIC
embedded archive extracted before its own files/optional_files
resolution can find what it needs — see WRITING_ARTIFACT_PARSERS.md).
Per this project's own core design principle ("not doing work for work's
sake"): extraction is never automatic or blanket here either way — the
examiner triggers it manually for arbitrary files, or a parser triggers
it for the ONE specific path it declared it needs, never "extract
everything, just in case."

app/ modules never import from the top-level ffs-explorer.py script (the
reverse is the normal direction), so this module takes its file-type
classifier as an injected callable (*get_file_type*) rather than
importing ffs-explorer.py's own extension-table-based `_get_file_type` —
see extract_one's own docstring for what a caller without that richer
classifier can pass instead.
"""

import gzip
import hashlib
import io
import os
import struct
import zipfile
from contextlib import closing
from datetime import datetime, timezone

import header_scan
# A nested entry's stored mdate says which clock it is (A-10, Q5): the UT
# extra field and gzip MTIME are UTC; a zip's DOS date_time is the local
# wall clock of whatever wrote the zip, zone unknown, never read as UTC.
MDATE_UTC = ' UTC'
MDATE_LOCAL = ' (local, zone unknown)'


def entry_mdate(info):
    """The stored mdate of a nested zip entry: its UT mtime as UTC when
    it has one, else its DOS time labelled local, else None."""
    from archive_offset import ut_mtime
    ut = ut_mtime(info.extra)
    if ut:
        return datetime.fromtimestamp(ut, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S') + MDATE_UTC
    dt = info.date_time
    if not dt or dt[0] <= 1980:
        return None
    return (f"{dt[0]:04d}-{dt[1]:02d}-{dt[2]:02d} "
            f"{dt[3]:02d}:{dt[4]:02d}:{dt[5]:02d}" + MDATE_LOCAL)


def mdate_unlabelled(mdate) -> bool:
    """A stored mdate from before 2026-11-15, with no UTC/local label: what
    it means depends on the archive's kind (parse_mdate's legacy_is_utc)."""
    return bool(mdate) and not (mdate.endswith(MDATE_UTC) or mdate.endswith(MDATE_LOCAL))


def parse_mdate(mdate, legacy_is_utc: bool):
    """(utc_seconds or None, local display text or None) for a stored
    mdate. A value stored before 2026-11-15 has no label: a gzip's was UTC
    (*legacy_is_utc*), a zip's was its DOS time, local."""
    if not mdate:
        return None, None
    text = mdate
    if text.endswith(MDATE_UTC):
        text, is_utc = text[:-len(MDATE_UTC)], True
    elif text.endswith(MDATE_LOCAL):
        return None, text
    else:
        is_utc = legacy_is_utc
        if not is_utc:
            return None, text + MDATE_LOCAL
    try:
        dt = datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None, None
    return dt.replace(tzinfo=timezone.utc).timestamp(), None


from db_utils import (_open_cache_db, load_nested_archives, load_nested_archive_entries, save_nested_archive,
                      save_nested_archive_entries, save_nested_archive_failure)
from zip_cd_cache import CachedZipView, compute_data_offsets, load as _zcd_load
from zip_reader import ZipReader

_MEM_LIMIT = 100 * 1024 * 1024   # 100 MB — larger files written to temp first

# Process Case unpacks every archive it finds (2026-11-26, owner request:
# no picker), except these: an app's own developer content, never user
# data (IOS17: 16 .lottie animations, 3 .aar Android libraries). Logs,
# backups, exports and anything without one of these extensions are
# always unpacked.
SKIP_EXTENSIONS = {
    '.lottie': 'Lottie animation (app artwork)',
    '.aar': 'Android library (app code)',
}

# Zip-bomb guard: an archive that would unpack to more than this, or more
# than BOMB_RATIO times its own size once that is over BOMB_MIN, is not
# unpacked; it is recorded as failed with the reason (shown, never
# silently passed).
MAX_UNPACKED = 20 * 1024 ** 3        # 20 GB per archive
BOMB_RATIO = 1000
BOMB_MIN = 1024 ** 3                 # ratio only checked over 1 GB unpacked
SPACE_MARGIN = 2 * 1024 ** 3         # always leave 2 GB free on the case drive


def skip_reason(ui_path: str) -> str | None:
    """Why Process Case leaves this archive packed, or None."""
    name = ui_path.rsplit('/', 1)[-1].lower()
    for ext, why in SKIP_EXTENSIONS.items():
        if name.endswith(ext):
            return why
    return None


def _check_unpacked_size(unpacked: int, packed: int, out_dir: str) -> None:
    """Raise if unpacking *unpacked* bytes looks like a zip bomb or would
    leave less than SPACE_MARGIN free where the case is."""
    if unpacked > MAX_UNPACKED:
        raise RuntimeError(f"not unpacked: would be {unpacked:,} bytes, over the "
                           f"{MAX_UNPACKED // 1024 ** 3} GB limit for one archive "
                           f"(possible zip bomb)")
    if unpacked > BOMB_MIN and packed and unpacked > packed * BOMB_RATIO:
        raise RuntimeError(f"not unpacked: {packed:,} bytes would become "
                           f"{unpacked:,} (over {BOMB_RATIO}:1, possible zip bomb)")
    import shutil
    free = shutil.disk_usage(out_dir).free
    if unpacked + SPACE_MARGIN > free:
        raise RuntimeError(f"not unpacked: needs {unpacked:,} bytes and the case "
                           f"drive has {free:,} free (keeping 2 GB spare)")


def classify_unpacked(name: str, data: bytes, get_file_type) -> str:
    """Type one unpacked file the way the main archive's files are typed:
    the extension first (the File Browser's own precedence); if that says
    'Other', the header scan's byte check (header_scan.classify_magic, then
    the text check for a small file — the same steps as scan_entries).
    Done at unpack time, with the bytes already in memory, so files that
    only exist inside a nested archive get their types without waiting for
    the next header scan (which runs before unpacking in Process Case and
    never sees them). Added 2026-10-22 (owner report).

    Every file's bytes are checked, whatever its extension, since
    2026-12-12 (owner: the header scan reads every file in the scanned
    folders, Standard, and zips must match): before, a known extension was
    taken as it stood, so a picture renamed to .txt inside a zip was never
    found. Same precedence as the header scan's results: a detected type
    wins over the extension (header_scan._classify; _header_type_overrides)."""
    ft = get_file_type(name)
    if not data:
        return ft
    detected = header_scan.classify_magic(data[:16])
    if detected is None and len(data) <= header_scan.TEXT_SIZE_LIMIT and header_scan.is_text(data):
        detected = 'Text'
    return detected or ft


def unpacked_file_index(case_dir: str) -> dict:
    """{ui_path: (stored_path, entry_path, file_type)} for every file inside
    an already-unpacked nested archive, keyed by the same virtual ui_path the
    File Browser shows (f"{archive_ui_path}/{entry_path}", see
    ffs-explorer.py's _inject_nested_archives). For Process Case stages that
    run after unpacking and must type and READ those files — they don't exist
    in the main zip, so a main-zip read silently fails."""
    index = {}
    if not case_dir:
        return index
    out_dir = os.path.join(case_dir, 'nested_archives')
    try:
        with closing(_open_cache_db(case_dir)) as db:
            for rec in load_nested_archives(db):
                stored = os.path.join(out_dir, rec['stored_filename'])
                if not os.path.isfile(stored):
                    continue
                for e in load_nested_archive_entries(db, rec['ui_path']):
                    ep = e['entry_path']
                    if ep and not ep.endswith('/'):
                        index[f"{rec['ui_path']}/{ep}"] = (stored, ep, e.get('file_type') or 'Other')
    except Exception:
        return {}
    return index


class _SizeCrc:
    """The two ZipInfo fields duplicate_scan groups on, for an unpacked file
    stored as a plain blob (a decompressed gzip) rather than inside a zip."""
    __slots__ = ('file_size', 'CRC')

    def __init__(self, file_size: int, crc: int):
        self.file_size = file_size
        self.CRC = crc


def unpacked_duplicate_candidates(case_dir: str) -> list:
    """duplicate_scan candidates for every file unpacked from a nested archive
    (owner request, 2026-10-22), in the same shape as the main archive's
    (ui_path, physical, info, inode, devid, sha256, reader) so both are grouped
    together: a photo inside an unpacked zip that equals one in DCIM lands in
    the same group. Size and CRC come free from the repacked zip's own
    directory; a gzip's blob has none, so its CRC is computed once here. The
    reader reads the bytes from the unpacked archive (zip_reader)."""
    import zlib
    from zip_reader import read_nested_entry
    by_archive: dict = {}
    for vpath, (stored, entry, _ft) in unpacked_file_index(case_dir).items():
        by_archive.setdefault(stored, []).append((vpath, entry))
    out = []
    for stored, members in by_archive.items():
        try:
            with zipfile.ZipFile(stored) as zf:
                infos = {i.filename: i for i in zf.infolist()}
        except zipfile.BadZipFile:
            infos = None
        except OSError:
            continue
        for vpath, entry in members:
            if infos is not None:
                info = infos.get(entry)
                if info is None:
                    continue
            else:
                try:
                    with open(stored, 'rb') as f:
                        blob = f.read()
                except OSError:
                    continue
                info = _SizeCrc(len(blob), zlib.crc32(blob))
            out.append((vpath, f"{stored}::{entry}", info, 0, 0, '',
                        lambda s=stored, e=entry: read_nested_entry(s, e)))
    return out


def stored_name_for(ui_path: str) -> str:
    """The file name an unpacked archive is stored under in
    case_dir/nested_archives (extract_one)."""
    key = hashlib.sha1(ui_path.encode()).hexdigest()[:12]
    return f"{key}_{os.path.basename(ui_path) or 'content'}"


def _gzip_mdate_from_archive(zip_path: str, case_dir: str, physical: str):
    """The gzip MTIME of the original .gz entry in the FFS archive, as a
    stored mdate (UTC), read by offset from the cached index (10 bytes, no
    decompression); None when it can't be read or is 0."""
    infos = _zcd_load(zip_path, case_dir)
    if not infos:
        return None
    with CachedZipView(zip_path, infos) as zf:
        try:
            info = zf.getinfo(physical)
        except KeyError:
            return None
    off = compute_data_offsets(zip_path, [info]).get(info.filename)
    if off is None or info.file_size < 10:
        return None
    head = ZipReader(zip_path).read_at(off, 10)
    if head[:2] != b'\x1f\x8b':
        return None
    mtime = struct.unpack_from('<I', head, 4)[0]
    if not mtime:
        return None
    return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S') + MDATE_UTC


def _old_ui_paths(zip_path: str, case_dir: str, adapter, ui_metadata: dict) -> dict:
    """{current ui_path: [its ui_path in older versions of this app]} from
    the names the A-80 rule changed, as the archive's index records them
    (ZipIndex.renames()). A stored file was named from the ui_path at the
    time it was unpacked."""
    from zip_cd_cache import open_index
    index = open_index(zip_path, case_dir)
    if index is None:
        return {}
    try:
        pairs = index.renames()
    finally:
        index.close()
    out: dict = {}
    for old, new in pairs:
        now = adapter.ui_path_from_physical(new)
        was = adapter.ui_path_from_physical(old)
        if now and was and now != was and now in ui_metadata:
            out.setdefault(now, []).append(was)
    return out


def recover_missing_records(case_dir: str, ui_metadata: dict, get_file_type,
                            zip_path: str | None = None, adapter=None) -> dict:
    """Re-record unpacked archives whose casecache.db rows are gone.

    The examiner's unpacked archives stay on disk in nested_archives/, but
    their rows live in casecache.db, which the app deletes and rebuilds
    when its schema version changes. Without the rows the unpacked files
    no longer appear (IOS17: 18 unpacked 2026-09-25, rows lost at the
    v19 rebuild 2026-10-21). Each stored name is stored_name_for(ui_path),
    so a file is matched back to its archive by that name and its rows are
    rebuilt from the file itself.

    With *zip_path* and *adapter*: a file unpacked under an archive's
    older ui_path (the A-80 name rule) is matched too, and a gzip's time,
    not kept in its decompressed copy, is read from the original .gz
    header in the FFS by offset (10 bytes; the FFS is never written).

    Returns {'recovered': n, 'unmatched': [stored names with no archive]}."""
    out = {'recovered': 0, 'unmatched': []}
    out_dir = os.path.join(case_dir, 'nested_archives')
    if not os.path.isdir(out_dir):
        return out
    files = [f for f in os.listdir(out_dir)
             if '_' in f and not f.endswith('.tmp') and os.path.isfile(os.path.join(out_dir, f))]
    with closing(_open_cache_db(case_dir)) as db:
        known = {r['stored_filename'] for r in load_nested_archives(db)}
        missing = set(files) - known
        if not missing:
            return out
        by_base: dict = {}
        for f in missing:
            by_base.setdefault(f.split('_', 1)[1], set()).add(f)
        olds = (_old_ui_paths(zip_path, case_dir, adapter, ui_metadata)
                if zip_path and adapter is not None else {})

        def _match(ui_path):
            for cand in [ui_path] + olds.get(ui_path, []):
                cands = by_base.get(cand.rsplit('/', 1)[-1])
                if cands and stored_name_for(cand) in cands:
                    return stored_name_for(cand), cands
            return None, None

        for ui_path in ui_metadata:       # paths first: the entry only for a match
            if ui_path.rsplit('/', 1)[-1] not in by_base and ui_path not in olds:
                continue
            name, cands = _match(ui_path)
            if name is None:
                continue
            path = os.path.join(out_dir, name)
            with open(path, 'rb') as fh:
                head = fh.read(header_scan.TEXT_SIZE_LIMIT)
            if head[:2] == b'PK':
                rows = []
                with zipfile.ZipFile(path) as z:      # the case's own repacked copy
                    for info in z.infolist():
                        if info.filename.endswith('/'):
                            continue
                        with z.open(info) as fh:
                            data = fh.read(header_scan.TEXT_SIZE_LIMIT)
                        ft = classify_unpacked(info.filename.rsplit('/', 1)[-1], data, get_file_type)
                        rows.append((info.filename, entry_mdate(info), info.file_size, ft))
            else:
                base = os.path.basename(ui_path)
                child = base[:-3] if base.lower().endswith('.gz') else base
                mdate = None
                if zip_path and adapter is not None:
                    try:
                        mdate = _gzip_mdate_from_archive(zip_path, case_dir,
                                                         adapter.resolve(ui_path))
                    except Exception:
                        mdate = None
                rows = [(child, mdate, os.path.getsize(path),
                         classify_unpacked(child, head, get_file_type))]
            size = (ui_metadata.get(ui_path) or {}).get('size') or 0
            save_nested_archive(db, ui_path, name, size, len(rows))
            save_nested_archive_entries(db, ui_path, rows)
            cands.discard(name)
            out['recovered'] += 1
        out['unmatched'] = sorted(f for c in by_base.values() for f in c)
    return out


def already_extracted(case_dir: str, ui_path: str) -> bool:
    """True if *ui_path* has already been fully extracted (a DB record
    exists, its output file is still on disk, and its recorded entry
    count matches — the exact same idempotency check
    NestedArchiveWorker._load_completed already uses for the examiner's
    own manual extraction, reused here so a parser's own
    requires_nested_extraction never re-extracts something the examiner
    — or an earlier parser run — already did)."""
    try:
        out_dir = os.path.join(case_dir, 'nested_archives')
        with closing(_open_cache_db(case_dir)) as db:
            for row in load_nested_archives(db):
                if row['ui_path'] != ui_path:
                    continue
                if row.get('error_msg'):
                    return False
                disk_path = os.path.join(out_dir, row['stored_filename'])
                return os.path.isfile(disk_path)
        return False
    except Exception:
        return False


def extracted_path(case_dir: str, ui_path: str) -> str | None:
    """The on-disk path of an already-extracted archive for *ui_path*, or
    None if it hasn't been extracted (or extraction previously failed).
    Callers (e.g. artifact_runner.py) use this to populate the paths
    dict's reserved `_nested_archives` entry after confirming
    already_extracted()."""
    try:
        out_dir = os.path.join(case_dir, 'nested_archives')
        with closing(_open_cache_db(case_dir)) as db:
            for row in load_nested_archives(db):
                if row['ui_path'] == ui_path and not row.get('error_msg'):
                    disk_path = os.path.join(out_dir, row['stored_filename'])
                    if os.path.isfile(disk_path):
                        return disk_path
        return None
    except Exception:
        return None


def extract_one(zip_path: str, case_dir: str, ui_path: str, physical_path: str,
                file_size: int, get_file_type) -> tuple[bool, str | None, str | None]:
    """Extract one Archive- or Compressed-type entry from *zip_path*.

    *ui_path* is the archive-display path recorded in casecache.db (what
    the examiner sees / a parser declared); *physical_path* is its real
    zip entry name (already resolved by the caller's own adapter —
    ffs-explorer.py's FfsAdapter.resolve or artifact_runner.py's own
    equivalent). *get_file_type* classifies a plain filename by extension
    ('Other' for anything it doesn't recognize) — ffs-explorer.py's own
    NestedArchiveWorker passes its real, rich extension table; a caller
    without that (artifact_runner.py, which has no equivalent import
    available — app/ modules don't import from the top-level script) can
    pass a minimal `lambda name: 'Other'` instead: real per-entry typing
    still happens via header_scan.classify_magic() as a fallback either
    way, so extraction correctness is unaffected — only the metadata
    LABEL richness for an entry whose extension is itself missing/wrong
    differs slightly between the two callers, an accepted, honest
    trade-off rather than duplicating the full extension-table constants
    into this module.

    Returns (success, compound_type, error_message). compound_type is
    set for gzip files where the decompressed content type is known
    (e.g. 'JSON — gzip'); None for zip files, an unknown type, or on
    failure. error_message is None on success.

    Idempotent in the sense that it always re-extracts when called —
    callers wanting to skip an already-done extraction should check
    already_extracted() themselves first (this function doesn't, since
    ffs-explorer.py's own batch worker has its own progress-reporting
    reasons to check that at a different layer)."""
    try:
        res = unpack_to_disk(zip_path, case_dir, ui_path, physical_path, file_size, get_file_type)
        with closing(_open_cache_db(case_dir)) as db:
            record_extraction(db, ui_path, file_size, res)
        return True, res['compound_type'], None

    except Exception as exc:
        msg = str(exc)
        try:
            with closing(_open_cache_db(case_dir)) as db:
                record_failure(db, ui_path, msg)
        except Exception:
            pass
        return False, None, msg


_GZIP_CHUNK = 8 * 1024 * 1024


def _read_gzip_capped(raw: bytes) -> bytes:
    """The decompressed gzip, read in chunks and stopped once it passes
    MAX_UNPACKED (a bomb then fails _check_unpacked_size). Not one
    gz.read(MAX_UNPACKED + 1): that asks for a 20 GB buffer up front, and
    four unpack threads at once ran out of memory on Windows (MemoryError
    with no message on 753 of IOS17's archives, 2026-11-28)."""
    parts, total = [], 0
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
        while total <= MAX_UNPACKED:
            chunk = gz.read(_GZIP_CHUNK)
            if not chunk:
                break
            parts.append(chunk)
            total += len(chunk)
    return b''.join(parts)


def unpack_to_disk(zip_path: str, case_dir: str, ui_path: str, physical_path: str,
                   file_size: int, get_file_type) -> dict:
    """The unpacking half of extract_one: read the entry, write the
    unpacked (gzip) or repacked ZIP_STORED (zip) file to
    case_dir/nested_archives, and return what record_extraction stores:
    {'stored_filename', 'entry_count', 'content_rows', 'compound_type'}.
    Raises on any failure. Writes nothing to the case databases, so several
    can run at once (each archive has its own stored name), with the
    recording done over one connection (NestedArchiveWorker, 2026-11-18:
    an open and close of casecache.db per archive was ~1 s of a 1,458-
    archive IOS17 extraction)."""
    out_dir = os.path.join(case_dir, 'nested_archives')
    os.makedirs(out_dir, exist_ok=True)
    # Read via the local .zcd central-directory cache only — never a
    # raw zipfile.ZipFile on the main archive (this project's own
    # standing Convention has no exception for this case). The main
    # FFS archive itself is never compressed, so this is a direct
    # offset seek rather than a second full central-directory read
    # over what can be a large network-hosted zip. case_dir is
    # already a required parameter here (out_dir is built from it
    # unconditionally above), so .zcd is already guaranteed present
    # by the time this ever runs — raises honestly if it somehow
    # isn't, caught by this function's own surrounding try/except
    # (returns a real error_message rather than crashing silently).
    infos = _zcd_load(zip_path, case_dir)
    if infos is None:
        raise RuntimeError("Local .zcd cache not available")
    with CachedZipView(zip_path, infos) as zf:
        raw = zf.open(physical_path).read()

    basename = os.path.basename(ui_path) or 'content'
    stored_filename = stored_name_for(ui_path)
    out_path = os.path.join(out_dir, stored_filename)

    if raw[:2] == b'\x1f\x8b':
        # ── Gzip: decompress and store the raw decompressed file ──
        decompressed = _read_gzip_capped(raw)
        _check_unpacked_size(len(decompressed), len(raw), out_dir)
        with open(out_path, 'wb') as f:
            f.write(decompressed)
        child_name = (basename[:-3] if basename.lower().endswith('.gz')
                      else basename)
        ft = classify_unpacked(child_name, decompressed, get_file_type)
        gz_mtime = struct.unpack_from('<I', raw, 4)[0] if len(raw) >= 8 else 0
        # gzip MTIME is Unix seconds (UTC).
        gz_mdate = (datetime.fromtimestamp(gz_mtime, tz=timezone.utc)
                    .strftime('%Y-%m-%d %H:%M:%S') + MDATE_UTC if gz_mtime else None)
        content_rows = [(child_name, gz_mdate, len(decompressed), ft)]
        entry_count = 1
        compound_type = f"{ft} — gzip" if ft != 'Other' else None

    else:
        # ── ZIP: repack as ZIP_STORED ───────────────────────────────
        tmp_path = out_path + '.tmp'
        if file_size > _MEM_LIMIT:
            with open(tmp_path, 'wb') as f:
                f.write(raw)
            src_arg = tmp_path
        else:
            src_arg = None

        entry_count = 0
        content_rows = []
        compound_type = None
        src_handle = open(src_arg, 'rb') if src_arg else io.BytesIO(raw)
        try:
            with zipfile.ZipFile(src_handle, 'r') as src_zip:
                # Declared sizes, before anything is written; zipfile then
                # refuses an entry that reads past its declared size.
                _check_unpacked_size(sum(i.file_size for i in src_zip.infolist()),
                                     file_size, out_dir)
            src_handle.seek(0)
            with zipfile.ZipFile(src_handle, 'r') as src_zip, \
                 zipfile.ZipFile(out_path, 'w',
                                 compression=zipfile.ZIP_STORED) as dst_zip:
                for info in src_zip.infolist():
                    if info.filename.endswith('/'):
                        continue   # skip directory entries
                    data = src_zip.read(info.filename)
                    dst_zip.writestr(info, data, compress_type=zipfile.ZIP_STORED)
                    entry_count += 1
                    name = info.filename
                    ft = classify_unpacked(name.rsplit('/', 1)[-1], data, get_file_type)
                    mdate = entry_mdate(info)
                    content_rows.append((info.filename, mdate,
                                         info.file_size, ft))
        finally:
            if src_arg:
                src_handle.close()
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    return {'stored_filename': stored_filename, 'entry_count': entry_count,
            'content_rows': content_rows, 'compound_type': compound_type}


def record_extraction(db, ui_path: str, file_size: int, res: dict) -> None:
    """Record an unpack_to_disk result in casecache.db (what extract_one
    always did after unpacking)."""
    save_nested_archive(db, ui_path, res['stored_filename'], file_size, res['entry_count'])
    save_nested_archive_entries(db, ui_path, res['content_rows'])


def record_failure(db, ui_path: str, msg: str) -> None:
    save_nested_archive_failure(db, ui_path, msg)
