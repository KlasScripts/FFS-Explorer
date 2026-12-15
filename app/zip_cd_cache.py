"""zip_cd_cache.py — local sidecar cache for ZIP central directory metadata.

On first open, save() seeks to the end of the network zip, locates the
central directory (CD) via the EOCD record, reads all CD bytes in a single
sequential pass, and writes them to a .zcd file in case_dir (the local
folder that also holds casedata.db — never on the network drive).

The .zcd is a minimal valid zip file: raw CD bytes followed by a rebuilt EOCD
(with cd_offset=0) so that zipfile.ZipFile(BytesIO(payload)) can parse it.

load() opens the .zcd and returns infolist().  The ZipInfo entries carry the
original header_offset values, so ZipEntry can seek directly into the network
file for data reads without ever re-reading the central directory.

save() is called on first open; load() is called immediately afterwards.
The network file is touched exactly once (the CD read during save).  All
metadata operations use the local copy.
"""

import hashlib
import io
import os
import re
import struct
import zipfile
import zlib
from array import array
from collections.abc import Mapping, Sequence
from bisect import bisect_right

_MAGIC = b'ZCD\x02'   # v1 (msgpack) silently invalidated by magic mismatch

_EOCD_SIG   = b'PK\x05\x06'
_EOCD64_SIG = b'PK\x06\x06'
_EOCD64_LOC = b'PK\x06\x07'

_EOCD_SIZE  = 22
_LOC64_SIZE = 20


# ── Cache path ────────────────────────────────────────────────────────────────

def cache_path(zip_path: str, case_dir: str) -> str:
    """Return the local .zcd path inside case_dir (never on the source drive)."""
    safe_name = os.path.basename(zip_path) + '.zcd'
    return os.path.join(case_dir, safe_name)


# ── Validity check ────────────────────────────────────────────────────────────

def is_valid(zip_path: str, case_dir: str) -> bool:
    """Return True if a .zcd cache exists in case_dir with the correct magic bytes."""
    try:
        with open(cache_path(zip_path, case_dir), 'rb') as f:
            return f.read(4) == _MAGIC
    except OSError:
        return False


# ── Internal: find and extract the CD from the source zip ────────────────────

def _read_chunks(fh, total: int, progress_cb=None) -> bytes:
    chunk = 1 << 23   # 8 MiB per read — larger requests amortise network latency
    buf = bytearray()
    done = 0
    while done < total:
        data = fh.read(min(chunk, total - done))
        if not data:
            break
        buf.extend(data)
        done += len(data)
        if progress_cb:
            progress_cb(done, total)
    return bytes(buf)


def _cd_location(fh) -> tuple:
    """(is_zip64, version_made, version_needed, entries_this, entries_total,
    cd_size, cd_offset) from the archive's end records, read from the open
    handle *fh* (one read of at most 64 KiB at the end, plus the ZIP64
    records when there are any). Raises zipfile.BadZipFile."""
    fh.seek(0, 2)
    file_size = fh.tell()
    search_size = min(file_size, 65535 + _EOCD_SIZE)
    fh.seek(file_size - search_size)
    tail = fh.read()
    pos = tail.rfind(_EOCD_SIG)
    if pos < 0:
        raise zipfile.BadZipFile("Cannot find EOCD signature")

    eocd_data   = tail[pos : pos + _EOCD_SIZE]
    eocd_offset = file_size - search_size + pos

    (_, _, _, entries_this, entries_total,
     cd_size_raw, cd_offset_raw, _) = struct.unpack_from('<4sHHHHIIH', eocd_data)

    is_zip64 = (cd_offset_raw == 0xFFFFFFFF
                or entries_total == 0xFFFF
                or cd_size_raw  == 0xFFFFFFFF)

    version_made = version_needed = 0
    cd_size   = cd_size_raw
    cd_offset = cd_offset_raw

    if is_zip64:
        # ── ZIP64 EOCD locator ────────────────────────────────────────────
        fh.seek(eocd_offset - _LOC64_SIZE)
        loc_data = fh.read(_LOC64_SIZE)
        if loc_data[:4] != _EOCD64_LOC:
            raise zipfile.BadZipFile("Cannot find ZIP64 EOCD locator")
        (_, _, zip64_eocd_offset, _) = struct.unpack_from('<4sIQI', loc_data)

        # ── ZIP64 EOCD ────────────────────────────────────────────────────
        fh.seek(zip64_eocd_offset)
        if fh.read(4) != _EOCD64_SIG:
            raise zipfile.BadZipFile("Cannot find ZIP64 EOCD")
        (zip64_rem,) = struct.unpack_from('<Q', fh.read(8))
        rest = fh.read(zip64_rem)
        (version_made, version_needed, _, _,
         entries_this, entries_total,
         cd_size, cd_offset) = struct.unpack_from('<HHIIQQQQ', rest)
    return (is_zip64, version_made, version_needed, entries_this, entries_total,
            cd_size, cd_offset)


