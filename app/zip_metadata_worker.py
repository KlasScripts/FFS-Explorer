"""A case's first open and every later load (ZipMetadataWorker): the archive parse in a child process, nested and embedded items added to the tree, and the parse-tail wait. Moved from ffs-explorer.py."""
import app_prefs
import file_table
import gc
import nested_archive
import off_window
import os
import startup_log
import threading
import time
import traceback
from adapters import FfsAdapter
from contextlib import closing
from db_utils import OldSchemaError, _open_cache_db, _open_results_db, check_cache_schema, check_results_schema, complete_run_log, load_folder_data, load_guid_bundle_map, open_blob, start_run_log
from ffs_metadata import SNAPSHOT_KEY as _SNAPSHOT_KEY, SNAPSHOT_VERSION as _SNAPSHOT_VERSION, _find_missing_plists, _folder_file_counts, _parse_child as _ffs_parse_child, frozenset_in_steps, parse_archive_metadata, persist_result, unpack_snapshot
from file_table import ZipPaths as _ft_ZipPaths
from file_table_model import _meta_col_keys_for
from file_types import _get_file_type
from process_stages import _disambiguated_names, _read_embedded_media, _read_nested_archives
from zip_cd_cache import is_valid as _cd_cache_valid, matches_archive as _cd_matches_archive, save as _cd_cache_save
from PySide6.QtCore import QThread, Signal


# Parse children still finishing after reporting done (they count the
# header-scan tiers then), by case folder; wait_for_parse_tail joins one.
_PARSE_TAILS: dict = {}


def wait_for_parse_tail(case_dir, timeout: float = 300) -> None:
    """Wait (off the GUI thread) until the case's parse child has saved
    its header-scan tier counts and ended."""
    proc = _PARSE_TAILS.pop(case_dir, None)
    if proc is None:
        return
    try:
        proc.join(timeout)
        if proc.is_alive():
            proc.terminate()
    except Exception:
        pass


def _recover_nested_records(case_dir: str, ui_metadata: dict,
                            zip_path: str | None = None, adapter=None) -> None:
    """Re-record unpacked nested archives whose casecache.db rows were lost
    at a cache rebuild (nested_archive.recover_missing_records), and log
    what was done in run_log. Never raises."""
    try:
        res = nested_archive.recover_missing_records(case_dir, ui_metadata, _get_file_type,
                                                     zip_path=zip_path, adapter=adapter)
    except Exception as exc:
        res = {'recovered': 0, 'unmatched': [], 'error': f"{type(exc).__name__}: {exc}"}
    if not (res.get('recovered') or res.get('error')):
        return     # nothing done (an unmatched file alone is not re-logged every open)
    note = (f"{res['recovered']} unpacked archive(s) re-recorded after a cache rebuild"
            + (f"; {len(res['unmatched'])} stored file(s) match no archive in this "
               f"extraction: {', '.join(res['unmatched'][:10])}" if res.get('unmatched') else '')
            + (f"; error: {res['error']}" if res.get('error') else ''))
    try:
        with closing(_open_results_db(case_dir)) as db:
            run_id = start_run_log(db, 'nested_archive_recovery', notes=note)
            complete_run_log(db, run_id, processed=res.get('recovered', 0),
                             output_rows=res.get('recovered', 0), notes=note)
    except Exception:
        pass


def _android_user_data_for(folder_map: dict) -> str:
    """The parent path of the DCIM folder, or '' if not found. Skips paths
    under private/, which are iOS-specific."""
    for path in folder_map:
        if path.startswith('private/'):
            continue
        if path == 'DCIM' or path.endswith('/DCIM'):
            return path.rsplit('/DCIM', 1)[0] if '/' in path else ''
    return ''


# A parse child's errors that say the child could not work (a module missing
# from the build, memory, the file system), not that the archive's data
# could not be parsed: only these are retried in the window's process.
_CHILD_ONLY_ERRORS = ('ImportError', 'ModuleNotFoundError', 'MemoryError', 'OSError',
                      'PermissionError', 'EOFError', 'BrokenPipeError')


class _OpenCancelled(Exception):
    """The open was cancelled: a newer open replaced it (_retire_worker) or
    the window is closing. ZipMetadataWorker.run ends without a tree and
    without saving."""


