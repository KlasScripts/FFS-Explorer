"""Process Case's stages as plain functions, without Qt.

Each stage that Process Case runs (header scan, archive unpacking, LevelDB
indexing, the embedded-media sweep, EXIF/video metadata, duplicate
detection, the integrity hash) is one function here. It reads the case
from the case folder and the archive, saves its own results, and reports
through plain callbacks: *progress* (paced, at most one call per
off_window.Pace interval, the last always given) and *cancel_check* (a
callable returning True when the stage should stop).

The window's QThread workers (ffs-explorer.py) only call these and turn
the callbacks into signals. Kept free of Qt so the same code can run in a
child process, away from the window's Python lock (the plan of
2026-12-07: up to 78 s of frozen window on a 300k-picture case while the
sweep and duplicate detection ran in the window's process).

Also here, for the same reason: the helpers the stages share (candidate
lists, archive discovery), and Qt-free versions of what the window
worked out for Process Case from its own state (the unpacked and
embedded files for the EXIF stage, the LevelDB folders still to index and
their plan, which later stages a stage's result makes due again).
ffs-explorer.py imports the helpers under the same names.
"""
from __future__ import annotations

import parent_watch
import hashlib
import os
import time
import zipfile
from contextlib import closing
from datetime import datetime, timezone

import duplicate_scan
import embedded_media_skip_list
import header_scan as header_magic   # the module; header_scan() below is the stage
import media_metadata_scan
import nested_archive
import off_window
import startup_log
import webkit_cache
from db_utils import (_open_cache_db, _open_results_db, must_save,
                      save_blob, load_blob,
                      save_header_types, load_header_types,
                      save_media_metadata, save_duplicate_files,
                      start_run_log, complete_run_log, load_last_run,
                      load_nested_archives, load_nested_archive_entries,
                      load_embedded_media_hits, load_cache_record_sources,
                      replace_embedded_media_hits, save_cache_record_sources,
                      save_processing_registry_entries, processed_ui_paths,
                      NOT_PROCESSED, not_fully_processed,
                      indexed_leveldb_folders, save_case_setting, load_case_setting)
from file_table import fields_of as _ft_fields_of
from file_types import _get_file_type
from header_counts import _header_candidate_matches
from zip_cd_cache import (CachedZipView, load as _cd_cache_load,
                          compute_data_offsets as _compute_data_offsets)

# Worker counts (Preferences ▸ Performance, worker_counts.py, A-98), set by
# app_prefs.py's _apply_worker_processes and read when a stage starts.
# CPU-heavy: the embedded-media sweep and LevelDB indexing. Disk-heavy:
# duplicate hashing. In the stage-host child, a CPU stage running beside
# duplicate hashing does not also start a full pool of CPU_PROCESSES:
# stage_host.PoolBudget gives the two one budget of max(CPU, DISK).
CPU_PROCESSES = max(1, min(8, (os.cpu_count() or 2) - 1))
DISK_PROCESSES = 4

# Run types in run_log (caseresults.db)
RUN_TYPE_HEADER = 'header_scan'
RUN_TYPE_DEDUP = 'duplicate_detection'
RUN_TYPE_MEDIA_METADATA = 'media_metadata'

_MEDIA_METADATA_TYPES = ('Picture', 'Graphic', 'Video')


class StageSkipped(Exception):
    """The stage could not run at all; the message says why."""


def _never() -> bool:
    return False


# ── Shared helpers ──────────────────────────────────────────────────────────

def _build_cached_zip_view(zip_path: str, case_dir: str) -> "CachedZipView | None":
    """A CachedZipView from the case's .zcd sidecar, or None when there is
    none. A plain function, so it can build the window's handle off the GUI
    thread too (_get_zip_handle reads the resulting Future)."""
    infos = _cd_cache_load(zip_path, case_dir)
    return CachedZipView(zip_path, infos) if infos is not None else None


def _copy_metadata(ui_metadata: dict) -> dict:
    """A copy of ui_metadata made off the GUI thread, which may add
    unpacked files to it meanwhile: retried if it changed mid-copy."""
    if hasattr(ui_metadata, 'table'):    # a file_table.FileList: shares the mapped file
        return ui_metadata.copy()
    for _ in range(5):
        try:
            return dict(ui_metadata)
        except RuntimeError:     # "dictionary changed size during iteration"
            time.sleep(0.01)
    return dict(ui_metadata)


def _save_header_types_now(case_dir, types: dict, what: str) -> None:
    """Header types saved by the thread that found them, never by the
    window (A-101: a save grows with the case). A single-file rescan and
    the gzip types of unpacked archives save here before telling the
    window, which only merges them into _header_type_overrides
    (_apply_header_types). A failure is only logged: neither is a stage
    recorded as complete, and gzip types are worked out again
    (_gzip_archive_types). The header scan itself uses must_save."""
    if not types or not case_dir:
        return
    try:
        with closing(_open_cache_db(case_dir)) as db:
            save_header_types(db, types)
    except Exception as exc:
        startup_log.message('WARNING', f'{what}: header types not saved ({exc})')


_EXTRACTABLE_TYPES = {'Archive', 'Compressed'}

# Modern Office/iWork documents are ZIP containers, so they can be extracted
# like nested archives — that is what makes their inner XML keyword-searchable.
# Legacy .doc/.xls/.ppt are OLE2, not zip, and stay out.
_ZIP_DOCUMENT_EXTENSIONS = {'.docx', '.xlsx', '.pptx',
                            '.pages', '.numbers', '.key'}


def _is_extractable(name: str, ft: str) -> bool:
    """True if the file can go through nested-archive extraction."""
    return (ft in _EXTRACTABLE_TYPES or
            os.path.splitext(name)[1].lower() in _ZIP_DOCUMENT_EXTENSIONS)


def _classify_archive(ui_path: str, ffs_adapter) -> str:
    """Return the top-level category for an archive ui_path.

    Android returns: 'AndroidApp', 'AndroidMedia'
    iOS returns:     'SMS', 'Mail', 'Files', 'App'
    """
    if ffs_adapter.format == ffs_adapter.FORMAT_ZIP_EXTRAS:
        return 'AndroidMedia' if ui_path.startswith('data/media/') else 'AndroidApp'
    # GrayKey can hold an Android device — check Android paths before iOS paths
    if ffs_adapter.format == ffs_adapter.FORMAT_GRAYKEY:
        if ui_path.startswith('data/data/'):
            return 'AndroidApp'
        if ui_path.startswith('data/media/'):
            return 'AndroidMedia'
    pv = 'private/var/' if ffs_adapter.format == ffs_adapter.FORMAT_GRAYKEY else ''
    lib = pv + 'mobile/Library/'
    if ui_path.startswith(lib + 'SMS/Attachments/'):
        return 'SMS'
    if ui_path.startswith(lib + 'Mail/'):
        return 'Mail'
    if ui_path.startswith(lib + 'Mobile Documents/'):
        return 'Files'
    return 'App'


def _discover_all_archives(
    ui_metadata: dict,
    ffs_adapter,
    header_type_overrides: dict,
    unscoped: bool = False,
) -> list[dict]:
    """Return all archives across container + Library paths — or, when
    *unscoped* is True, across the ENTIRE archive regardless of folder.

    *unscoped* is only meaningful once a Tier 3 header scan has already
    classified every file's real type (see TODO.md item 21): the normal
    `archive_discovery_folders()` restriction exists purely to bound
    COST for the folder-scoped tiers, but once Tier 3 has already paid
    that cost for the whole archive, re-applying the same folder filter
    here would silently hide an embedded archive Tier 3 already found
    outside the normal app/user-accessible areas — a real, previously-
    unnoticed mismatch between what the scan knows and what this
    discovery step surfaced. No extra I/O either way — this only changes
    which cached `header_type_overrides` entries are considered.

    Each entry: {'ui_path', 'category', 'file_type', 'mtime'}
    mtime is nanoseconds since epoch (0 if unknown).
    """
    scan_roots = None if unscoped else tuple(ffs_adapter.archive_discovery_folders())
    excludes = () if unscoped else tuple(ffs_adapter.scan_excludes())
    ignored = None if unscoped else ffs_adapter.ignore_test()   # the shared ignore list
    results = []
    for ui_path in ui_metadata:          # paths first: the entry only for a match
        if scan_roots is not None and not ui_path.startswith(scan_roots):
            continue
        if excludes and ui_path.startswith(excludes):
            continue
        if ignored is not None and ignored(ui_path):
            continue
        name = ui_path.rsplit('/', 1)[-1]
        ft = _get_file_type(name)
        if ft == 'Other':
            ft = header_type_overrides.get(ui_path, 'Other')
        if not _is_extractable(name, ft):
            continue
        category = _classify_archive(ui_path, ffs_adapter)
        meta = ui_metadata.get(ui_path)
        mtime = meta.get('mtime', 0) if isinstance(meta, dict) else 0
        results.append({'ui_path': ui_path, 'category': category,
                        'file_type': ft, 'mtime': mtime})
    return results