def _write_cd_payload(zip_path: str, out, progress_cb=None) -> None:
    """Write the .zcd payload to the open binary file *out*: the raw central
    directory, copied 8 MiB at a time, then rebuilt end records (ZIP64 EOCD
    + locator + EOCD) with all offsets adjusted so the CD starts at byte 0.
    Streamed, never held whole: building it in memory (a growing buffer,
    then two copies of ~300 MB for 2.9 million entries) held Python's lock
    on the loading thread and froze the window up to 1.5 s (2026-12-05).
    Raises zipfile.BadZipFile on truncated or non-seekable archives."""
    with open(zip_path, 'rb') as fh:
        (is_zip64, version_made, version_needed, entries_this64, entries_total64,
         cd_size, cd_offset) = _cd_location(fh)
        entries_total = entries_total64
        fh.seek(cd_offset)
        chunk = 1 << 23   # 8 MiB per read — larger requests amortise network latency
        done = 0
        while done < cd_size:
            data = fh.read(min(chunk, cd_size - done))
            if not data:
                break
            out.write(data)
            done += len(data)
            if progress_cb:
                progress_cb(done, cd_size)
        if done != cd_size:
            raise zipfile.BadZipFile(f"Short read: expected {cd_size} CD bytes, got {done}")

    # ── Rebuild end records with cd_offset=0 ─────────────────────────────────
    if is_zip64:
        zip64_eocd_at = cd_size
        out.write(struct.pack(
            '<4sQHHIIQQQQ',
            _EOCD64_SIG,
            44,               # remaining record size
            version_made, version_needed,
            0, 0,             # disk number, disk where CD starts
            entries_this64, entries_total64,
            cd_size,
            0,                # cd_offset = 0 in our payload
        ))
        out.write(struct.pack(
            '<4sIQI',
            _EOCD64_LOC,
            0,              # disk with ZIP64 EOCD
            zip64_eocd_at,  # offset of ZIP64 EOCD in payload
            1,              # total disks
        ))
        out.write(struct.pack(
            '<4sHHHHIIH',
            _EOCD_SIG,
            0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF,
            0xFFFFFFFF, 0xFFFFFFFF,
            0,
        ))
    else:
        count = min(entries_total, 0xFFFF)
        out.write(struct.pack(
            '<4sHHHHIIH',
            _EOCD_SIG,
            0, 0,           # disk number, disk where CD starts
            count, count,   # entries this disk, total entries
            cd_size,
            0,              # cd_offset = 0 in our payload
            0,              # comment length
        ))


def _extract_cd_payload(zip_path: str, progress_cb=None) -> bytes:
    """The .zcd payload as bytes (_write_cd_payload into memory): for small
    archives and tests; save() streams it to the file instead."""
    buf = io.BytesIO()
    _write_cd_payload(zip_path, buf, progress_cb)
    return buf.getvalue()


# ── Save ──────────────────────────────────────────────────────────────────────

def save(zip_path: str, case_dir: str, progress_cb=None) -> bool:
    """Copy the raw central directory from zip_path to a .zcd file in case_dir.

    progress_cb(done_bytes, total_bytes) is called during the CD read.
    Returns True on success, False if the archive has no seekable CD.
    """
    # Written beside it and moved into place: a .zcd cut short (a crash, a
    # full disk) would still pass is_valid, and every later open would skip
    # the save and fail to build the index from it. Streamed from the
    # archive (_write_cd_payload).
    final = cache_path(zip_path, case_dir)
    tmp = final + '.tmp'
    try:
        with open(tmp, 'wb') as fh:
            fh.write(_MAGIC)
            try:
                _write_cd_payload(zip_path, fh, progress_cb=progress_cb)
            except (zipfile.BadZipFile, OSError):
                fh.close()
                os.remove(tmp)
                return False
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return True


# ── Same archive? ─────────────────────────────────────────────────────────────

# How much of the directory is compared on every reopen (matches_archive):
# _SAMPLES pieces of _SAMPLE_BYTES, spread over it, the first and last among
# them. ~128 KiB of reads, so a reopen over the network stays quick.
_SAMPLES = 32
_SAMPLE_BYTES = 4096


def _end_records_size(is_zip64: bool) -> int:
    """Bytes _extract_cd_payload adds after the directory: the rebuilt end
    records (ZIP64 EOCD 56 + locator 20 + EOCD 22, or the EOCD alone)."""
    return 56 + _LOC64_SIZE + _EOCD_SIZE if is_zip64 else _EOCD_SIZE