def _end_process_tree(proc, grace: float = 2.0) -> None:
    """End a child process and every process it started. Terminating only
    the child leaves its worker pool running on its own: a spawned
    ProcessPoolExecutor's workers outlived their terminated owner (checked
    2026-11-28, review of the first open), and they are then no longer
    the app's. The child is paused first, so it cannot start another while
    its processes are listed (psutil); without psutil only the child is
    ended."""
    kids = []
    try:
        import psutil
        p = psutil.Process(proc.pid)
        try:
            p.suspend()
        except Exception:
            pass
        kids = p.children(recursive=True)
    except Exception:
        pass
    for k in kids:
        try:
            k.kill()
        except Exception:
            pass
    try:
        if proc.is_alive():
            proc.kill()
        proc.join(grace)
    except Exception:
        pass
    if kids:
        try:
            import psutil
            psutil.wait_procs(kids, timeout=grace)
        except Exception:
            pass


def _nested_inject_plan(archives, metadata=None) -> dict | None:
    """What _inject_nested_archives adds, worked out without touching the
    window's state (Qt-free; ZipMetadataWorker makes it at case open, B-93):
    the archive map, each archive's children, their metadata and types, and
    the child paths the file table doesn't hold (for _set_metadata_many)."""
    if archives is None:
        return None
    archive_map, folders, meta, overrides, virtual = {}, [], {}, {}, set()
    for ui_path, stored_path, entries, rows in archives:
        archive_map[ui_path] = {'stored_path': stored_path, 'entries': entries}
        children = []
        for vpath, m, ft in rows:
            virtual.add(vpath)
            children.append(vpath)
            meta[vpath] = m
            if ft != 'Other':
                overrides[vpath] = ft
        folders.append((ui_path, children))
    return {'archive_map': archive_map, 'folders': folders, 'meta': meta,
            'overrides': overrides, 'virtual': frozenset(virtual),
            'not_stored': file_table.stored_keys_absent(metadata, meta)
            if metadata is not None else None}


def _embedded_names_outdated(hits) -> bool:
    """Whether any live SQLite hit is saved under an older name
    (_inject_embedded_media renames them, on the window). Changes nothing."""
    import embedded_media_scan as _ems
    for h in hits:
        if h['source_kind'] == 'sqlite' and not h['recovered']:
            new = _ems.live_sqlite_display_name(
                h['source_ui_path'], h['location'], os.path.splitext(h['display_name'])[1])
            if new and new != h['display_name']:
                return True
    return False


def _ems_cache_body_files(container: str, location: str) -> tuple:
    import embedded_media_scan as _ems
    return _ems.cache_body_files(container, location)


def _embedded_inject_plan(hits, cache_sources, meta_of, metadata=None) -> dict:
    """What _inject_embedded_media adds for *hits* (names already current),
    worked out without touching the window's state (Qt-free; made by
    ZipMetadataWorker at case open, B-98): each container's children and
    their metadata, the containers' new sizes, the fallback types, and the
    paths the file table doesn't hold. meta_of(path) gives a container's
    metadata as the window has it after the nested-archive injection."""
    by_container: dict[str, list] = {}
    for h in hits:
        by_container.setdefault(h['source_ui_path'], []).append(h)
    meta, overrides, folders = {}, {}, []
    containers, cache_children, virtual = set(), set(), set()
    cache_body_files: set = set()
    for container, container_hits in by_container.items():
        container_meta = meta_of(container) or {}
        children = []
        total_size = 0
        names = _disambiguated_names(container_hits, lambda h: h['display_name'])
        for h, name in zip(container_hits, names):
            vpath = f"{container}/{name}"
            virtual.add(vpath)
            children.append(vpath)
            total_size += h['byte_length']
            child = {
                'size':                    h['byte_length'],
                '_display_name':           name,
                '_embedded_media_source':  h['extracted_path'],
                'mtime':                   None,
                '_em_container':           container,
                '_em_kind':                h['source_kind'],
                '_em_location':            h.get('location') or '',
                '_em_recovered':           bool(h.get('recovered')),
                '_em_partial':             (', PARTIAL ' in (h.get('recovery_source') or '')
                                            or '-carved-partial' in (h.get('display_name') or '')),
            }
            if h.get('notes'):
                child['notes'] = h['notes']
            if h['source_kind'] == 'cache':
                # A Simple Cache record holds exactly one cached response,
                # so the record file's own times ARE this media's times
                # (owner decision, 2026-10-22): every time field the
                # archive format provides is passed through unchanged —
                # all four on GrayKey, mtime only on Cellebrite Android.
                # Never done for database/plist hits, whose container
                # times describe the whole container, not one item.
                for key, value in container_meta.items():
                    if key.endswith('time'):
                        child[key] = value
                child['source_url'] = (cache_sources.get(container) or {}).get('url') or ''
                child['_cache_record'] = container
                cache_children.add(vpath)
                cache_body_files.update(_ems_cache_body_files(container, h.get('location') or ''))
            meta[vpath] = child
            # Typed from the bytes the sweep classified, as a fallback
            # for a name whose extension says nothing (setdefault).
            overrides.setdefault(vpath, 'Video' if h['media_kind'] == 'video' else 'Picture')
        folders.append((container, children))
        containers.add(container)
        # _folder_total_size() is a precomputed-at-metadata-parse-time
        # cache with no notion of a synthetic folder like this one —
        # same reason _classify_entry/_build_entry_cols special-case
        # this container, mirroring the LevelDB precedent ("the
        # precomputed sum of all real record values") rather than the
        # container's own real on-disk file size.
        meta[container] = {**container_meta, 'size': total_size}
    return {'folders': folders, 'meta': meta, 'overrides': overrides,
            'containers': frozenset(containers), 'virtual': frozenset(virtual),
            'cache_children': frozenset(cache_children),
            'cache_body_files': frozenset(cache_body_files),
            'meta_keys': _meta_col_keys_for({p: meta[p] for p in virtual}),
            'not_stored': file_table.stored_keys_absent(metadata, meta)
            if metadata is not None else None}