def discover_archives(case_dir, ui_metadata: dict, ffs_adapter, unscoped: bool = False) -> list[dict]:
    """_discover_all_archives with the case's saved header types, read here
    (on the stage's own thread or process): read on the window's thread
    they froze it 0.5-0.6 s on IOS17 (2026-12-08)."""
    overrides = {}
    if case_dir:
        try:
            with closing(_open_cache_db(case_dir)) as db:
                overrides = load_header_types(db)
        except Exception:
            pass
    return _discover_all_archives(ui_metadata, ffs_adapter, overrides, unscoped=unscoped)


def _collect_nested_archive_candidates(
    ui_metadata: dict,
    ffs_adapter,
    header_type_overrides: dict,
) -> list[str]:
    """Return ui_paths of Archive- or Compressed-type files in app data scan folders.

    Covers iOS (mobile/Containers/) and Android (data/data/) paths via
    scan_folders(). Type is determined by extension (_get_file_type) or,
    for extensionless files, by the header scan result in header_type_overrides.
    'Archive' = ZIP containers; 'Compressed' = gzip/bzip2/xz streams.
    """
    scan_roots = tuple(ffs_adapter.scan_folders())
    excludes = tuple(ffs_adapter.scan_excludes())
    ignored = ffs_adapter.ignore_test()          # the shared ignore list
    results = []
    for ui_path in ui_metadata:
        if not ui_path.startswith(scan_roots):
            continue
        if excludes and ui_path.startswith(excludes):
            continue
        if ignored is not None and ignored(ui_path):
            continue
        name = ui_path.rsplit('/', 1)[-1]
        ft   = _get_file_type(name)
        if ft == 'Other':
            ft = header_type_overrides.get(ui_path, 'Other')
        if not _is_extractable(name, ft):
            continue
        results.append(ui_path)
    return results


def _resolve_file_candidates(
    zip_path: str,
    ui_paths: list,
    ffs_adapter,
    z=None,
    delta: int | None = None,
) -> list[tuple[str, int, int]]:
    """Return [(ui_path, data_offset, file_size)] for the given ui_paths.

    *z* must be supplied (a CachedZipView, backed by the local .zcd
    cache) — deliberately no raw-zipfile fallback on the main archive
    when it isn't, per this project's own standing Convention. Returns
    [] honestly rather than opening the main archive directly; every
    real caller either already has a case_dir-backed CachedZipView to
    pass, or has been fixed to build one rather than relying on this
    function's own former fallback.
    """
    if not ui_paths or z is None:
        return []
    candidates: list[tuple[str, int, int]] = []
    resolve = ffs_adapter.resolve
    target_infos = []
    target_meta: dict[str, tuple[str, int]] = {}  # filename → (ui_path, file_size)
    for ui_path in ui_paths:
        try:
            info = z.getinfo(resolve(ui_path))
            target_infos.append(info)
            target_meta[info.filename] = (ui_path, info.file_size)
        except KeyError:
            pass
    offsets = _compute_data_offsets(zip_path, target_infos, delta=delta)
    for filename, data_offset in offsets.items():
        ui_path, file_size = target_meta[filename]
        candidates.append((ui_path, data_offset, file_size))
    return candidates


def _collect_header_candidates(
    zip_path: str,
    ui_metadata: dict,
    ffs_adapter,
    z=None,
    delta: int | None = None,
    tier: int = 1,
) -> list[tuple[str, int, int]]:
    """Return [(ui_path, data_offset, file_size)] that qualify for a header
    read under *tier* — see _header_candidate_matches for the three tiers."""
    scan_folders = tuple(ffs_adapter.scan_folders())
    excludes = tuple(ffs_adapter.scan_excludes())
    targets = [
        ui_path for ui_path in ui_metadata
        if _header_candidate_matches(ui_path, scan_folders, tier, excludes)
    ]
    return _resolve_file_candidates(zip_path, targets, ffs_adapter, z=z, delta=delta)


def _header_copy_map(candidates, ui_metadata: dict, ffs_adapter, z) -> dict:
    """{copy: representative} among header-scan *candidates* proven
    byte-identical without reading them (duplicate_scan.proven_copies:
    same size and CRC-32, plus the same GrayKey SHA-256 or the same
    trusted inode). Metadata only (z.getinfo, the .zcd index). {} when *z*
    is None."""
    if z is None or not candidates:
        return {}
    resolve = ffs_adapter.resolve
    members = []
    for ui_path, _off, _size in candidates:
        try:
            info = z.getinfo(resolve(ui_path))
        except KeyError:
            continue
        if info.is_dir():
            continue
        meta = ui_metadata.get(ui_path) or {}
        members.append((ui_path, info.file_size, info.CRC,
                        meta.get('inode') or 0, meta.get('devid') or 0,
                        meta.get('sha256', '') or ''))
    return duplicate_scan.proven_copies(members, inode_trusted=ffs_adapter.inode_trusted)


def _scan_headers_once_per_copy(zip_path, candidates, copy_of: dict,
                                progress_cb=None, cancel_check=None) -> dict:
    """header_magic.scan_entries, reading each set of proven-identical
    copies once (*copy_of* from _header_copy_map): every copy gets its
    representative's result under its own path. A copy that is not proven
    identical is not in *copy_of* and is read itself."""
    wanted = {c[0] for c in candidates}
    copy_of = {c: r for c, r in copy_of.items() if c in wanted and r in wanted}
    reps = [c for c in candidates if c[0] not in copy_of]
    results = header_magic.scan_entries(zip_path, reps, progress_cb=progress_cb,
                                       cancel_check=cancel_check)
    for copy, rep in copy_of.items():
        if rep in results:
            results[copy] = results[rep]
    return results


def _collect_media_metadata_candidates(
    zip_path: str,
    ui_metadata: dict,
    ffs_adapter,
    header_type_overrides: dict,
    z=None,
    delta: int | None = None,
) -> list[tuple[str, int, int, str]]:
    """Return [(ui_path, data_offset, file_size, ext)] for every file in
    *ui_metadata* typed Picture/Graphic/Video (by extension via
    _get_file_type, or the header-scan override for an 'Other' one) —
    for app/media_metadata_scan.py's EXIF/video-metadata pass (added
    2026-10-11). Scoped to scan_folders()/scan_excludes() — the SAME
    in-scope-for-processing folders header-scan tiers and the embedded-
    media sweep already use, direct correction when this was scoped:
    "we are only doing this in the [folders] that are marked as place
    to include and not the one exscluded for the header proceesing" —
    deliberately NOT unscoped the way the Media Browser's own
    Picture/Video/Graphics classification is."""
    scan_folders = tuple(ffs_adapter.scan_folders())
    excludes = tuple(ffs_adapter.scan_excludes())
    ignored = ffs_adapter.ignore_test()          # the shared ignore list
    targets = []
    for ui_path in ui_metadata:
        if not ui_path.startswith(scan_folders):
            continue
        if excludes and ui_path.startswith(excludes):
            continue
        if ignored is not None and ignored(ui_path):
            continue
        name = ui_path.rsplit('/', 1)[-1]
        if name.lower().endswith('.gif'):
            continue        # GIFs left out (owner, 2026-11-22): small, and no metadata worth it
        ft = _get_file_type(name)
        if ft == 'Other':
            ft = header_type_overrides.get(ui_path, 'Other')
        if ft in _MEDIA_METADATA_TYPES:
            targets.append(ui_path)
    triples = _resolve_file_candidates(zip_path, targets, ffs_adapter, z=z, delta=delta)
    return [(p, off, sz, os.path.splitext(p)[1].lower()) for p, off, sz in triples]