def matches_archive(zip_path: str, case_dir: str):
    """Is the archive at *zip_path* still the one this case's .zcd was copied
    from? True, False, or None when it cannot be told (no .zcd, or the
    archive cannot be read: the open then goes on as before and fails where
    it reads).

    ASSUMPTIONS.md A-99 (owner, 2026-11-28): a different zip saved at the same path (a
    re-export under the same name) was opened from the old case's saved
    data, which never reads the zip. Checked by content, never by the zip's
    date modified (copying evidence can change that date): the directory's
    size, which fixes the .zcd's size, and _SAMPLES pieces of the
    directory compared byte for byte with the .zcd's copy. Reads only;
    nothing is written to the zip or the case folder."""
    zcd = cache_path(zip_path, case_dir)
    try:
        zcd_size = os.path.getsize(zcd)
    except OSError:
        return None
    try:
        zf = open(zip_path, 'rb')
    except OSError:
        return None
    with zf, open(zcd, 'rb') as cf:
        if cf.read(4) != _MAGIC:
            return None
        try:
            is_zip64, _vm, _vn, _et, _tot, cd_size, cd_offset = _cd_location(zf)
        except (zipfile.BadZipFile, OSError, struct.error):
            return False      # it was a readable zip when the case was made
        if zcd_size != len(_MAGIC) + cd_size + _end_records_size(is_zip64):
            return False
        if cd_size == 0:
            return True
        last = max(0, cd_size - _SAMPLE_BYTES)
        n = _SAMPLES if last else 1
        starts = sorted({last * k // max(1, n - 1) for k in range(n)})
        for start in starts:
            want = min(_SAMPLE_BYTES, cd_size - start)
            zf.seek(cd_offset + start)
            cf.seek(len(_MAGIC) + start)
            a = zf.read(want)
            if len(a) != want or a != cf.read(want):
                return False
    return True


# ── Load ──────────────────────────────────────────────────────────────────────

# In-memory memoization of load()'s own PARSED result, keyed by the real
# .zcd path (never bare zip_path -- the same archive can legitimately be
# opened into two different case_dirs in one session, each with its own
# .zcd file, and keying by zip_path alone would silently serve one case's
# parsed infolist to the other). Added 2026-09-15, found via direct user
# question ("do we not already have the data as part of the cache...")
# after profiling a real beach-ball report: the .zcd sidecar already
# avoids a NETWORK re-read of the central directory, but every call to
# load() was still re-parsing the same local bytes through
# zipfile.ZipFile() from scratch -- confirmed via cProfile to cost ~3.9s
# of pure CPU time for a real 830,298-entry archive. With 17+ independent
# call sites across this project (every keyword search, every "Interpret
# as SQL Record" click, every media thumbnail load with a fresh case_dir,
# every nested-archive extraction, ...), that cost was being paid over
# and over within a single session, not just once at load time.
# Invalidated by the real .zcd file's own (mtime, size) so a rebuilt
# cache is never served stale -- cheap to check (one os.stat) even on
# a cache hit. A memory tradeoff, not a free lunch: this keeps one
# 830k-entry ZipInfo list per distinct .zcd resident for the life of the
# process -- but every existing caller already independently builds and
# holds its own such list today (e.g. FastZipBrowser.self._zip_handle),
# so a single shared, memoized list is a wash at worst and a real
# reduction at best, not a new cost class.
#
# Each entry also keeps the {filename: ZipInfo} index zipfile itself builds
# while parsing (NameToInfo), so CachedZipView never has to rebuild one.
# Rebuilding it per view was ~0.3 s on a 700k-entry archive, paid once per
# nested archive extracted (found by SlowHens, KlasScripts/FFS-Explorer#2).
# Living here, it's invalidated together with the list it indexes.
_parsed_cache: dict[str, tuple[float, int, list, dict]] = {}


def load(zip_path: str, case_dir: str) -> list | None:
    """Return the archive's entries, or None if the cache is missing/corrupt.

    Since the file-index restructure the entries come from zip_index.py's
    mapped index (<zip>.ffsidx, built once from the .zcd, so the archive
    itself is not read again), not from parsing the .zcd with zipfile. They
    are zip_index.IndexEntry objects with the ZipInfo fields this app reads,
    identical entry for entry (names, capture names, offsets, sizes, CRC,
    flags, extra fields, dates; checked on all six test archives).

    Memoized in-memory per .zcd file for the life of the process — see
    _parsed_cache's own comment above for why this matters and how it's
    kept safe to invalidate."""
    path = cache_path(zip_path, case_dir)
    try:
        st = os.stat(path)
    except OSError:
        return None

    cached = _parsed_cache.get(path)
    if cached is not None and cached[0] == st.st_mtime and cached[1] == st.st_size:
        return cached[2]

    index = _open_index(zip_path, case_dir, path)
    if index is None:
        return None
    infos = _Entries(index)
    by_name = _NameIndex(index, infos)
    _parsed_cache[path] = (st.st_mtime, st.st_size, infos, by_name)
    _register_layout(zip_path, infos)
    return infos


def open_index(zip_path: str, case_dir: str):
    """The archive's mapped index (zip_index.ZipIndex), built first if
    needed; None when there is no usable .zcd yet. The caller closes it."""
    return _open_index(zip_path, case_dir, cache_path(zip_path, case_dir))


# Worker processes for building the index (zip_index.parse_directory); None:
# automatic (worker_counts, CPU-heavy). build_index_child sets it.
INDEX_PROCESSES: int | None = None


def _index_processes() -> int:
    if INDEX_PROCESSES:
        return INDEX_PROCESSES
    try:
        import worker_counts
        return worker_counts.auto_cpu()
    except Exception:
        return 1


def build_index_child(zip_path: str, case_dir: str, processes: int | None = None) -> None:
    """A child process's target: build the case's index (open_index) and
    close it. ZipMetadataWorker._build_zip_index runs it: built in the
    window's process it is ~20 s of Python on 2.19 million entries,
    competing with the window for Python's lock (2026-11-22)."""
    import child_priority
    child_priority.lower_this_process()   # the window is served first
    global INDEX_PROCESSES
    INDEX_PROCESSES = processes
    index = _open_index(zip_path, case_dir, cache_path(zip_path, case_dir), retry_offsets=True)
    if index is not None:
        index.close()


def _open_index(zip_path: str, case_dir: str, zcd_path: str, *, retry_offsets: bool = False):
    """The mapped index for this .zcd, built from it first when it is
    missing, older than the .zcd, or of an older format. None if the .zcd
    cannot be indexed (where zipfile would also have refused it)."""
    import zip_index
    path = zip_index.index_path(zip_path, case_dir)
    try:
        if (os.path.getmtime(path) >= os.path.getmtime(zcd_path)
                and zip_index.is_current(path, require_offsets=retry_offsets)):
            return zip_index.ZipIndex(path)
    except (OSError, zip_index.IndexError_, ValueError, KeyError):
        pass
    try:
        with open(zcd_path, 'rb') as fh:
            if fh.read(4) != _MAGIC:
                return None
            payload = fh.read()
        parsed = zip_index.parse_directory(payload, zcd_path=zcd_path, payload_file_off=len(_MAGIC),
                                           processes=_index_processes())
        parsed["data_offsets"], parsed["offsets_ready"] = _build_data_offset_column(zip_path, parsed)
        _suppress_identical_graykey_captures(zip_path, parsed)
        zip_index.write(parsed, path, hashlib.sha256(payload).hexdigest())
        return zip_index.ZipIndex(path)
    except (OSError, zip_index.IndexError_, UnicodeDecodeError):
        return None


class _Entries(Sequence):
    """The archive's entries as a list made on demand from the mapped index:
    entries[i] is zip_index.IndexEntry(index, i), built when asked for and not
    kept. A list of 2.54M IndexEntry objects held ~1.1 GB for the whole
    session (synthetic iPhone, 2026-11-18); an entry is ~2 us to make. Same
    order and the same fields as the list it replaces (an entry is a new
    object each time: compare entries by their fields, not with `is`)."""

    def __init__(self, index):
        self._index = index
        self._n = len(index)

    def __len__(self):
        return self._n

    def __getitem__(self, i):
        from zip_index import IndexEntry
        if isinstance(i, slice):
            return [IndexEntry(self._index, k) for k in range(*i.indices(self._n))]
        if i < 0:
            i += self._n
        if not 0 <= i < self._n:
            raise IndexError('entry index out of range')
        return IndexEntry(self._index, i)

    def __iter__(self):
        from zip_index import IndexEntry
        index = self._index
        return (IndexEntry(index, i) for i in range(self._n))


class _NameIndex(Mapping):
    """{name: entry} over the index's own name table: what zipfile's
    NameToInfo was, with the capture names (A-72), in the same order."""

    def __init__(self, index, infos):
        self._index = index
        self._infos = infos

    def __getitem__(self, name):
        i = self._index.find(name) if isinstance(name, str) else -1
        if i < 0:
            raise KeyError(name)
        return self._infos[i]

    def __contains__(self, name):
        return isinstance(name, str) and self._index.find(name) >= 0

    def __iter__(self):
        name = self._index.name           # an entry's filename is its index name
        return (name(i) for i in self._index.order)

    def __len__(self):
        return len(self._index.order)


# ── Paths stored more than once (ASSUMPTIONS.md A-72) ─────────────────────────
#
# GrayKey can write the same path twice — it collects key databases in an
# early pass, then again in its full file-system walk — and the two copies
# can differ (IOS18: Mail's Envelope Index-wal changed in the 54 s between
# them). zipfile's name index keeps only the last, so the earlier copy used
# to be invisible. Every copy but the last now gets its own name, which every
# reader in the app already handles as an ordinary separate file. The marker
# goes before the extension and before a -wal/-shm/-journal suffix, so the
# file type is kept and a capture's database and sidecars still share one
# base name — the SQLite viewer's "<db path> + '-wal'" lookup pairs capture 1
# with capture 1. The last copy keeps the real name (what the app always
# showed). A path written once keeps its name even if its database was
# written twice, so parsers never lose a sidecar. Folder entries are left
# alone. orig_filename keeps the stored name for offset arithmetic.

_SIDECAR_SUFFIXES = ('-wal', '-shm', '-journal')
_CAPTURE_MARKER_RE = re.compile(r' \[capture \d+ of \d+\]')


def capture_alias(name: str, k: int, n: int) -> str:
    """'dir/sms.db-wal' -> 'dir/sms [capture 1 of 2].db-wal'."""
    suffix = next((s for s in _SIDECAR_SUFFIXES if name.endswith(s)), '')
    base = name[:len(name) - len(suffix)]
    folder, slash, leaf = base.rpartition('/')
    stem, dot, ext = leaf.rpartition('.')
    if not dot or not stem:                 # no extension, or a dotfile
        stem, ext = leaf, ''
    else:
        ext = '.' + ext
    return f"{folder}{slash}{stem} [capture {k} of {n}]{ext}{suffix}"


def is_capture_alias(name: str) -> bool:
    return bool(_CAPTURE_MARKER_RE.search(name))


def capture_marker(name: str) -> str:
    """The ' [capture k of n]' marker in *name*, or '' if it has none."""
    m = _CAPTURE_MARKER_RE.search(name)
    return m.group(0) if m else ''


def annotate_captures(ui_metadata: dict) -> None:
    """Set metadata 'capture' = "k of n" on every copy of a repeated path,
    the last (real-named) copy included. Read back from the names
    _name_repeated_captures gave the earlier copies — ZipInfo has __slots__,
    so nothing else can carry it — which also means it survives the load
    snapshot unchanged."""
    for key in [k for k in ui_metadata if is_capture_alias(k)]:
        m = _CAPTURE_MARKER_RE.search(key)
        k, n = (int(x) for x in re.findall(r'\d+', m.group(0)))
        if ui_metadata[key] is not None:
            ui_metadata[key]['capture'] = f"{k} of {n}"
        main = ui_metadata.get(key[:m.start()] + key[m.end():])
        if main is not None:
            main['capture'] = f"{n} of {n}"


def _name_repeated_captures(infos: list, by_name: dict) -> None:
    copies: dict[str, list] = {}
    for info in infos:
        if not info.filename.endswith('/'):
            copies.setdefault(info.filename, []).append(info)
    for name, group in copies.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda i: i.header_offset)
        n = len(group)
        for k, info in enumerate(group, 1):
            if k == n:
                break
            alias = capture_alias(name, k, n)
            if alias in by_name:          # a real entry already has that name
                continue
            info.filename = alias
            by_name[alias] = info
        by_name[name] = group[-1]


def _suppress_identical_graykey_captures(zip_path, parsed):
    """Show one copy of each GrayKey file or matched SQLite capture set."""
    from adapters.graykey import _find_gk_block, recorded_sha256
    from zip_entry import ZipEntry
    from zip_index import _hash_table

    capture_groups = parsed["capture_groups"]
    if not capture_groups:
        return
    index = _OffsetColumns(parsed)
    if not any(_find_gk_block(index.extra(i)) for i in range(min(20, len(index)))):
        return
    cols = parsed["cols"]
    pool = parsed["names"]
    order = parsed["order"]

    def name_at(i):
        start = cols["name_start"][i]
        return pool[start:start + cols["name_len"][i]].decode("utf-8", "surrogatepass")

    sidecars = {}
    for i in order:
        name = name_at(i)
        if name.endswith(_SIDECAR_SUFFIXES):
            database = name.rsplit('-', 1)[0]
            if database in capture_groups:
                sidecars.setdefault(database, set()).add(name)

    def digest_at(i):
        recorded = recorded_sha256(index.extra(i))
        if recorded is not None:
            return recorded
        info = zipfile.ZipInfo(name_at(i))
        info.header_offset = cols["header_offset"][i]
        info.file_size = cols["file_size"][i]
        info.compress_size = cols["compress_size"][i]
        info.compress_type = cols["compress_type"][i]
        info.flag_bits = cols["flag_bits"][i]
        info.CRC = cols["crc"][i]
        with ZipEntry(zip_path, info.filename, info).open() as source:
            return hashlib.file_digest(source, "sha256").digest()

    suppressed = {}
    for base, copies in capture_groups.items():
        # A repeated -wal/-shm/-journal is compared with its database's
        # captures; one whose database was stored once is a file on its own.
        if base.endswith(_SIDECAR_SUFFIXES) and base.rsplit('-', 1)[0] in capture_groups:
            continue
        # Only the sidecars stored more than once take part. One stored once
        # (GrayKey writes most -shm files only in its second pass, A-72) keeps
        # its real name and stays; hiding identical earlier copies of the
        # others loses no bytes.
        companion_paths = sorted(p for p in sidecars.get(base, ()) if p in capture_groups)
        companions = [capture_groups[name] for name in companion_paths]
        db_names = [name_at(i) for i in copies]
        # Repeated sidecars must pair one to one with the database's captures
        # (same count, same capture numbers); otherwise keep every copy.
        if any([name_at(i) for i in members] != [db_name + path[len(base):] for db_name in db_names]
               for path, members in zip(companion_paths, companions, strict=True)):
            continue
        captures = list(zip(copies, *companions, strict=True))
        candidates = {}
        for capture in reversed(captures):
            signature = tuple((cols["file_size"][i], cols["crc"][i]) for i in capture)
            candidates.setdefault(signature, []).append(capture)
        for group in candidates.values():
            if len(group) < 2:
                continue
            seen = {}
            for capture in group:
                try:
                    signature = tuple(digest_at(i) for i in capture)
                except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error):
                    continue
                if signature in seen:
                    suppressed.update(zip(capture, seen[signature], strict=True))
                else:
                    seen[signature] = capture
    if not suppressed:
        return

    # Resolve data offsets before removing entries: the layout estimator needs
    # all physical neighbours, including copies that will be hidden.
    keep = [i for i in range(len(index)) if i not in suppressed]
    remap = {i: new for new, i in enumerate(keep)}
    by_name = {name_at(i): remap[i] for i in order if i in remap}
    parsed["capture_links"] = {name_at(i): remap[target] for i, target in suppressed.items()}
    parsed["order"] = array("I", by_name.values())
    parsed["table"] = _hash_table(by_name)
    for name, column in parsed["cols"].items():
        parsed["cols"][name] = array(column.typecode, (column[i] for i in keep))
    offsets = parsed["data_offsets"]
    parsed["data_offsets"] = array("Q", (offsets[i] for i in keep))