class ZipMetadataWorker(QThread):
    """Background thread that loads and processes an FFS archive. Steps:
      1. Open the zip
      2. Detect the archive format (Graykey / Cellebrite iOS / Cellebrite Android)
      3. Load the GUID→bundle-ID map from cache or build it from the archive
      4. Build ui_metadata (path → timestamps/size dict) via the format adapter
      5. Build the folder tree hierarchy
      6. Identify UUID app-container folders with missing plist metadata
      7. Compute folder sizes (from cache if available, otherwise calculated)
      8. Emit metadata_ready so the UI tree can appear immediately
      9. Persist GUID map and folder sizes to the SQLite case database
    The parse itself is ffs_metadata.parse_archive_metadata (child process,
    or this thread if the child cannot run); the header scan runs from
    Process Case, not here.
    """
    status_update        = Signal(str)    # message
    # All `object`, never `dict`: PySide6 turns a `dict` signal argument
    # into a QVariantMap, deep-copying ui_metadata (830k entries on
    # IOS17) to C++ on emit and back on delivery. Measured in the frozen
    # exe with py-spy: ~8 s on this thread holding the GIL, then ~10 s on
    # the GUI thread (the reopen's two longest freezes). `object` hands over
    # the same Python objects, so every emit site below must stop using
    # (or pass a copy of) anything it still reads after emitting.
    metadata_ready       = Signal(object, object, object, object, object, object, object, object, object)  # ui_metadata, folder_map, guid_to_bundle, zip_names, adapter, missing_plist_paths, folder_sizes, zip_ui_paths, metadata_only_folders
    # (result dict | None, is_new): ios_system_check's result for this case
    # (None = not iOS / not checkable); is_new when it was made this open.
    system_check_ready   = Signal(object, bool)
    system_check_finished = Signal()    # the check thread ended (with or without a result)
    # the zip at this path is not the one the case was made from
    # (zip_cd_cache.matches_archive): the message to show; the open ends
    archive_mismatch     = Signal(str)

    def __init__(self, zip_path: str, case_dir: str | None = None):
        super().__init__()
        self.zip_path = zip_path
        self.case_dir = case_dir

    def _stop_if_cancelled(self) -> None:
        if self.isInterruptionRequested():
            raise _OpenCancelled()

    def _build_zip_index(self) -> None:
        """Build the zip index in a child process when the case has none
        (or an older one), saying so; everything after only opens it. If
        the child cannot run, the first open_index builds it here as
        before."""
        import zip_cd_cache
        import zip_index
        path = zip_index.index_path(self.zip_path, self.case_dir)
        try:
            if zip_index.is_current(path, require_offsets=True) and os.path.getmtime(path) >= os.path.getmtime(
                    zip_cd_cache.cache_path(self.zip_path, self.case_dir)):
                return
        except OSError:
            pass
        self.status_update.emit("Indexing the archive's file list (once per case; "
                                "on a big extraction this takes a minute)…")
        try:
            import multiprocessing as mp
            # Not a daemon: the child reads the directory on worker
            # processes of its own (zip_index.parse_directory), which a
            # daemon process may not start. It is stopped on cancel below
            # and ends by itself within seconds otherwise.
            proc = mp.get_context('spawn').Process(
                target=zip_cd_cache.build_index_child,
                args=(self.zip_path, self.case_dir, app_prefs._EMBEDDED_MEDIA_PROCESSES), daemon=False)
            proc.start()
            while proc.is_alive():
                proc.join(0.2)
                if self.isInterruptionRequested():
                    # with the workers it started; the open stops here (the
                    # caller tells an early parse child to stop)
                    _end_process_tree(proc)
                    raise _OpenCancelled()
            if proc.exitcode != 0:
                # The index write is atomic, so nothing half-written is
                # left; the first open_index builds it here instead. Said,
                # not silent.
                msg = (f"The archive index child process ended with code {proc.exitcode}; "
                       "indexing in this process instead…")
                startup_log.message('warning', msg)
                self.status_update.emit(msg)
        except _OpenCancelled:
            raise
        except Exception as exc:
            self.status_update.emit(f"Indexing in this process instead ({exc})…")

    def _update_case_names(self) -> None:
        """Bring a case made by an older version up to the file-name rule
        (ASSUMPTIONS.md A-80; case_names.py). Once per case; before the
        saved folder tree is used, since that tree holds the old names."""
        import case_names
        import zip_cd_cache
        try:
            summary = case_names.migrate(
                self.zip_path, self.case_dir,
                lambda: zip_cd_cache.open_index(self.zip_path, self.case_dir))
        except Exception as exc:
            self.status_update.emit(f"Warning: could not update this case's file names: {exc}")
            return
        if summary:
            n = sum(summary["paths_changed"].values())
            self.status_update.emit(
                f"Updated {len(summary['names']):,} file names from an older version "
                f"({n:,} stored paths; see the run log). Rebuilding the folder tree…")

    def _start_system_check(self) -> None:
        """_run_system_check on its own thread, beside the parse instead of
        before it: on a first open the parse waited ~4 s for it (synthetic
        iPhone, 2026-11-18), and its result is not used by the parse. Says
        system_check_finished when it ends; Process Case on a new case waits
        for that, so the notice still comes first."""
        def _run():
            try:
                self._run_system_check()
            finally:
                try:
                    self.system_check_finished.emit()
                except RuntimeError:
                    pass          # this load's worker is gone (a newer load)
        threading.Thread(target=_run, name='ffs-systemcheck', daemon=True).start()

    def _run_system_check(self) -> None:
        """Signs of jailbreaking or sideloading, and how much of the iOS
        system partition (not included, A-82) this extraction holds
        (ios_system_check.py, A-83). Once per case: a stored result is
        handed over as it is. Needs the case's zip index, so it runs once
        the .zcd exists."""
        import ios_system_check
        if getattr(self, '_system_check_done', False):
            return
        self._system_check_done = True
        try:
            with closing(_open_results_db(self.case_dir)) as db:
                stored = ios_system_check.load(db)
            if stored is not None:
                self.system_check_ready.emit(stored, False)
                return
            # In a child process (ios_system_check.run_for_case), which saves
            # the result; this thread only waits for it.
            try:
                import multiprocessing as mp
                proc = mp.get_context('spawn').Process(
                    target=ios_system_check.run_for_case,
                    args=(self.zip_path, self.case_dir), daemon=True)
                proc.start()
                while proc.is_alive():
                    proc.join(0.2)
                    if self.isInterruptionRequested():
                        proc.terminate()
                        return
                ran = proc.exitcode == 0
            except Exception:
                ran = False
            if ran:
                with closing(_open_results_db(self.case_dir)) as db:
                    stored = ios_system_check.load(db)
                self.system_check_ready.emit(stored, stored is not None)
                return
            # No child: the same body here (slower for the window, same result)
            result = ios_system_check.run_and_save(self.zip_path, self.case_dir)
            self.system_check_ready.emit(result, result is not None)
        except Exception as exc:
            self.status_update.emit(f"Warning: the iOS system check could not run: {exc}")

    def _set_ui_extras(self, ui_metadata: dict, folder_map: dict,
                       folder_counts: dict | None = None, adapter=None) -> None:
        """Work on_metadata_ready needs that is too slow for the GUI thread,
        done here before metadata_ready is emitted (read back there from
        self.worker._ui_extras, the same hand-over as _local_extra_delta).
        In the frozen exe on IOS17 these cost ~0.7 s of frozen window:
        a scan of every entry for the metadata columns, and a second read
        of the 23 MB folder_data blob for the folder counts."""
        if folder_counts is None:
            folder_counts = {}
            if self.case_dir:
                try:
                    with closing(_open_cache_db(self.case_dir)) as db:
                        folder_counts, _ = load_folder_data(db)
                except Exception:
                    folder_counts = {}
        fresh_counts = False
        if len(folder_counts) < len(folder_map):
            # first open (or a re-parse): counted here, not on the GUI thread
            folder_counts = _folder_file_counts(folder_map, dict(folder_counts))
            fresh_counts = True
        self._ui_extras = {
            'file_counts':       folder_counts,
            'file_counts_fresh': fresh_counts,
            'meta_col_keys':     _meta_col_keys_for(ui_metadata),
            'android_user_data': _android_user_data_for(folder_map),
        }
        if self.case_dir:
            # Read here, applied by on_metadata_ready (0.27 + 0.1 s of
            # frozen window on IOS17 when read there).
            _recover_nested_records(self.case_dir, ui_metadata, self.zip_path, adapter)
            self._ui_extras['nested_archives'] = _read_nested_archives(self.case_dir)
            self._ui_extras['embedded_media'] = _read_embedded_media(self.case_dir)
            # and what injecting them adds, worked out here too, so the
            # window only applies it (B-93, B-98: ~2 s of frozen window)
            try:
                nested = _nested_inject_plan(self._ui_extras['nested_archives'], ui_metadata)
                self._ui_extras['nested_plan'] = nested
                read = self._ui_extras['embedded_media']
                if read is not None and read[0] and not _embedded_names_outdated(read[0]):
                    nested_meta = nested['meta'] if nested else {}

                    def meta_of(p):
                        m = nested_meta.get(p)
                        return m if m is not None else ui_metadata.get(p)
                    self._ui_extras['embedded_plan'] = _embedded_inject_plan(
                        read[0], read[1], meta_of, ui_metadata)
            except Exception:
                self._ui_extras.pop('nested_plan', None)
                self._ui_extras.pop('embedded_plan', None)

    def _try_load_from_snapshot(self, first_load: bool = False) -> bool:
        """Fast re-open: restore the previous load's full result from casecache.db.

        Skips the .zcd parse, format detection, metadata read (msgpack /
        extra fields), folder-tree build, and metadata-only scan.  Returns
        True if the snapshot was emitted, False to fall back to a full load.

        first_load only changes the status wording: right after the child
        process parsed the archive, "from local cache" reads as if the parse
        was thrown away.
        """
        # No garbage-collection passes while the snapshot's millions of
        # objects are made: each full pass walked all of them with the GIL
        # held (30-80 ms window stalls on IOS17, 2026-11-03). Switched back
        # on by on_metadata_ready right after gc.freeze() has moved them out
        # of later passes, or by _on_load_worker_finished / start_loading if
        # that never runs; here on any failure.
        gc.disable()
        if not self._try_load_from_snapshot_body(first_load):
            gc.enable()
            return False
        return True

    def _try_load_from_snapshot_body(self, first_load: bool) -> bool:
        try:
            with closing(_open_cache_db(self.case_dir)) as db:
                # Cheap existence/version probe first, so the status message
                # only appears once we know the snapshot will actually be used
                # (and before the heavy reads it describes, not after).
                blob = open_blob(db, _SNAPSHOT_KEY, _SNAPSHOT_VERSION)
                if blob is None:
                    return False
                with closing(blob):
                    folder_counts, folder_sizes = load_folder_data(db)
                    guid_to_bundle  = load_guid_bundle_map(db)
                    if not folder_sizes:
                        return False   # sizes are required downstream — full load
                    self.status_update.emit(
                        "Loading parsed metadata…" if first_load
                        else "Loading archive metadata from local cache…")
                    # Streamed, chunked deserialize: the blob feeds the
                    # unpacker directly (no second in-memory copy of a
                    # hundreds-of-MB snapshot), and the GIL is yielded
                    # between chunks so the GUI keeps animating.
                    snap = unpack_snapshot(blob, yield_cb=lambda: time.sleep(0),
                                           case_dir=self.case_dir)
            fmt, user_pfx, sys_pfx, old_layout = snap['adapter']
            ffs_adapter = FfsAdapter(fmt, user_pfx, sys_pfx, bool(old_layout))
            self._local_extra_delta = snap['delta']
            step = lambda: time.sleep(0)
            zip_names = frozenset_in_steps(snap['zip_names'], step)
            zui = snap['zip_ui_paths']
            if zui is None or isinstance(zui, (set, frozenset, _ft_ZipPaths)):
                zip_ui_paths = zui      # the file table's in-zip bits: no set made
            else:
                zip_ui_paths = frozenset_in_steps(zui, step)
            ui_metadata = snap['ui_metadata']
            folder_map  = snap['folder_map']
            metadata_only_folders = set(snap['metadata_only'])
        except Exception:
            # Still "no snapshot" (the archive is parsed again), but said:
            # a bad snapshot looked like a first open.
            import traceback
            startup_log.message('warning', "the case snapshot could not be read; "
                                f"parsing the archive again:\n{traceback.format_exc()}")
            return False

        # The saved map is the first parse's (plists + LaunchServices);
        # it is not repaired on later opens (ffs-notes review, B-76).
        missing_plist_paths = _find_missing_plists(folder_map, ffs_adapter, guid_to_bundle)
        self._set_ui_extras(ui_metadata, folder_map, folder_counts, adapter=ffs_adapter)
        # worked out when the snapshot was packed (None in an older snapshot)
        # (a set made here, in chunks: made on the window it took 57 ms of
        # frozen window at case open on 2.5 million entries)
        known = snap.get('empty_folders')
        self._ui_extras['empty_folders'] = (None if known is None
                                            else off_window.set_chunked(known))
        ldb = snap.get('leveldb_dirs')
        if ldb is None:
            # a snapshot from before they were kept (v0.50.47): worked out
            # here on the worker, not by the GUI thread at Process Case
            from ffs_metadata import _leveldb_dirs
            ldb = _leveldb_dirs(folder_map)
        self._ui_extras['leveldb_dirs'] = ldb
        self.metadata_ready.emit(
            ui_metadata, folder_map, guid_to_bundle, zip_names,
            ffs_adapter, missing_plist_paths, folder_sizes, zip_ui_paths,
            metadata_only_folders)
        return True

    def _run_parse_offloaded(self) -> bool:
        """Parse the archive and emit metadata_ready.

        Tries a child process first — true parallelism, GUI stays responsive.
        The child persists its result to casecache.db, so on success we simply
        load it back through the tested snapshot fast-path.  If the subprocess
        is unavailable for any reason, we compute in this thread instead
        (correct, just less responsive).  Returns True if metadata was emitted,
        False if parsing failed entirely (the error is on the status line;
        the open ends there).
        """
        self._parse_child_error = None
        if self._parse_in_subprocess():
            if self._try_load_from_snapshot(first_load=True):
                return True
            # Child reported done but the snapshot is unusable — fall through
            # to an in-thread parse rather than leaving the user with nothing.
        elif self._parse_child_error:
            last = self._parse_child_error.strip().splitlines()[-1]
            if not last.startswith(_CHILD_ONLY_ERRORS):
                # The parse itself failed on this archive: the same code on
                # the same data here would fail the same way, after minutes
                # of pure Python beside the window (8 s freezes on 2.9
                # million entries, 2026-12-05). Retried here only when the
                # child itself could not work (_CHILD_ONLY_ERRORS), could
                # not start, or died without a word.
                self.status_update.emit(f"Metadata parse error: {last}")
                return False
            self.status_update.emit("Parser process failed — retrying in-process.")

        self.status_update.emit("Parsing archive metadata…")
        try:
            result = parse_archive_metadata(
                self.zip_path, self.case_dir,
                status_cb=self.status_update.emit)
        except Exception as exc:
            self.status_update.emit(f"Metadata parse error: {exc}")
            return False
        try:
            self._emit_and_persist_result(result)
        except Exception as exc:
            self.status_update.emit(f"Metadata parse error: {exc}")
            return False
        return True

    def _spawn_parse_child(self, early: bool = False):
        """Start the parse child: (process, its message end, the end to tell
        it the index is ready, or None). *early*: started beside the index
        build; it unpacks the extraction's metadata meanwhile and waits for
        'go' (ffs_metadata._parse_child; owner request 2026-11-28). None if
        it cannot start."""
        try:
            # Cover the spawn gap: in a frozen exe, starting the child means
            # relaunching the executable (bootloader + interpreter + imports),
            # which can take seconds with no message of its own.
            self.status_update.emit("Starting parser process…")
            import multiprocessing as mp
            ctx = mp.get_context('spawn')
            recv_conn, send_conn = ctx.Pipe(duplex=False)
            ready_recv = ready_send = None
            if early:
                ready_recv, ready_send = ctx.Pipe(duplex=False)
            proc = ctx.Process(
                target=_ffs_parse_child,
                args=(send_conn, self.zip_path, self.case_dir, ready_recv),
                daemon=True,
            )
            proc.start()
            send_conn.close()   # parent only receives
            if ready_recv is not None:
                ready_recv.close()
            return proc, recv_conn, ready_send
        except Exception as exc:
            self.status_update.emit(f"Could not start parser process: {exc}")
            return None

    def _release_early_parse(self, go: bool) -> None:
        """Tell the early parse child to go on (the index is ready) or stop."""
        early = getattr(self, '_early_parse', None)
        if early is None or early[2] is None:
            return
        try:
            early[2].send('go' if go else 'stop')
            early[2].close()
        except Exception:
            pass
        self._early_parse = (early[0], early[1], None)
        if not go:
            self._early_parse = None
            try:
                early[0].join(timeout=2)
                if early[0].is_alive():
                    _end_process_tree(early[0])
                early[1].close()
            except Exception:
                pass

    def _parse_in_subprocess(self) -> bool:
        """Run the parse in a child process which persists to casecache.db.
        Returns True if it finished successfully, False on any failure (so the
        caller can fall back to an in-process parse)."""
        started = getattr(self, '_early_parse', None)
        self._early_parse = None
        if started is None:
            started = self._spawn_parse_child()
            if started is None:
                return False
        proc, recv_conn, _ready = started

        done = cancelled = False
        try:
            while True:
                if self.isInterruptionRequested():
                    cancelled = True     # a newer open, or the window closing
                    break
                if not recv_conn.poll(0.2):
                    if not proc.is_alive():
                        break       # died without reporting
                    continue
                try:
                    msg = recv_conn.recv()
                except EOFError:
                    break
                tag = msg[0]
                if tag == 'status':
                    self.status_update.emit(msg[1])
                elif tag == 'done':
                    done = True
                    break
                elif tag == 'error':
                    self._parse_child_error = str(msg[1])
                    print(f"[ffs parse subprocess]\n{msg[1]}")
                    # also in the log file: the console is not there in a
                    # frozen build, and this was invisible (2026-11-17)
                    try:
                        startup_log.message('error', f"first-open parse process failed:\n{msg[1]}")
                    except Exception:
                        pass
                    break
        finally:
            recv_conn.close()
            if done:
                # still counting the header-scan tiers (ffs_metadata
                # _parse_child): not waited for here; the tier count waits
                _PARSE_TAILS[self.case_dir] = proc
            elif cancelled:
                _end_process_tree(proc)
            else:
                proc.join(timeout=10)
                if proc.is_alive():
                    _end_process_tree(proc)
        if cancelled:
            # not False: that would start the parse again in this thread
            raise _OpenCancelled()
        return done

    def _emit_and_persist_result(self, result: dict):
        """Emit metadata_ready from an in-thread parse result, then persist the
        snapshot / guid map / folder sizes to the case DB."""
        fmt, user_pfx, sys_pfx, old_layout = result['adapter_args']
        ffs_adapter = FfsAdapter(fmt, user_pfx, sys_pfx, bool(old_layout))
        self._local_extra_delta = result['delta']
        zip_names    = frozenset(result['zip_names'])
        zip_ui_paths = result['zip_ui_paths']
        ui_metadata  = result['ui_metadata']
        folder_map   = result['folder_map']
        guid_to_bundle = result['guid_to_bundle']
        folder_sizes   = result['folder_sizes']
        missing_plist_paths = _find_missing_plists(
            folder_map, ffs_adapter, guid_to_bundle)

        # Emit first — the UI tree appears immediately; DB writes follow.
        # persist_result still reads guid_to_bundle/folder_sizes after this
        # emit (the snapshot itself is already packed), so the GUI gets its
        # own shallow copies of those two (str/int values only).
        self._set_ui_extras(ui_metadata, folder_map, adapter=ffs_adapter)
        self.metadata_ready.emit(
            ui_metadata, folder_map, dict(guid_to_bundle), zip_names,
            ffs_adapter, missing_plist_paths, dict(folder_sizes), zip_ui_paths,
            set(result['metadata_only']))
        try:
            persist_result(self.case_dir, result)
        except Exception as exc:
            # said, never swallowed: an unsaved snapshot means every later
            # open of this case parses the archive again
            import traceback
            try:
                startup_log.message('error', "saving the case snapshot failed (the next open "
                                    f"will parse the archive again):\n{traceback.format_exc()}")
            except Exception:
                pass
            self.status_update.emit(f"Could not save the case snapshot ({type(exc).__name__}: {exc}); "
                                    "the next open will parse the archive again.")

    def run(self):
        try:
            self.status_update.emit("Opening Archive...")
            self._local_extra_delta: int | None = None

            if self.case_dir:
                try:
                    check_cache_schema(self.case_dir)
                except OldSchemaError:
                    self.status_update.emit(
                        "Old casecache.db detected — rebuilding cache database…")
                    try:
                        os.remove(os.path.join(self.case_dir, 'casecache.db'))
                    except OSError:
                        pass
                try:
                    check_results_schema(self.case_dir)
                except OldSchemaError as e:
                    self.status_update.emit(
                        f"Warning: {e}")

            # Before anything of the case is used: is the zip at this path
            # still the one the case was made from? (owner review
            # 2026-11-28: a re-export saved under the same name opened as
            # the old case.) Compared by content, not by date modified;
            # about 128 KiB of reads, nothing written.
            if (self.case_dir and _cd_cache_valid(self.zip_path, self.case_dir)
                    and _cd_matches_archive(self.zip_path, self.case_dir) is False):
                msg = ("The archive at this path is not the one this case folder was made "
                       f"from:\n\n{self.zip_path}\n\nIts file list differs from the copy saved in "
                       f"the case folder ({self.case_dir}). Nothing was opened. Open it with a "
                       "new case folder, or put the original archive back at this path.")
                try:
                    startup_log.message('error', 'archive mismatch on open: ' + msg.replace('\n', ' '))
                except Exception:
                    pass
                self.status_update.emit("Error: the archive does not match this case folder; "
                                        "nothing was opened.")
                self.archive_mismatch.emit(msg)
                return

            if self.case_dir and _cd_cache_valid(self.zip_path, self.case_dir):
                self._build_zip_index()
                self._update_case_names()
                self._start_system_check()
            self._stop_if_cancelled()

            # Fast path: a previous load of this archive left a snapshot in the
            # cache DB — re-emit it and skip all archive I/O and derivations.
            if self.case_dir and self._try_load_from_snapshot():
                return

            # ── Open the archive ──────────────────────────────────────────────
            if self.case_dir:
                # Ensure local .zcd exists — copy on first open, always use local copy
                if not _cd_cache_valid(self.zip_path, self.case_dir):
                    self.status_update.emit(
                        "Copying central directory to case folder (first open — may be slow on network)…")
                    _t0 = time.monotonic()
                    _saved = _cd_cache_save(
                        self.zip_path, self.case_dir,
                        progress_cb=lambda done, total: self.status_update.emit(
                            f"Copying central directory… {done / max(total, 1):.0%}"),
                    )
                    if not _saved:
                        raise RuntimeError(
                            "Failed to read the archive's central directory — "
                            "the zip file may be corrupted or truncated.")
                    _elapsed = time.monotonic() - _t0
                    self.status_update.emit(
                        f"Central directory copied to case folder in {_elapsed:.1f}s.")
                    # The parse starts now, beside the index build: it reads
                    # the extraction's own metadata (one C unpack, 0.7 s on
                    # IOS17, 3.3 s on 2.19 million entries) while the index
                    # is built, and goes on once the index and the case
                    # names are done (2026-11-28).
                    self._early_parse = self._spawn_parse_child(early=True)
                    try:
                        self._build_zip_index()
                        self._update_case_names()
                        self._stop_if_cancelled()
                    except BaseException:
                        self._release_early_parse(False)
                        raise
                    self._release_early_parse(True)
                    self._start_system_check()
                self._stop_if_cancelled()

                # The one parse, parse_archive_metadata: in a child process
                # (its own interpreter, so the window stays responsive), or in
                # this thread if the child cannot run. If both fail, the error
                # is already on the status line and the open ends here: there
                # is no second, older parse (ffs-notes case-creation review,
                # 2026-11-26).
                self._run_parse_offloaded()
                return
            # No case folder: unreachable from the UI (start_loading returns
            # before building this worker without one).
            raise RuntimeError("ZipMetadataWorker requires a case_dir")
        except _OpenCancelled:
            # nothing shown, nothing saved: the parse child and the index
            # build were ended with the processes they started
            early, self._early_parse = getattr(self, '_early_parse', None), None
            if early is not None:          # told to go just before the cancel
                _end_process_tree(early[0])
            self.status_update.emit("Open cancelled.")
        except Exception as e:
            self.status_update.emit(f"Error: {str(e)}")