def _collect_duplicate_candidates(ffs_adapter, ui_metadata: dict, z) -> list[tuple[str, str, zipfile.ZipInfo, int, int, str]]:
    """Return [(ui_path, physical_path, zinfo, inode, devid, sha256)] for every
    real file in *ui_metadata*, for app/duplicate_scan.py's
    size+CRC32+MD5 duplicate detection (added 2026-10-16, direct
    request). inode/devid come straight from the already-loaded
    ui_metadata dict (0 when absent) — see duplicate_scan.py's own
    docstring for how they shortcut the MD5 step when
    FfsAdapter.inode_trusted is True for this archive.

    Resolves the SAME way _resolve_file_candidates already does for every
    other candidate-collection pass (resolve() then z.getinfo()) —
    deliberately NOT FfsAdapter.build_zip_entries(), which the comment on
    its own only call site (ffs_metadata.py's "Only Cellebrite iOS uses
    the Pass-1 zip-entry precompute") already flags as Cellebrite-only,
    and which was confirmed empirically here to silently return an EMPTY
    dict for a real GrayKey archive: its prefix-matching assumes no
    leading slash, but GrayKey physical paths always have one
    ('/private/var/...', '/data/data/...') — not a hypothetical, a real
    zero-candidates bug caught before this shipped.

    Deliberately NOT scoped to scan_folders()/scan_excludes() the way
    _collect_media_metadata_candidates above is — unlike a header-byte
    read or an EXIF parse, grouping by size+CRC32 costs no extra I/O no
    matter how many candidates there are (both already sit on every
    zinfo, parsed once from the central directory), so there is no real
    cost to considering the WHOLE archive. Finding every place a file's
    content recurs needs that whole-archive view: the original real-world
    case this was built for (an app-cache copy of a user's own photo) can
    sit well outside whatever folders are marked for header-scan
    processing."""
    resolve = ffs_adapter.resolve
    out = []
    # three fields of every file, read from the file table's columns
    for ui_path, (inode, devid, sha256) in _ft_fields_of(ui_metadata, ('inode', 'devid', 'sha256')):
        try:
            info = z.getinfo(resolve(ui_path))
        except KeyError:
            continue
        if info.is_dir():
            # A folder entry (GrayKey's root '/' resolves to one) is never a
            # duplicate: it has no content, and it would join — and force
            # the MD5 path on — the size-0 group of empty files.
            continue
        out.append((ui_path, info.filename, info,
                   inode or 0, devid or 0,
                   '' if sha256 is None else sha256))
    return out


def _gzip_archive_types(case_dir: str) -> dict[str, str]:
    """{archive ui_path: '<type> — gzip'} for every single-entry archive
    unpacked from gzip (not a stored ZIP), from casecache.db and the
    unpacked files' first bytes, saved as header types. Qt-free, for the
    background pool."""
    out_dir = os.path.join(case_dir, 'nested_archives')
    gzip_types: dict[str, str] = {}
    with closing(_open_cache_db(case_dir)) as db:
        for rec in load_nested_archives(db):
            if rec['entry_count'] != 1:
                continue
            stored_path = os.path.join(out_dir, rec['stored_filename'])
            try:
                with open(stored_path, 'rb') as f:
                    magic = f.read(2)
            except OSError:
                continue
            if magic == b'PK':
                continue  # stored ZIP, not a gzip extract
            entries = load_nested_archive_entries(db, rec['ui_path'])
            if entries:
                ft = entries[0].get('file_type') or 'Other'
                if ft != 'Other':
                    gzip_types[rec['ui_path']] = f"{ft} — gzip"
    _save_header_types_now(case_dir, gzip_types, 'gzip types')
    return gzip_types


def _read_nested_archives(case_dir: str):
    """The case's unpacked nested archives, read and shaped for
    FastZipBrowser._inject_nested_archives: [(ui_path, stored_path,
    entries, [(vpath, metadata, file_type), ...])], or None if the case DB
    can't be read. Qt-free, so the case-open worker runs it before
    metadata_ready (_set_ui_extras): on the GUI thread it froze the window
    0.27 s at every IOS17 open (2026-11-03)."""
    try:
        db = _open_cache_db(case_dir)
    except Exception:
        return None
    out_dir = os.path.join(case_dir, 'nested_archives')
    out = []
    with closing(db):
        try:
            records = load_nested_archives(db)
        except Exception:
            return None
        for rec in records:
            ui_path = rec['ui_path']
            stored_path = os.path.join(out_dir, rec['stored_filename'])
            if not os.path.isfile(stored_path):
                continue
            try:
                entries = load_nested_archive_entries(db, ui_path)
            except Exception:
                entries = []
            rows = []
            # Whether the extract is a gzip's (its unlabelled times were
            # UTC) or a zip's: read from its first 2 bytes, and only for a
            # time saved before 2026-11-15 with no UTC/local label. Opening
            # every unpacked file for it froze the window 12.6 s when
            # unpacking finished on Windows (~1,435 files, 2026-11-28; an
            # on-access virus scan per open is the likely cost); a case
            # made since has no unlabelled time, so no file is opened.
            legacy = []

            def legacy_is_utc():
                if not legacy:
                    try:
                        with open(stored_path, 'rb') as fh:
                            legacy.append(fh.read(2) != b'PK')     # a gzip extract
                    except OSError:
                        legacy.append(False)
                return legacy[0]
            for e in entries:
                ep = e['entry_path']
                if not ep or ep.endswith('/'):
                    continue   # skip directory entries
                # A DOS-only time is local, zone unknown: shown as text,
                # never a UTC mtime (A-10), so never on the Timeline.
                md = e.get('mdate')
                mtime, mtime_local = nested_archive.parse_mdate(
                    md, legacy_is_utc() if nested_archive.mdate_unlabelled(md) else False)
                meta = {
                    'size':          e['size'] or 0,
                    '_display_name': ep,
                    '_archive_path': ui_path,
                    'mtime':         mtime,
                }
                if mtime_local:
                    meta['mtime_local'] = mtime_local
                rows.append((f"{ui_path}/{ep}", meta, e.get('file_type') or 'Other'))
            out.append((ui_path, stored_path, entries, rows))
    return out


def _read_embedded_media(case_dir: str):
    """(hits, cache record sources) for FastZipBrowser._inject_embedded_media,
    or None if the case DB can't be read. Qt-free; read by the case-open
    worker before metadata_ready, like _read_nested_archives."""
    try:
        with closing(_open_results_db(case_dir)) as db:
            hits = load_embedded_media_hits(db)
    except Exception:
        return None
    if not hits:
        return hits, {}
    try:
        with closing(_open_results_db(case_dir)) as db:
            sources = load_cache_record_sources(db)
    except Exception:
        sources = {}
    return hits, sources


def _disambiguated_names(container_hits: list, base_of) -> list[str]:
    """The child names of one container's embedded-media hits, in order:
    each hit's base name, with " (2)", " (3)"... before the extension for a
    repeat (the convention any file manager uses)."""
    used: dict[str, int] = {}
    out = []
    for h in container_hits:
        base = base_of(h) or h['extracted_path'].rsplit('/', 1)[-1]
        if base in used:
            used[base] += 1
            stem, ext = os.path.splitext(base)
            out.append(f"{stem} ({used[base]}){ext}")
        else:
            used[base] = 1
            out.append(base)
    return out


def header_type_overrides(case_dir) -> dict:
    """The header types every type-dependent stage goes by: casecache.db's
    saved header types, plus each file unpacked from a nested archive typed
    by unpacking (nested_archive.classify_unpacked) where it has none: the
    header scan ran before unpacking and never saw them. Read fresh, since
    a stage earlier in the same run may just have changed them."""
    if not case_dir:
        return {}
    try:
        with closing(_open_cache_db(case_dir)) as db:
            overrides = load_header_types(db)
    except Exception:
        overrides = {}
    for vpath, (_stored, _entry, ft) in nested_archive.unpacked_file_index(case_dir).items():
        if ft != 'Other':
            overrides.setdefault(vpath, ft)
    return overrides


class MediaGroupConfirmer:
    """duplicate_scan's confirm_group for "pictures and videos only": a
    group is read (MD5-confirmed) when any copy is a picture, graphic or
    video by extension or header type. A class, not a closure, so it can
    be sent to a child process. Given *case_dir* instead of *overrides*,
    the header types are read at the first call, on the stage's thread
    (header_type_overrides)."""

    def __init__(self, overrides: dict | None = None, case_dir=None):
        from file_types import PICTURE_EXTENSIONS, VIDEO_EXTENSIONS, _ext
        self._overrides = overrides
        self._case_dir = case_dir
        self._ext = _ext
        self._media_ext = (set(PICTURE_EXTENSIONS) | set(VIDEO_EXTENSIONS)
                           | set(header_magic.GRAPHIC_EXTENSIONS))

    def __call__(self, paths) -> bool:
        if self._overrides is None:
            self._overrides = header_type_overrides(self._case_dir)
        overrides, media_ext, ext = self._overrides, self._media_ext, self._ext
        return any(ext(p.rsplit('/', 1)[-1]).lower() in media_ext
                   or overrides.get(p) in ('Picture', 'Graphic', 'Video') for p in paths)


# ── What is on record (which later stages a result makes due again) ─────────

def media_metadata_on_record(case_dir) -> bool:
    """True when a complete EXIF/video-metadata run under the current
    'taken' rule (media_metadata_scan.TAKEN_RULE) is logged. A run
    under the old rule, or a case processed before runs were logged,
    stored the wrong EXIF time as 'taken' for some photos and no
    offset, so it counts as not done and the stage is offered again."""
    if not case_dir:
        return False
    try:
        with closing(_open_results_db(case_dir)) as db:
            run = load_last_run(db, RUN_TYPE_MEDIA_METADATA)
        return (run is not None and bool(run['complete'])
                and (run['parser_version'] or 0) >= media_metadata_scan.STAGE_RULE)
    except Exception:
        return False