def _name_index(infos: list[zipfile.ZipInfo]) -> dict:
    """{filename: ZipInfo} for *infos* — the one load() already holds when
    *infos* is its memoized list (every real caller), else built fresh."""
    for cached in _parsed_cache.values():
        if cached[2] is infos:
            return cached[3]
    return {i.filename: i for i in infos}


# ── CachedZipView ─────────────────────────────────────────────────────────────

class CachedZipView:
    """zipfile.ZipFile-compatible view backed by a loaded .zcd infolist.

    Metadata operations (infolist, namelist, getinfo) never touch the network
    file.  Data reads (open) use ZipEntry's direct header_offset seek so that
    entries also avoid re-reading the central directory; a compressed one is
    inflated from its own offset (rare in FFS archives).
    """

    def __init__(self, zip_path: str, infos: list[zipfile.ZipInfo]) -> None:
        self._zip_path = zip_path
        self._infos    = infos
        self._by_name  = _name_index(infos)

    # ── ZipFile-compatible metadata interface ─────────────────────────────────

    def infolist(self) -> list[zipfile.ZipInfo]:
        return self._infos

    def namelist(self) -> list[str]:
        return list(self._by_name)

    def getinfo(self, name: str) -> zipfile.ZipInfo:
        return self._by_name[name]

    def has_file(self, name: str) -> bool:
        """getinfo(name) exists and is not a folder entry, without making
        the entry: a found entry's filename is *name* itself, and is_dir()
        is a trailing "/"."""
        return name in self._by_name and not name.endswith('/')

    # ── Data reads ────────────────────────────────────────────────────────────

    def open(self, name_or_info) -> io.IOBase:
        """Return a readable BytesIO for the entry via ZipEntry's direct seek."""
        from zip_entry import ZipEntry
        info = (self._by_name[name_or_info]
                if isinstance(name_or_info, str) else name_or_info)
        entry = ZipEntry(self._zip_path, info.filename, info)
        return io.BytesIO(entry.read())

    # ── Context manager ───────────────────────────────────────────────────────

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


# ── Data offset resolution ────────────────────────────────────────────────────
#
# An entry's data starts at header_offset + 30 + local name length + local
# extra length — and the local extra length is NOT the central directory's.
# They differ by the ZIP64 block: any FFS zip over 4 GiB stores the real
# header offset of every entry past the 4 GiB mark in a CD ZIP64 block the
# local header doesn't have, so a single archive-wide "CD→local delta"
# (this function's old approach, probed from 5 random entries) was wrong
# for one whole group — keyword hits highlighted 12 bytes off, header scans
# read the wrong 16 bytes, exports shifted. Found by SlowHens
# (KlasScripts/FFS-Explorer#2), whose fix probed per ZIP64 group; that
# still trusted a random 5-entry sample, so a group mixing local-header
# shapes the CD can't see could still go wrong — and nondeterministically.
#
# Instead, the layout is read off the sidecar itself. Entries are stored
# back to back (sorted by header_offset), so for every entry
#     next_header_offset = data_offset + compress_size + trailer
# where data_offset = header_offset + 30 + name length + LOCAL extra length,
# and "trailer" is whatever the tool writes after the data: nothing, or a
# data descriptor (flag bit 3) the acquisition tool appends because it
# streams each file before knowing its CRC and size. Measured on real FFS
# zips (2026-10-20, ASSUMPTIONS.md A-15): Cellebrite writes a 24-byte ZIP64
# descriptor after EVERY entry; GrayKey writes a 16-byte descriptor followed
# by the file's own SHA-256 (48 bytes), or SHA-256 + SHA-1 + MD5 (84 bytes),
# on most entries. Both unknowns are learned per archive, then CHECKED
# against each other for every entry:
#   * the local extra length = the CD's own extra length + a delta that
#     depends only on the CD ZIP64 block's length (the local header lacks
#     the CD's header-offset field; Cellebrite's local header carries its
#     own ZIP64 sizes block) — one delta per ZIP64-block length;
#   * the trailer length — one per "has a data descriptor" class.
# Given the delta, the trailer an entry implies is exact; the entry is
# derived only if that equals the learned trailer for its class. Anything
# else — an unexpected local-header shape, a gap, a different descriptor
# size (a >4 GiB file's ZIP64 descriptor) — shows up as a trailer mismatch
# and is read from the entry's own local header instead (what ZipEntry does
# on every read anyway). Also read from their headers: the last entry (the
# .zcd doesn't keep the real CD start offset) and any entry whose stored
# name length can't be reproduced.
#
# Learned ONCE per archive per session from real local headers: the first
# and last entry plus an even spread of every (ZIP64-block length,
# descriptor) group, and an even spread of the whole archive. A group whose
# sample shows more than one delta, or a class with more than one trailer
# length, is never derived — slower for those entries, never wrong. The
# only way a derived offset can be wrong is two independent anomalies on
# the SAME entry cancelling exactly (an unseen header shape AND an unseen
# trailer size differing by the same number of bytes); none of 2.16 million
# real entries checked showed even one.