EMBEDDED_MEDIA_COMPLETE_KEY = 'embedded_media_complete'


def _set_embedded_media_complete(case_dir, complete: bool) -> None:
    """case_settings 'embedded_media_complete': '1' only once a sweep has
    reached its last file; cleared when a sweep starts."""
    with must_save('the embedded-media sweep record'), closing(_open_results_db(case_dir)) as db:
        save_case_setting(db, EMBEDDED_MEDIA_COMPLETE_KEY, '1' if complete else '0')


def embedded_media_on_record(case_dir) -> bool:
    """True when this case's last embedded-media sweep finished. Before
    2026-12-12 one swept file was enough, so a sweep stopped partway
    ("Skip this stage") counted as done and the views opened on it. A
    case swept before then has no mark and is offered the sweep again;
    the registry means only the files it never reached are read."""
    if not case_dir:
        return False
    try:
        with closing(_open_results_db(case_dir)) as db:
            return load_case_setting(db, EMBEDDED_MEDIA_COMPLETE_KEY, '0') == '1'
    except Exception:
        return False


def embedded_media_ever_run(case_dir) -> bool:
    """True when any file of this case has been swept, finished or not
    (files are recorded as scanned as the sweep goes)."""
    if not case_dir:
        return False
    try:
        with closing(_open_cache_db(case_dir)) as db:
            return db.execute("SELECT 1 FROM processing_registry WHERE "
                              "capability='embedded_media_scan' LIMIT 1").fetchone() is not None
    except Exception:
        return False


def leveldb_index_on_record(case_dir) -> bool:
    """True when the last LevelDB indexing pass finished (its version
    marker is written only then) under the current decode logic."""
    if not case_dir:
        return False
    try:
        from leveldb_viewer import leveldb_decode_logic_version
        with closing(_open_cache_db(case_dir)) as db:
            marker = load_blob(db, 'leveldb_search_index_version', '1')
        return marker is not None and marker.decode() == leveldb_decode_logic_version()
    except Exception:
        return False


# Stage keys, as Process Case names its checkboxes
STAGE_LEVELDB = 'leveldb'
STAGE_EMBEDDED_MEDIA = 'embedded_media'
STAGE_MEDIA_METADATA = 'media_metadata'
STAGE_DUPLICATES = 'duplicates'


def due_after_header_upgrade(case_dir) -> list[str]:
    """Stages that go by file type and were done before on this case: a
    completed header-tier upgrade may have typed more files picture/video
    or database/plist, so they run again in the same run (owner request,
    2026-11-01). Duplicates and LevelDB don't go by these types. In the
    order the dialog names them."""
    due = []
    if media_metadata_on_record(case_dir):
        due.append(STAGE_MEDIA_METADATA)
    if embedded_media_ever_run(case_dir):
        due.append(STAGE_EMBEDDED_MEDIA)
    return due


def due_after_unpacking(case_dir) -> list[str]:
    """Newly unpacked files are in nothing done before (owner request,
    2026-11-01): LevelDB indexing, EXIF and duplicates run again in the
    same run, and the embedded-media sweep too if this case has had one
    (it scans only files it hasn't seen). In the order the dialog names
    them."""
    due = [STAGE_LEVELDB, STAGE_MEDIA_METADATA, STAGE_DUPLICATES]
    if embedded_media_ever_run(case_dir):
        due.append(STAGE_EMBEDDED_MEDIA)
    return due


# ── Header scan ─────────────────────────────────────────────────────────────

def _paced_remaining(progress):
    """progress(remaining) at most once per off_window.Pace interval, and
    always the last (0 left)."""
    if progress is None:
        return None
    pace = off_window.Pace()

    def cb(remaining):
        if pace.due() or remaining <= 0:
            progress(remaining)
    return cb


def header_scan(zip_path, case_dir, ui_metadata, ffs_adapter, *, delta=None, tier: int = 1,
                progress=None, cancel_check=None) -> tuple[dict, int]:
    """Read the headers of *tier*'s candidates and save the types found
    ({ui_path: type}). Returns (types, copies read once). *progress*
    (files remaining) is first given the full count. Raises ResultsNotSaved."""
    # Metadata only here (z.getinfo(), never a data read) -- the local .zcd
    # central-directory cache covers this without opening the main archive
    # raw at all; deliberately no raw-zipfile fallback when it isn't built
    # (Conventions). No candidates when it is missing, which never happens
    # on a loaded case.
    infos = _cd_cache_load(zip_path, case_dir) if case_dir else None
    z = CachedZipView(zip_path, infos) if infos is not None else None
    candidates = _collect_header_candidates(zip_path, ui_metadata, ffs_adapter,
                                            z=z, delta=delta, tier=tier)
    if not candidates:
        return {}, 0
    # Files proven identical (same GrayKey SHA-256 or trusted inode, plus
    # size and CRC-32) are read once; each copy gets the result.
    copies = _header_copy_map(candidates, ui_metadata, ffs_adapter, z)
    if progress is not None:
        progress(len(candidates) - len(copies))
    results = _scan_headers_once_per_copy(zip_path, candidates, copies,
                                          progress_cb=_paced_remaining(progress),
                                          cancel_check=cancel_check)
    if results and case_dir:
        with must_save('the file types found'), closing(_open_cache_db(case_dir)) as db:
            save_header_types(db, results)
    return results, len(copies)


# ── Nested archives ─────────────────────────────────────────────────────────

UNPACK_THREADS = 4


def _completed_unpacks(case_dir, out_dir: str) -> set[str]:
    """ui_paths already fully extracted: DB entry + file on disk + entry count match."""
    try:
        completed: set[str] = set()
        with closing(_open_cache_db(case_dir)) as db:
            for row in load_nested_archives(db):
                ui_path        = row['ui_path']
                stored_filename = row['stored_filename']
                expected_count  = row['entry_count']
                disk_path       = os.path.join(out_dir, stored_filename)
                if not os.path.isfile(disk_path):
                    continue
                actual_count = len(load_nested_archive_entries(db, ui_path))
                if actual_count == expected_count:
                    completed.add(ui_path)
        return completed
    except Exception:
        return set()


def _log_unpack_error(case_dir, ui_path: str, err: str) -> None:
    """The examiner-facing nested_archive_errors.log line."""
    try:
        log_path = os.path.join(case_dir, 'nested_archive_errors.log')
        ts = datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        with open(log_path, 'a', encoding='utf-8') as lf:
            lf.write(f"[{ts}] FAILED: {ui_path}\n  {err}\n")
    except OSError:
        pass


def unpack_archives(zip_path, case_dir, candidates, ui_metadata, ffs_adapter, *,
                    progress=None, item_done=None, item_error=None,
                    cancel_check=None) -> dict:
    """Unpack each archive in *candidates* (ui_paths) to
    case_dir/nested_archives/ (repacked ZIP_STORED) and record it in
    casecache.db. Returns {'ok' (incl. already done), 'err', 'new',
    'gzip_types'}; the gzip types are saved as header types.
    *progress(done, total, ui_path)*, *item_done(ui_path, success)*,
    *item_error(ui_path, message)*."""
    cancel_check = cancel_check or _never
    out_dir  = os.path.join(case_dir, 'nested_archives')
    os.makedirs(out_dir, exist_ok=True)
    try:
        os.remove(os.path.join(case_dir, 'nested_archive_errors.log'))
    except OSError:
        pass
    completed  = _completed_unpacks(case_dir, out_dir)
    ok = err = skipped = 0
    total       = len(candidates)
    gzip_types: dict[str, str] = {}
    todo = []
    for ui_path in candidates:
        if ui_path in completed:
            skipped += 1
            ok += 1
            if item_done:
                item_done(ui_path, True)
        else:
            todo.append(ui_path)

    def unpack(ui_path: str):
        meta = ui_metadata.get(ui_path, {}) or {}
        file_size = meta.get('size', 0)
        return nested_archive.unpack_to_disk(
            zip_path, case_dir, ui_path, ffs_adapter.resolve(ui_path),
            file_size, _get_file_type), file_size

    # Unpacked on threads, recorded over one connection here (2026-11-18):
    # one archive at a time with a casecache.db open and close each,
    # IOS17's 1,458 archives took 4.7 s on one core. A cancel stops the
    # archives not started; those already unpacked are still recorded.
    done = skipped
    pace = off_window.Pace()
    from concurrent.futures import ThreadPoolExecutor, as_completed, CancelledError
    with closing(_open_cache_db(case_dir)) as db, \
            ThreadPoolExecutor(max_workers=UNPACK_THREADS, thread_name_prefix='ffs-unpack') as pool:
        futures = {pool.submit(unpack, p): p for p in todo}
        cancelled = False
        for fut in as_completed(futures):
            if not cancelled and cancel_check():
                cancelled = True
                for f in futures:
                    f.cancel()
            ui_path = futures[fut]
            try:
                res, file_size = fut.result()
            except CancelledError:
                continue
            except Exception as exc:
                res, file_size, msg = None, 0, str(exc) or type(exc).__name__
            if res is not None:
                try:
                    nested_archive.record_extraction(db, ui_path, file_size, res)
                except Exception as exc:
                    res, msg = None, str(exc) or type(exc).__name__
            done += 1
            if progress and pace.due(done, total):
                progress(done, total, ui_path)
            if res is not None:
                ok += 1
                if res['compound_type']:
                    gzip_types[ui_path] = res['compound_type']
                if item_done:
                    item_done(ui_path, True)
            else:
                err += 1
                try:
                    nested_archive.record_failure(db, ui_path, msg)
                except Exception as exc:
                    startup_log.message('WARNING', 'unpacking: a failed archive could not be '
                                                   f'recorded ({type(exc).__name__})')
                if item_error:
                    item_error(ui_path, msg or 'unknown error')
                _log_unpack_error(case_dir, ui_path, msg or 'unknown error')
                if item_done:
                    item_done(ui_path, False)
    if progress:
        progress(total, total, '')
    _save_header_types_now(case_dir, gzip_types, 'nested archives')
    return {'ok': ok, 'err': err, 'new': ok - skipped, 'gzip_types': gzip_types}


# ── Integrity hash ──────────────────────────────────────────────────────────

def integrity_hash(zip_path, *, progress=None, cancel_check=None) -> str:
    """SHA-256 of the archive as hex, '' on cancel or a read error.
    *progress(bytes_done, bytes_total)* at most every 0.2 s.

    The next chunk is read on a second thread while this one hashes the
    last (hashlib lets go of Python's lock while it hashes), so the time is
    the slower of reading and hashing, not both added (2026-12-13, Mac:
    SHA-256 3.2 GB/s, the drive 6.7 GB/s). SHA-256 itself can't be split
    across cores: each block depends on the one before."""
    import queue
    import threading
    cancel_check = cancel_check or _never
    sha = hashlib.sha256()
    chunks: queue.Queue = queue.Queue(maxsize=4)
    stop = threading.Event()
    failed: list = []

    def reader():
        try:
            with open(zip_path, 'rb') as f:
                while not stop.is_set():
                    chunk = f.read(16 * 1024 * 1024)
                    while not stop.is_set():
                        try:
                            chunks.put(chunk, timeout=0.2)
                            break
                        except queue.Full:
                            continue
                    if not chunk:
                        return
        except OSError as exc:
            failed.append(exc)
            chunks.put(b'')
    try:
        total = os.path.getsize(zip_path)
    except OSError:
        return ''
    t = threading.Thread(target=reader, name='integrity-hash-read', daemon=True)
    t.start()
    done_bytes = 0
    last_emit = 0.0
    try:
        while True:
            if cancel_check():
                return ''
            try:
                chunk = chunks.get(timeout=0.2)
            except queue.Empty:
                continue
            if not chunk:
                break
            sha.update(chunk)
            done_bytes += len(chunk)
            now = time.monotonic()
            if progress and now - last_emit >= 0.2:
                last_emit = now
                progress(done_bytes, total)
    finally:
        stop.set()
    if failed or done_bytes != total:
        return ''
    return sha.hexdigest()


# ── Embedded-media sweep ────────────────────────────────────────────────────

def _build_sweep_jobs(zip_path, ui_metadata, ffs_adapter, delta, unpacked, z,
                      candidates: list, scan_dir: str, scan_scope: str) -> list:
    """embedded_media_scan.scan_job tuples, largest file first (so the
    big databases don't end up running alone at the end). Each names
    where its bytes are; the worker process reads them itself. A folder
    named like a database (Edge's coupons_data.db) is left out."""
    needed = []
    for kind, ui_path in candidates:
        needed.append(ui_path)
        if kind == 'sqlite':
            needed.append(ui_path + '-wal')
            needed.append(ui_path + '-journal')
        elif kind == 'cache' and ui_path.endswith('_s'):
            needed.append(ui_path[:-2] + '_0')   # its Content-Type is there
        elif kind == 'cache' and webkit_cache.is_record_path(ui_path):
            needed.append(ui_path + '-blob')     # its body, when not inline
    in_zip = {p: (off, size) for p, off, size in _resolve_file_candidates(
        zip_path, needed, ffs_adapter, z=z, delta=delta)}

    def source(ui_path):
        loc = in_zip.get(ui_path)
        if loc is not None:
            return ('zip', zip_path, loc[0], loc[1])
        # Not in the main zip: a file unpacked from a nested archive
        # (including a database's -wal unpacked alongside it).
        nested = unpacked.get(ui_path)
        if nested is not None:
            return ('nested', nested[0], nested[1])
        return None

    jobs = []
    for kind, ui_path in candidates:
        main = source(ui_path)
        if main is None:
            try:
                z.getinfo(ffs_adapter.resolve(ui_path) + '/')
                continue                 # a folder
            except KeyError:
                pass                     # not in the zip: said to be missing
        wal = source(ui_path + '-wal') if kind == 'sqlite' else None
        journal = source(ui_path + '-journal') if kind == 'sqlite' else None
        partner = None
        if kind == 'cache' and ui_path.endswith('_s'):
            partner = source(ui_path[:-2] + '_0')
        elif kind == 'cache' and webkit_cache.is_record_path(ui_path):
            partner = source(ui_path + '-blob')
        jobs.append((kind, ui_path, scan_dir, scan_scope, main, wal, partner, journal))
    jobs.sort(key=lambda j: -(ui_metadata.get(j[1], {}).get('size') or 0))
    return jobs


def _cpu_pool_size(want: int) -> int:
    """Processes the sweep may start. The full count outside the
    stage-host child; its share of the shared budget while duplicate
    hashing may still start a pool."""
    import stage_host
    return stage_host.cpu_pool_size(want)


def _note_pool_capped(what: str, used: int, asked: int) -> None:
    import stage_host
    stage_host.note_pool_capped(what, used, asked)