_SAMPLE_SPREAD = 64      # evenly spaced entries across the whole archive
_SAMPLE_PER_GROUP = 16   # evenly spaced per (ZIP64 length, descriptor) group


class _Layout:
    __slots__ = ('offsets', 'infos', 'trusted', 'delta_by_zip64', 'trailer_by_dd')

    def __init__(self, offsets, infos):
        self.offsets = offsets   # sorted array('Q') of every header_offset
        self.infos   = infos     # the full list it came from (for learning)
        self.trusted = None      # None = not yet learned, then True/False
        self.delta_by_zip64: dict[int, int] = {}   # CD ZIP64 block length -> local-CD extra delta
        self.trailer_by_dd: dict[bool, int] = {}   # has data descriptor -> bytes after the data


_layouts: dict[str, _Layout] = {}


def _layout_key(zip_path: str) -> str:
    return os.path.normcase(os.path.abspath(zip_path))


def _strictly_increasing(offs, chunk: int = 10_000) -> bool:
    """offs[k] < offs[k + 1] for every k, compared in C a chunk at a time
    (map(operator.lt) over two slices) with a pause between chunks. The
    plain Python loop over 2.9 million offsets kept the case-open worker
    busy about a second beside the window at a first open (2026-12-06)."""
    import operator
    import time
    n = len(offs)
    for lo in range(0, max(0, n - 1), chunk):
        hi = min(n - 1, lo + chunk)
        if not all(map(operator.lt, offs[lo:hi], offs[lo + 1:hi + 1])):
            return False
        time.sleep(0)
    return True


def _register_layout(zip_path: str, infos: list[zipfile.ZipInfo]) -> None:
    """Record the header-offset layout of a FULL infolist (load() only —
    a subset would make neighbouring entries look adjacent)."""
    if isinstance(infos, _Entries):
        offs = array('Q')
        offs.frombytes(infos._index.header_offset.tobytes())   # the index's own column
    else:
        offs = array('Q', (i.header_offset for i in infos))
    # A central directory lists entries in offset order, so the offsets are
    # normally already sorted and distinct: checked in a plain loop, which
    # lets other threads run. One sorted() of IOS17's 830k offsets held the
    # GIL 0.26 s (2026-11-03); it is still used when the check fails.
    if not _strictly_increasing(offs):
        offs = array('Q', sorted(set(offs)))
    _layouts[_layout_key(zip_path)] = _Layout(offs, infos)


def _name_len(info: zipfile.ZipInfo) -> int:
    """Byte length of the name as stored. An index entry carries it
    (stored_name_len), whatever the name decodes to (A-80). For a ZipInfo:
    UTF-8 when general-purpose bit 11 is set, else cp437 (what zipfile
    decoded it with). -1 if the stored bytes can't be reproduced."""
    stored_len = getattr(info, 'stored_name_len', None)
    if stored_len is not None:
        return stored_len
    name = getattr(info, 'orig_filename', None) or info.filename   # the stored name
    if name.isascii():
        return len(name)        # same bytes in either encoding — the common case
    enc = 'utf-8' if info.flag_bits & 0x800 else 'cp437'
    try:
        return len(name.encode(enc, errors='surrogatepass'))
    except UnicodeEncodeError:
        return -1


def _zip64_len(extra: bytes) -> int:
    """Length of the ZIP64 (0x0001) block's data in an extra field, 0 if
    absent. -1 if the extra field is malformed (never derived)."""
    off = 0
    n = len(extra)
    while off + 4 <= n:
        tag, size = struct.unpack_from('<HH', extra, off)
        if tag == 0x0001:
            return size
        off += 4 + size
    return 0 if off == n else -1


def _local_data_offset(fh, header_offset: int) -> int:
    fh.seek(header_offset)
    header = fh.read(30)
    if len(header) != 30 or header[:4] != b'PK\x03\x04':
        raise OSError(f"Invalid ZIP local header at {header_offset}")
    fname_len, extra_len = struct.unpack_from('<HH', header, 26)
    return header_offset + 30 + fname_len + extra_len


def _header_offset_read(fh, info: zipfile.ZipInfo) -> int:
    return _local_data_offset(fh, info.header_offset)