def run_sweep_jobs(jobs: list, cancel_check=None):
    """Yield (ui_path, rows | None, kept, problems) as jobs finish, from a pool of
    CPU_PROCESSES worker processes, or that stage's share of the stage-host
    budget while duplicate hashing may still start a pool (see
    embedded_media_scan.scan_job for why processes, not threads). On cancel,
    queued jobs are dropped and running ones stopped. Runs the jobs one at
    a time on this thread if a pool can't be started."""
    import embedded_media_scan as ems
    cancel_check = cancel_check or _never
    pool = None
    workers = _cpu_pool_size(CPU_PROCESSES)
    if workers > 1 and len(jobs) > 1:
        try:
            pool = parent_watch.spawn_pool(workers)
        except Exception as exc:
            startup_log.message('WARNING', f'embedded media: no process pool ({exc}); '
                                'scanning on one thread')
            pool = None
        else:
            _note_pool_capped('embedded media', workers, CPU_PROCESSES)
    if pool is None:
        for job in jobs:
            if cancel_check():
                return
            yield ems.scan_job(job)
        return
    from concurrent.futures import as_completed
    cancelled = False
    try:
        futures = {pool.submit(ems.scan_job, job): job for job in jobs}
        for fut in as_completed(futures):
            if cancel_check():
                cancelled = True
                break
            try:
                yield fut.result()
            except Exception as exc:
                # e.g. a worker process died: not recorded, retried next run
                startup_log.message('WARNING', f'embedded media: {futures[fut][1]} '
                                    f'not scanned ({exc})')
                yield futures[fut][1], None, None, [f'scanning stopped ({exc or type(exc).__name__})']
    finally:
        # the list is taken first: shutdown sets pool._processes to None
        procs = list((getattr(pool, '_processes', None) or {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        if cancelled:
            for proc in procs:
                try:
                    proc.terminate()
                except Exception:
                    pass


def embedded_media_sweep(zip_path, case_dir, ui_metadata, overrides, ffs_adapter, *,
                         delta=None, scan_folders=None, skip_entries=None,
                         guid_to_bundle=None, folder_map=None,
                         discovery=None, progress=None, cancel_check=None) -> dict:
    """The schema-agnostic sweep for pictures and videos inside SQLite
    BLOBs, plist NSData and web cache records (embedded_media_scan.py),
    saving hits, carved tables and the processing registry as it goes.
    *scan_folders* None = everywhere; *skip_entries* the known-noise skip
    list already loaded (None = off). *discovery(n_databases, n_plists,
    n_already_scanned, n_skip_listed, n_cache)* once the candidates are
    known; *progress(done, total, ui_path, file_size, counts)*. Returns
    the summary ({'error': ...} if the .zcd cache is missing). *overrides*
    None: the header types are read here (header_type_overrides).

    processing_registry (2026-09-23): every candidate already scanned under
    the current embedded_media_scan logic version is skipped, and every
    file scanned now is recorded, hit or not, so a clean file is never
    taken for "never checked", with the reasons when it was not fully
    scanned (the summary's 'not_fully_scanned' counts them, earlier runs'
    included). The skip list (2026-09-24) is applied
    before that, so the two counts never overlap. Skip-list entries may be
    bundle-id scoped, so each candidate's GUID is mapped to its bundle id
    first (FfsAdapter.canonical_app_path)."""
    import embedded_media_scan as ems
    cancel_check = cancel_check or _never
    guid_to_bundle = guid_to_bundle or {}
    # not finished until this run reaches its last file (a run stopped
    # partway must not leave an earlier run's "finished" in place)
    _set_embedded_media_complete(case_dir, False)
    if overrides is None:
        overrides = header_type_overrides(case_dir)

    z = _build_cached_zip_view(zip_path, case_dir)
    if z is None:
        return {'error': 'Local .zcd cache not available'}
    unpacked = nested_archive.unpacked_file_index(case_dir)

    excludes = ()
    if scan_folders is not None:
        excludes = (tuple(ffs_adapter.scan_excludes())
                    + tuple(ffs_adapter.embedded_media_excludes()))
    # Unpacked files are normally in ui_metadata already (the window adds
    # them when unpacking finishes); add any that aren't, so the sweep
    # never depends on that ordering.
    meta = ui_metadata
    missing = [v for v in unpacked if v not in meta]
    if missing:
        meta = dict(meta)
        for v in missing:
            meta[v] = {'size': 0}
    sqlite_paths, plist_paths = ems.enumerate_candidates(
        meta, overrides, scan_folders, excludes)
    # Chromium Simple Cache records from any app (embedded_media_scan.
    # is_simple_cache_record), same scope as databases/plists.
    cache_paths = ems.enumerate_cache_records(meta, scan_folders, excludes)
    # the shared ignore list (an app such as Netflix), on top of the
    # sweep's own skip list below; only when the sweep is folder-scoped
    ignored = ffs_adapter.ignore_test() if scan_folders is not None else None
    if ignored is not None:
        sqlite_paths = [p for p in sqlite_paths if not ignored(p)]
        plist_paths = [p for p in plist_paths if not ignored(p)]
        cache_paths = [p for p in cache_paths if not ignored(p)]
    n_databases, n_plists = len(sqlite_paths), len(plist_paths)

    n_skip_listed = 0
    if skip_entries:
        before = len(sqlite_paths) + len(plist_paths)
        skip_check = lambda p: embedded_media_skip_list.matches(
            ffs_adapter.canonical_app_path(p, guid_to_bundle, folder_map),
            skip_entries)
        sqlite_paths = [p for p in sqlite_paths if not skip_check(p)]
        plist_paths = [p for p in plist_paths if not skip_check(p)]
        before_cache = len(cache_paths)
        cache_paths = [p for p in cache_paths if not skip_check(p)]
        n_skip_listed = (before - (len(sqlite_paths) + len(plist_paths))
                         + before_cache - len(cache_paths))

    current_version = ems.scan_logic_version()
    already_scanned: set[str] = set()
    if case_dir:
        try:
            with closing(_open_cache_db(case_dir)) as db:
                already_scanned = processed_ui_paths(db, 'embedded_media_scan', current_version)
        except Exception:
            already_scanned = set()

    if discovery:
        discovery(n_databases, n_plists, len(already_scanned), n_skip_listed, len(cache_paths))

    scan_dir = os.path.join(case_dir, 'embedded_media')
    os.makedirs(scan_dir, exist_ok=True)
    scan_scope = 'app_user_accessible' if scan_folders is not None else 'everywhere'

    counts = {'live_pictures': 0, 'live_videos': 0,
              'recovered_pictures': 0, 'recovered_videos': 0}
    all_candidates = [('plist', p) for p in plist_paths if p not in already_scanned] + \
                     [('sqlite', p) for p in sqlite_paths if p not in already_scanned] + \
                     [('cache', p) for p in cache_paths if p not in already_scanned]
    jobs = _build_sweep_jobs(zip_path, ui_metadata, ffs_adapter, delta, unpacked, z,
                             all_candidates, scan_dir, scan_scope)
    total = len(jobs)
    if progress:
        progress(0, total, '', 0, dict(counts))

    n_hits = 0
    pending_rows: list[dict] = []
    # each database's carved tables, kept for the Database tab (and
    # anything else asking sqlite_recovery for them): carved once here
    pending_carved: list = []
    pending_registry: list[tuple[str, str, int, list]] = []
    pending_failed: list[tuple[str, str, int, list]] = []
    last_save = time.monotonic()

    def _save():
        # Hits before the registry: after a crash or a failed save between
        # the two, the file is just scanned again. A failed save of hits
        # must end the sweep here: a registry entry for a file whose hits
        # were not saved makes every later run skip it.
        if not case_dir:
            return
        if pending_rows or pending_registry:
            with (must_save('the embedded media found'),
                  closing(_open_results_db(case_dir)) as db):
                # every file scanned now: its old hits are replaced
                replace_embedded_media_hits(
                    db, [entry[0] for entry in pending_registry], pending_rows)
                sources = [(r['source_ui_path'], r.get('source_url'),
                            r.get('content_type_hint'))
                           for r in pending_rows if r.get('source_kind') == 'cache']
                if sources:
                    save_cache_record_sources(db, sources)
        if pending_carved:
            try:
                import sqlite_recovery
                # already encoded in the worker process (scan_job)
                sqlite_recovery.cache_put_encoded(case_dir, pending_carved)
            except Exception as exc:
                startup_log.message('WARNING', f'embedded media: carved records not kept ({exc})')
        if pending_registry or pending_failed:
            with (must_save('the list of files swept'),
                  closing(_open_cache_db(case_dir)) as db):
                save_processing_registry_entries(
                    db, 'embedded_media_scan', pending_registry + pending_failed)
        pending_rows.clear()
        pending_registry.clear()
        pending_failed.clear()
        pending_carved.clear()

    done = 0
    pace = off_window.Pace()
    # closed on a failed save too, so its worker processes end
    with closing(run_sweep_jobs(jobs, cancel_check)) as swept:
        for ui_path, new_rows, kept, problems in swept:
            done += 1
            if kept:
                pending_carved.extend(kept)
            if new_rows is not None:
                pending_rows.extend(new_rows)
                pending_registry.append((ui_path, current_version, len(new_rows), problems))
                n_hits += len(new_rows)
                for hit_row in new_rows:
                    bucket = ('recovered' if hit_row['recovered'] else 'live') + '_' + \
                             ('pictures' if hit_row['media_kind'] == 'image' else 'videos')
                    counts[bucket] += 1
            else:
                # not scanned at all: recorded under no scan's version, so
                # it is listed and the next run retries it
                pending_failed.append((ui_path, NOT_PROCESSED, 0, problems))
            # The size tells the examiner "this one's just big" (direct
            # request, 2026-09-23). With several processes this names the
            # file just finished, not one still running.
            if progress and pace.due(done, total):
                progress(done, total, ui_path,
                         ui_metadata.get(ui_path, {}).get('size', 0), dict(counts))
            # Saved as it goes, so a crash or kill keeps what is done.
            if len(pending_registry) + len(pending_failed) >= 200 or time.monotonic() - last_save > 15:
                _save()
                last_save = time.monotonic()
    _save()

    n_not_full = 0
    if case_dir:
        with closing(_open_cache_db(case_dir)) as db:
            n_not_full = len(not_fully_processed(db, 'embedded_media_scan'))
    complete = not cancel_check()
    if complete:
        _set_embedded_media_complete(case_dir, True)
    if progress:
        progress(total, total, '', 0, dict(counts))
    return {'total_files': total, 'total_hits': n_hits,
            'already_scanned': len(already_scanned),
            'skip_listed': n_skip_listed, 'complete': complete,
            'not_fully_scanned': n_not_full, **counts}


# ── EXIF / video metadata ───────────────────────────────────────────────────

def local_media_metadata_candidates(case_dir, overrides: dict) -> list:
    """[(ui_path, source, ext)] for every file unpacked from a nested
    archive and every embedded-media hit typed Picture/Graphic/Video, read
    from the case folder: the same list FastZipBrowser.
    _collect_local_media_metadata_candidates builds from what the window
    injected (nested archives first, their types by unpacking winning over
    *overrides*; embedded hits named as _embedded_inject_plan names them,
    typed by their media kind where nothing else says). *source* is
    ('nested', stored archive, entry path) or the extracted file's path.
    No scan_folders() check: both kinds were scoped when found."""
    out = []
    types: dict[str, str] = {}
    for _ui_path, stored_path, _entries, rows in (_read_nested_archives(case_dir) or ()):
        for vpath, meta, ft in rows:
            if ft != 'Other':
                types[vpath] = ft
            name = vpath.rsplit('/', 1)[-1]
            kind = _get_file_type(name)
            if kind == 'Other':
                kind = types.get(vpath) or overrides.get(vpath, 'Other')
            if kind not in _MEDIA_METADATA_TYPES or not meta.get('_display_name'):
                continue
            out.append((vpath, ('nested', stored_path, meta['_display_name']),
                        os.path.splitext(name)[1].lower()))
    read = _read_embedded_media(case_dir)
    if read and read[0]:
        by_container: dict[str, list] = {}
        for h in read[0]:
            by_container.setdefault(h['source_ui_path'], []).append(h)
        for container, hits in by_container.items():
            names = _disambiguated_names(hits, lambda h: h['display_name'])
            for h, name in zip(hits, names):
                vpath = f"{container}/{name}"
                kind = _get_file_type(name)
                if kind == 'Other':
                    kind = (types.get(vpath) or overrides.get(vpath)
                            or ('Video' if h['media_kind'] == 'video' else 'Picture'))
                if kind not in _MEDIA_METADATA_TYPES:
                    continue
                out.append((vpath, h['extracted_path'], os.path.splitext(name)[1].lower()))
    return out


def media_metadata(zip_path, case_dir, ui_metadata, ffs_adapter, overrides, local_candidates, *,
                   delta=None, run_type=RUN_TYPE_MEDIA_METADATA,
                   progress=None, cancel_check=None) -> dict:
    """EXIF/video-container metadata of the main archive's pictures and
    videos in scope plus *local_candidates*, saved to casecache.db and
    logged (run_type, the 'taken' rule as its version; complete only when
    not cancelled). Returns {ui_path: fields}. *progress(remaining)*,
    first given the total. *overrides* / *local_candidates* None: read
    here from the case folder (header_type_overrides,
    local_media_metadata_candidates)."""
    cancel_check = cancel_check or _never
    if overrides is None:
        overrides = header_type_overrides(case_dir)
    if local_candidates is None:
        local_candidates = local_media_metadata_candidates(case_dir, overrides) if case_dir else []
    run_id = None
    if run_type and case_dir:
        with must_save('the start of this run'), closing(_open_results_db(case_dir)) as db:
            run_id = start_run_log(db, run_type, parser_version=media_metadata_scan.STAGE_RULE)
    infos = _cd_cache_load(zip_path, case_dir) if case_dir else None
    z = CachedZipView(zip_path, infos) if infos is not None else None
    zip_candidates = _collect_media_metadata_candidates(
        zip_path, _copy_metadata(ui_metadata), ffs_adapter, overrides, z=z, delta=delta)
    total = len(zip_candidates) + len(local_candidates)
    results = {}
    if total:
        if progress:
            progress(total)
        # On worker processes (media_metadata_scan.scan_all says why).
        results = media_metadata_scan.scan_all(
            zip_path, zip_candidates, local_candidates,
            progress_cb=_paced_remaining(progress), cancel_check=cancel_check)
        if results and case_dir:
            with must_save('the metadata found'), closing(_open_cache_db(case_dir)) as cache_db:
                save_media_metadata(cache_db, results)
    if run_id is not None and not cancel_check():
        with must_save('the end of this run'), closing(_open_results_db(case_dir)) as db:
            complete_run_log(db, run_id, processed=len(results), output_rows=len(results))
    return results


# ── Duplicates ──────────────────────────────────────────────────────────────

def duplicates(zip_path, case_dir, ui_metadata, ffs_adapter, *, run_type=RUN_TYPE_DEDUP,
               confirm_group=None, collected=None, progress=None,
               cancel_check=None) -> tuple[dict, bool, int]:
    """Size+CRC32 grouping, MD5 to confirm (duplicate_scan), over the
    main archive and the unpacked archives (A-74). Saved and logged here;
    a cancelled run saves nothing and keeps the earlier results. Returns
    (results, complete, number of groups). *collected(n)* once the files
    are listed, *progress(done, total)*. Raises StageSkipped without the
    case's .zcd (no raw-zipfile fallback on the main archive)."""
    cancel_check = cancel_check or _never
    infos = _cd_cache_load(zip_path, case_dir) if case_dir else None
    if infos is None:
        raise StageSkipped("local archive cache not available")
    with must_save('the start of this run'), closing(_open_results_db(case_dir)) as results_db:
        run_id = start_run_log(results_db, run_type)
    z = CachedZipView(zip_path, infos)
    candidates = _collect_duplicate_candidates(ffs_adapter, _copy_metadata(ui_metadata), z)
    # Files unpacked from nested archives join the same grouping (A-74).
    candidates += nested_archive.unpacked_duplicate_candidates(case_dir)
    pace = off_window.Pace()
    if collected:
        collected(len(candidates))
    results = {}
    if not cancel_check():      # not cancelled while listing
        results = duplicate_scan.find_duplicate_groups(
            zip_path, candidates, inode_trusted=ffs_adapter.inode_trusted,
            progress_cb=lambda done, total: (progress and pace.due(done, total)
                                             and progress(done, total)),
            cancel_check=cancel_check,
            processes=DISK_PROCESSES,
            confirm_group=confirm_group)
    complete = not cancel_check()
    md5s = {v['md5'] for v in results.values()}
    n_possible = sum(1 for m in md5s if duplicate_scan.is_possible(m))
    n_confirmed = len(md5s) - n_possible
    # A cancelled run keeps the earlier results: save_duplicate_files
    # replaces the whole table, and before 2026-11-20 a cancel replaced a
    # full earlier run with the few groups confirmed so far.
    if complete:
        with must_save('the duplicates found'), closing(_open_cache_db(case_dir)) as cache_db:
            save_duplicate_files(cache_db, results)
    if complete:
        notes, saved = f"{n_confirmed} group(s)", len(results)
        if n_possible:
            notes += (f"; {n_possible} possible group(s) (same size + CRC32) not read: "
                      "no picture or video in them")
    else:
        notes, saved = "cancelled before finishing; nothing saved", 0
    with must_save('the end of this run'), closing(_open_results_db(case_dir)) as results_db:
        results_db.execute('UPDATE run_log SET total=?, notes=? WHERE id=?',
                           (saved, notes, run_id))
        complete_run_log(results_db, run_id, processed=saved, output_rows=saved)
        if not complete:
            results_db.execute('UPDATE run_log SET complete=0 WHERE id=?', (run_id,))
            results_db.commit()
    return results, complete, len(md5s)


# ── LevelDB / IndexedDB search index ────────────────────────────────────────

_LEVELDB_ROWS_VERSION_KEY = 'leveldb_search_index_rows_version'

# Fewer folders than this: decode on this thread (starting the worker
# processes, about a second, costs more than it saves).
LEVELDB_POOL_MIN_JOBS = 8


def _leveldb_index_rows_version(db) -> str | None:
    """The decode-logic version leveldb_search_index's rows were built
    under. Before 2026-11-05 there was one marker, written only after a
    full pass; a case from then has only that one."""
    raw = (load_blob(db, _LEVELDB_ROWS_VERSION_KEY, '1')
           or load_blob(db, 'leveldb_search_index_version', '1'))
    return raw.decode() if raw is not None else None


def leveldb_unindexed(case_dir, all_paths: list) -> list:
    """The folders of *all_paths* not indexed for Keyword Search under the
    current decode logic (a version change makes the whole table stale)."""
    if not all_paths or not case_dir:
        return list(all_paths)
    from leveldb_viewer import leveldb_decode_logic_version
    current_version = leveldb_decode_logic_version()
    already_indexed: set = set()
    try:
        with closing(_open_cache_db(case_dir)) as db:
            if _leveldb_index_rows_version(db) == current_version:
                already_indexed = indexed_leveldb_folders(db)
    except Exception:
        already_indexed = set()
    return [p for p in all_paths if p not in already_indexed]


def leveldb_folders(folder_map) -> list:
    """Every LevelDB/IndexedDB folder in *folder_map* (the case's own, as
    parsed, plus any folders added since), in its order."""
    from leveldb_viewer import _looks_like_leveldb_dir
    return [p for p in folder_map if _looks_like_leveldb_dir(folder_map, p)]


def plan_leveldb_jobs(zip_path, case_dir, ffs_adapter, folder_map, z, ui_paths, *,
                      cancel_check=None) -> tuple[list, list, bool]:
    """(jobs, failed, cancelled): each folder's files resolved to archive
    entries for run_leveldb_search_index, without reading them, as
    LevelDbViewerMixin.plan_leveldb_search_index does with the window's
    zip handle. A folder that can't be planned is [(ui_path, reason)].
    leveldb_viewer.py's own source is its decode-version key, so this
    planner lives here rather than being added there."""
    from leveldb_viewer import (extract_dir_name, _is_indexeddb_leveldb_dir,
                                _indexeddb_blob_dir_for, _already_extracted)
    from zip_entry import ZipEntry
    cancel_check = cancel_check or _never
    resolve = ffs_adapter.resolve

    def entry_of(ui_path):
        physical = resolve(ui_path)
        try:
            zinfo = z.getinfo(physical)
        except Exception:
            return None
        return ZipEntry(zip_path, physical, zinfo)

    def flat(children, extract_dir, to_fetch):
        errors = []
        for child in children:
            if child in folder_map:
                continue   # a subfolder — a real LevelDB directory is flat
            dest = os.path.join(extract_dir, child.rsplit('/', 1)[-1])
            entry = entry_of(child)
            if entry is None:
                errors.append(f"{child}: not found in the archive")
                continue
            if _already_extracted(dest, entry):
                continue
            to_fetch.append((entry, dest))
        return errors

    def tree(ui_path, extract_dir, to_fetch, errors):
        children = folder_map.get(ui_path)
        if children is None:
            return errors
        os.makedirs(extract_dir, exist_ok=True)
        for child in children:
            dest = os.path.join(extract_dir, child.rsplit('/', 1)[-1])
            if child in folder_map:
                tree(child, dest, to_fetch, errors)
                continue
            entry = entry_of(child)
            if entry is None:
                errors.append(f"{child}: not found in the archive")
                continue
            if _already_extracted(dest, entry):
                continue
            to_fetch.append((entry, dest))
        return errors

    jobs, failed = [], []
    for ui_path in ui_paths:
        if cancel_check():
            return jobs, failed, True
        try:
            extract_dir = os.path.join(case_dir, 'leveldb_browse', extract_dir_name(ui_path))
            os.makedirs(extract_dir, exist_ok=True)
            to_fetch: list = []
            errors = flat(list(folder_map.get(ui_path) or []), extract_dir, to_fetch)
            blob_extract_dir = None
            if _is_indexeddb_leveldb_dir(ui_path):
                blob_ui_path = _indexeddb_blob_dir_for(ui_path)
                if blob_ui_path in folder_map:
                    blob_extract_dir = os.path.join(case_dir, 'leveldb_browse',
                                                    extract_dir_name(blob_ui_path))
                    tree(blob_ui_path, blob_extract_dir, to_fetch, errors)
            jobs.append({'ui_path': ui_path, 'extract_dir': extract_dir,
                         'blob_extract_dir': blob_extract_dir,
                         'to_fetch': to_fetch, 'errors': errors})
        except Exception as exc:
            failed.append((ui_path, f"{type(exc).__name__}: {exc}"))
    return jobs, failed, False


def _leveldb_fail(failed: list, job: dict, reason: str) -> None:
    failed.append((job['ui_path'], reason))
    startup_log.message('WARNING', f"LevelDB index: {job['ui_path']} not indexed ({reason})")


def start_leveldb_pool(n_jobs: int):
    """A pool of CPU_PROCESSES worker processes, or None (decode on this
    thread): one process, few folders, or no pool."""
    if CPU_PROCESSES <= 1 or n_jobs < LEVELDB_POOL_MIN_JOBS:
        return None
    try:
        return parent_watch.spawn_pool(CPU_PROCESSES)
    except Exception as exc:
        startup_log.message('WARNING', f'LevelDB index: no process pool ({exc}); '
                                       'decoding on this thread')
        return None


def leveldb_index_on_pool(pool, db, jobs: list, failed: list, *, progress=None,
                          stopping=None) -> bool:
    """The decode on worker processes (leveldb_index_job, F-167), the
    biggest folder first; this thread copies each folder's files out of
    the archive (on its threads, as before), sends the decode, and saves
    each folder's rows as they come back, so a cancelled run keeps what
    it finished. A job whose worker process failed is decoded here,
    never dropped. Returns True when cancelled."""
    from concurrent.futures import FIRST_COMPLETED, wait
    from db_utils import save_leveldb_search_records
    from leveldb_viewer import _parallel_extract, run_leveldb_search_index, LevelDbIndexError
    import leveldb_index_job
    stopping = stopping or _never
    total = len(jobs)
    done = 0
    pace = off_window.Pace()
    pending: dict = {}
    cancelled = False

    def finish(job, outcome):
        nonlocal done
        status, value = outcome
        if status == 'ok':
            try:
                save_leveldb_search_records(db, job['ui_path'], value)
            except Exception as exc:
                _leveldb_fail(failed, job, f"{type(exc).__name__}: {exc}")
        else:
            _leveldb_fail(failed, job, value)
        done += 1
        if progress and pace.due(done, total):
            progress(done, total)

    def collect(timeout):
        if not pending:
            return
        finished, _ = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
        for fut in finished:
            job = pending.pop(fut)
            try:
                outcome = fut.result()
            except Exception as exc:     # the process itself failed
                startup_log.message('WARNING', f"LevelDB index: a worker failed ({exc}); "
                                               f"decoding {job['ui_path']} here")
                try:
                    outcome = 'ok', run_leveldb_search_index(job)
                except Exception as exc2:
                    outcome = 'error', (str(exc2) if isinstance(exc2, LevelDbIndexError)
                                        else f"{type(exc2).__name__}: {exc2}")
            finish(job, outcome)

    try:
        for job in sorted(jobs, key=leveldb_index_job.job_bytes, reverse=True):
            if stopping():
                cancelled = True
                return True
            errors = job['errors'] + _parallel_extract(job['to_fetch'])
            if errors:
                more = f" (and {len(errors) - 3} more)" if len(errors) > 3 else ""
                finish(job, ('error', "; ".join(errors[:3]) + more))
            else:
                # Nothing left to fetch: no archive entry goes to a process.
                sent = dict(job, to_fetch=[], errors=[])
                pending[pool.submit(leveldb_index_job.index_job, sent)] = sent
            collect(0)
        while pending:
            if stopping():
                cancelled = True
                return True
            collect(0.25)
        return False
    finally:
        # Taken before shutdown, which sets pool._processes to None: read
        # after it, there was nothing to end, and a cancelled run's workers
        # were left running (alive after the window closed).
        procs = list((getattr(pool, '_processes', None) or {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        if cancelled:
            for proc in procs:
                try:
                    proc.terminate()
                except Exception:
                    pass


def leveldb_index(case_dir, jobs: list, version: str, *, failed=None, progress=None,
                  cancel_check=None) -> tuple[list, bool]:
    """Decode the planned LevelDB/IndexedDB folders for Keyword Search and
    save their rows in casecache.db's leveldb_search_index, from
    LEVELDB_POOL_MIN_JOBS folders on worker processes. Rows from another
    decode-logic version are cleared first, so the table never mixes
    versions. A folder that cannot be read in full gets no rows, so it
    stays "not indexed" and is tried again next run. Returns (failed
    [(ui_path, reason)], cancelled). *progress(done, total)*."""
    from db_utils import save_leveldb_search_records, clear_leveldb_search_index
    from leveldb_viewer import run_leveldb_search_index, LevelDbIndexError
    cancel_check = cancel_check or _never
    failed, cancelled = list(failed or []), False
    total = len(jobs)
    try:
        db = _open_cache_db(case_dir)
    except Exception as exc:
        failed += [(j['ui_path'], f"case cache could not be opened ({exc})") for j in jobs]
        return failed, False
    with closing(db):
        if _leveldb_index_rows_version(db) != version:
            clear_leveldb_search_index(db)
        save_blob(db, _LEVELDB_ROWS_VERSION_KEY, '1', version.encode())
        pool = start_leveldb_pool(len(jobs))
        if pool is not None:
            cancelled = leveldb_index_on_pool(pool, db, jobs, failed, progress=progress,
                                              stopping=cancel_check)
        else:
            pace = off_window.Pace()
            for i, job in enumerate(jobs):
                if cancel_check():
                    cancelled = True
                    break
                try:
                    rows = run_leveldb_search_index(job)
                    save_leveldb_search_records(db, job['ui_path'], rows)
                except Exception as exc:
                    reason = (str(exc) if isinstance(exc, LevelDbIndexError)
                              else f"{type(exc).__name__}: {exc}")
                    _leveldb_fail(failed, job, reason)
                if progress and pace.due(i + 1, total):
                    progress(i + 1, total)
    return failed, cancelled