def _learn_sample(infos) -> tuple[list, dict]:
    """The entries _learn_layout reads, and {header_offset: the next
    entry's header_offset} for them. Works on index rows when *infos* is
    the mapped index (_Entries), so only the sampled entries are made; the
    same picks, in the same way, as the list version below."""
    if not isinstance(infos, _Entries):
        order = sorted(infos, key=lambda i: i.header_offset)
        nxt = {a.header_offset: b.header_offset for a, b in zip(order, order[1:])}
        picks: dict[int, zipfile.ZipInfo] = {}

        def spread(seq, k):
            n = len(seq)
            for s in range(min(k, n)):
                info = seq[(s * (n - 1)) // max(k - 1, 1)]
                picks[info.header_offset] = info

        spread(order, _SAMPLE_SPREAD)
        groups: dict[tuple, list] = {}
        for info in order:
            groups.setdefault((_zip64_len(info.extra), bool(info.flag_bits & 0x08)), []).append(info)
        for group in groups.values():
            picks[group[0].header_offset] = group[0]
            picks[group[-1].header_offset] = group[-1]
            spread(group, _SAMPLE_PER_GROUP)
        return list(picks.values()), {o: nxt[o] for o in picks if o in nxt}

    index = infos._index
    hdr, flags = index.header_offset, index.flag_bits
    order = sorted(range(len(index)), key=hdr.__getitem__)     # stable: ties keep index order
    offs = array('Q', (hdr[r] for r in order))
    rows: dict[int, int] = {}                                   # header_offset -> row, last write wins

    def spread(seq, k):
        n = len(seq)
        for s in range(min(k, n)):
            r = seq[(s * (n - 1)) // max(k - 1, 1)]
            rows[hdr[r]] = r

    spread(order, _SAMPLE_SPREAD)
    groups: dict[tuple, list] = {}
    for r in order:
        ex = index.extra(r)
        groups.setdefault((_zip64_len(ex), bool(flags[r] & 0x08)), []).append(r)
    for group in groups.values():
        rows[hdr[group[0]]] = group[0]
        rows[hdr[group[-1]]] = group[-1]
        spread(group, _SAMPLE_PER_GROUP)
    # what {a.off: b.off for a, b in zip(order, order[1:])} gives for an
    # offset: the entry after the LAST position holding it that has a next
    n = len(offs)
    nxt = {}
    for o in rows:
        j = bisect_right(offs, o) - 1
        if j == n - 1:
            j -= 1
        if j >= 0 and offs[j] == o:
            nxt[o] = offs[j + 1]
    return [index.entry(r) for r in rows.values()], nxt


def _learn_layout(fh, layout: _Layout) -> bool:
    """Read real local headers for a deterministic sample and record, per
    group, the one delta / trailer length they show (see the section
    comment). Returns False when nothing usable was learned."""
    picked, nxt = _learn_sample(layout.infos)

    deltas: dict[int, set] = {}
    trailers: dict[bool, set] = {}
    for info in picked:
        z64 = _zip64_len(info.extra)
        name_len = _name_len(info)
        if z64 < 0 or name_len < 0:
            continue
        try:
            data_off = _header_offset_read(fh, info)
        except OSError:
            continue                                  # a damaged header teaches nothing
        deltas.setdefault(z64, set()).add(
            data_off - info.header_offset - 30 - name_len - len(info.extra))
        if info.header_offset in nxt:
            trailers.setdefault(bool(info.flag_bits & 0x08), set()).add(
                nxt[info.header_offset] - data_off - info.compress_size)
    layout.delta_by_zip64 = {k: next(iter(v)) for k, v in deltas.items() if len(v) == 1}
    layout.trailer_by_dd = {k: next(iter(v)) for k, v in trailers.items()
                            if len(v) == 1 and next(iter(v)) >= 0}
    return bool(layout.delta_by_zip64 and layout.trailer_by_dd)


class _OffsetColumns:
    """The parsed central-directory columns needed to sample local headers."""

    def __init__(self, parsed):
        self._cols = parsed["cols"]
        self._extras = parsed["extras"]
        self.header_offset = self._cols["header_offset"]
        self.flag_bits = self._cols["flag_bits"]

    def __len__(self):
        return len(self.header_offset)

    def extra(self, i):
        start = self._cols["extra_start"][i]
        return self._extras[start:start + self._cols["extra_len"][i]]

    def entry(self, i):
        from types import SimpleNamespace
        return SimpleNamespace(header_offset=self.header_offset[i], flag_bits=self.flag_bits[i],
                               compress_size=self._cols["compress_size"][i],
                               stored_name_len=self._cols["stored_name_len"][i], extra=self.extra(i))


def _derive_data_offset(layout, header, name_len, extra, flags, compressed_size):
    trailer = layout.trailer_by_dd.get(bool(flags & 0x08))
    delta = layout.delta_by_zip64.get(_zip64_len(extra) if extra else 0)
    if trailer is None or delta is None or name_len < 0:
        return 0
    local_extra = len(extra) + delta
    data_offset = header + 30 + name_len + local_extra
    k = bisect_right(layout.offsets, header)
    if (0 <= local_extra <= 0xFFFF and k < len(layout.offsets)
            and layout.offsets[k] - data_offset - compressed_size == trailer):
        return data_offset
    return 0


def _build_data_offset_column(zip_path, parsed):
    index = _OffsetColumns(parsed)
    cols = parsed["cols"]
    data_offsets = array("Q", [0]) * len(index)
    headers = index.header_offset
    if not headers:
        return data_offsets, True
    order = range(len(index))
    if any(headers[i] > headers[i + 1] for i in range(len(index) - 1)):
        order = sorted(order, key=headers.__getitem__)
    neighbours = headers if isinstance(order, range) else array("Q", (headers[i] for i in order))
    layout = _Layout(neighbours, _Entries(index))
    ready = True
    try:
        with open(zip_path, "rb") as fh:
            try:
                learned = _learn_layout(fh, layout)
            except OSError:
                learned = False
            for i in order:
                if cols["compress_type"][i] != zipfile.ZIP_STORED or not cols["file_size"][i]:
                    continue
                header = headers[i]
                offset = (_derive_data_offset(layout, header, cols["stored_name_len"][i],
                                              index.extra(i), index.flag_bits[i],
                                              cols["compress_size"][i]) if learned else 0)
                if not offset:
                    try:
                        offset = _local_data_offset(fh, header)
                    except OSError:
                        ready = False
                        continue
                data_offsets[i] = offset
    except OSError:
        ready = False  # zero marks offsets unavailable, which search reports as incomplete
    return data_offsets, ready


def probe_delta(zip_path: str, infos: list[zipfile.ZipInfo]) -> None:
    """Obsolete — offsets are derived from the sidecar layout now. Kept so
    existing callers (and snapshots that stored its result) keep working;
    compute_data_offsets() ignores whatever they pass back in."""
    return None


def compute_data_offsets(
    zip_path: str,
    infos: list[zipfile.ZipInfo],
    delta=None,
) -> dict[str, int]:
    """Return {filename: data_offset} for each ZipInfo in *infos*.

    Pure arithmetic over the sidecar layout for nearly every entry (see the
    section comment above); the rest are read from their own local headers.
    *delta* is accepted for backward compatibility and ignored."""
    if not infos:
        return {}

    layout = _layouts.get(_layout_key(zip_path))
    result: dict[str, int] = {}
    unresolved: list[zipfile.ZipInfo] = []
    try:
        with open(zip_path, 'rb') as fh:
            if layout is not None and layout.trusted is None:
                layout.trusted = _learn_layout(fh, layout)
                if not layout.trusted:
                    print(f"[zip_cd_cache] no consistent layout learned for {zip_path} "
                          "— reading every local header (correct, just slower)")
            if layout is not None and layout.trusted:
                for info in infos:
                    data_off = _derive_data_offset(
                        layout, info.header_offset, _name_len(info), info.extra,
                        info.flag_bits, info.compress_size)
                    if data_off:
                        result[info.filename] = data_off
                    else:
                        unresolved.append(info)
            else:
                unresolved = list(infos)
            for info in sorted(unresolved, key=lambda i: i.header_offset):
                # One damaged local header leaves only that file out (the
                # caller sees it missing), never the rest of the batch.
                try:
                    result[info.filename] = _header_offset_read(fh, info)
                except OSError:
                    continue
    except OSError:
        pass
    return result


# ── CD hash ───────────────────────────────────────────────────────────────────

def sidecar_hash(zip_path: str, case_dir: str) -> str | None:
    """Return SHA-256 of the existing .zcd sidecar, or None if absent/unreadable."""
    zcd = cache_path(zip_path, case_dir)
    try:
        h = hashlib.sha256()
        with open(zcd, 'rb') as f:
            f.read(4)   # skip magic
            # in pieces: one read of the whole file held a worker in one
            # call long enough to stall the window (v0.50.152 test)
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return None


def extract_cd_hash(zip_path: str) -> str | None:
    """Return SHA-256 of the CD extracted directly from zip_path (no sidecar).

    Returns None if the archive has no seekable central directory (e.g. it is
    corrupted or truncated) or if the file cannot be read.
    """
    try:
        return hashlib.sha256(_extract_cd_payload(zip_path)).hexdigest()
    except Exception:
        return None


def compute_hash(zip_path: str, case_dir: str) -> str | None:
    """Return SHA-256 of the CD payload — sidecar first, raw ZIP fallback."""
    h = sidecar_hash(zip_path, case_dir)
    return h if h is not None else extract_cd_hash(zip_path)
