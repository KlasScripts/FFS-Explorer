"""case_open.py — opening a case in the window: start_loading (case folder,
the metadata worker), on_metadata_ready (the parsed file list into the
window), building the tree, the case-meta load jobs (_start_case_meta_load),
header-tier counts, the iOS System Check notice, Process Case on a new case
(_open_process_dialog_for_new_case, _after_case_ready), and the case lock
and open timing shown while it runs (_CaseLockOverlay). Moved verbatim from
ffs-explorer.py (step 2f, 2026-12-19); FastZipBrowser inherits CaseOpenMixin."""
import gc
import os
import stage_timing
import time
import zipfile
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QTextEdit, QVBoxLayout, QWidget)
from adapters import FfsAdapter
from app_prefs import _worker_setting_text
from bg_pools import _CASE_OPEN_POOL
from contextlib import closing
from db_utils import (
    _open_cache_db, _open_results_db, load_attachment_links, load_case_setting,
    load_duplicate_files, load_folder_data, load_header_types, load_media_metadata,
    load_media_metadata_other, load_possible_duplicates, save_case_setting)
from duplicate_scan import _duplicate_groups_for, _without_hidden_captures
from file_table_model import FileTableModel
from functools import partial
from header_counts import _header_tier_counts_cached
from header_scan_helpers import _upgrade_header_scan_count
from itertools import islice
from photo_assets import _build_photo_index
from process_stages import _build_cached_zip_view, _copy_metadata
from zip_cd_cache import CachedZipView, load as _cd_cache_load
from zip_metadata_worker import wait_for_parse_tail, ZipMetadataWorker


class _CaseLockOverlay(QLabel):
    """The note over the window while a case is opened (_set_case_lock):
    covers the central area and follows its size."""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        # an explicit colour: the host is disabled, and a disabled label
        # would otherwise be drawn greyed out
        self.setStyleSheet("background: rgba(128, 128, 128, 90); color: #1a1a1a; "
                           "font-size: 17px; font-weight: bold;")
        host.installEventFilter(self)
        self.hide()

    def eventFilter(self, obj, event):
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
        return False

    def show_over(self, text: str) -> None:
        self.setText(text)
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()


class CaseOpenMixin:
    def _open_new_ffs(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open ZIP", "", "ZIP (*.zip)")
        if path:
            self.start_loading(path)

    def start_loading(self, zip_path):
        case_dir = self._get_or_ask_case_dir(zip_path)
        if case_dir is None:
            return   # user cancelled the dialog
        self._shutdown_mcp_server("archive changed")
        # Hand the previous case's objects back to the garbage collector
        # (frozen in on_metadata_ready) so whatever it still held can be freed.
        gc.unfreeze()
        gc.enable()   # in case a previous load paused it and never finished
        self._reset_views_for_new_case()     # its counts and view were the previous case's
        self._selected_only_tree_stale = False
        self._case_dir = case_dir
        # how long opening takes and how much of the machine it uses
        # (stage_timing.tsv in the case folder, written in _after_case_ready)
        self._open_timing = stage_timing.StageLog(case_dir, _worker_setting_text())
        self._open_timing.begin('open_case')
        self._photo_index = {}        # rebuilt in on_metadata_ready
        self._media_exif = {}         # rebuilt in _start_case_meta_load
        # Both belong to the previous archive; rebuilt in _start_case_meta_load.
        self._empty_folder_entries = None
        self._empty_folder_seq = getattr(self, '_empty_folder_seq', 0) + 1
        self._header_tier_counts = None
        self._header_tier_count_seq += 1
        self._attachment_links = {}   # rebuilt in _start_case_meta_load
        self._duplicate_files = {}    # rebuilt in _start_case_meta_load
        self._possible_duplicates = {}    # same size + CRC32, not read (duplicate_scan.POSSIBLE)
        self._duplicate_groups: dict = {}   # md5 -> every member ui_path, rebuilt alongside
        self._photos_prompt_shown = False
        self.zip_path = zip_path
        # Clear search UI from the previous archive
        self._stop_keyword_search()
        self.search_field.clear()
        self.search_results_model.clear()
        self.search_results_model.setHorizontalHeaderLabels(["Name", "Hits", "Context", "Offset"])
        self._search_folder_items.clear()
        self._search_file_items.clear()
        self._search_reset_hit_store()
        self._pending_db_hits.clear()
        self.search_status.setText("No search running")
        self.center_tabs.setCurrentIndex(0)
        # LevelDB/IndexedDB indexing for Keyword Search is no longer
        # eagerly auto-run at load time (moved 2026-10-12 into an
        # explicit, checked-by-default Process Case stage — direct
        # request: "the leveldb processing... is do[ne] after the data
        # is loaded into the gui and at the same time that the process
        # dialog opens[;] can we instead have it as an option in the
        # process case" — it used to race the Process Case dialog
        # opening for a brand-new case, competing for the same CPU/UI
        # thread). The tab is no longer disabled here either — unlike
        # the LevelDB-specific grey-out this replaces, there's nothing
        # left here it would be waiting ON; search just runs with
        # whatever LevelDB coverage this case currently has, exactly
        # like every other optional Process Case stage already works
        # when skipped. See ProcessDialog's own "Index LevelDB..."
        # checkbox for where this moved to.
        self._load_recent_searches_from_db()
        self._log(f"SESSION START — Archive loaded: {zip_path}")
        self._reset_tree_model()
        self.tree_view.setModel(self.tree_model)
        self.tree_view.selectionModel().currentChanged.connect(self._on_tree_current_changed)
        self._reset_search_for_archive()
        # Clear hex viewer from the previous archive
        # Cooperative, never terminate(): killing a thread mid-read can leave
        # Python and the file handle in an undefined state (2026-11-21).
        self._stop_hex_worker()
        self._hex_entry        = None
        self._hex_file_size    = 0
        self._hex_bytes_loaded = 0
        self._hex_view_start   = 0
        self._hex_ui_path      = ""
        self._pending_hex_jump = None
        self._hex_loading_more = False
        self.hex_view.clear()
        self.hex_label.setText("No file selected")
        self.hex_progress_bar.hide()

        # Retire any running thumbnail worker from the previous archive
        # (no blocking wait — it may be inside a long ffmpeg call)
        self._retire_worker(self._thumb_worker)
        self._thumb_worker = None
        self._retire_worker(self._media_page_prefetch_worker)
        self._media_page_prefetch_worker = None
        self._media_model.set_items([])
        self._media_delegate.clear()
        self._media_delegate.set_seen_paths(set())
        self._media_delegate.set_bookmark_colors({})
        self._media_all_paths = []
        self._media_page_index = 0
        self._media_page_nav_widget.setVisible(False)
        self._media_status.setText("Select a folder to view media")
        # Clear the file browser immediately so the previous archive's
        # content is not shown while the new one is loading.
        self._set_file_model(FileTableModel(self.file_headers))
        self._update_filter_columns(self.file_headers)
        self.table_status_label.setText("")
        self._view_path = ""
        self._checked_folders = set()
        self._checked_files = set()
        self._active_bookmark_group_id = None
        self._active_bookmark_group_paths = set()
        self._partial_folders = set()
        self._prev_checked_folders_snapshot = set()
        self._selected_only_mode = False
        self._selected_only_scope = set()
        self._tree_last_selected_path = None
        self._tree_last_selected_path_by_branch = {False: None, True: None}
        # True once the tick-based selection has changed since it last
        # exactly matched an already-saved bookmark group (a fresh load
        # from clicking a group, or a brand-new empty case, both start
        # clean) — added 2026-10-01, see _selection_at_risk().
        self._selection_dirty = False
        self._tick_triggered_by_table = False
        self._selected_only_chk.blockSignals(True)
        self._selected_only_chk.setChecked(False)
        self._selected_only_chk.blockSignals(False)
        self._selected_file_path = None
        self._selected_media_path = None
        self._pending_media_selection = None
        # nothing of the previous case left in the preview panel (owner
        # request 2026-11-28): its file's bytes, text, database or SEGB
        # stream, with their background readers stopped
        self._clear_all_previews()
        self._bm_clear_for_case()     # the Bookmarks tab's list and last row too
        self._media_context = None
        self._media_showing_embedded = False
        self._media_showing_user_only = False
        self._media_bookmarked_paths = set()
        self._media_bookmark_colors = {}
        # Busy/indeterminate (range 0,0) so the bar keeps animating for the whole
        # load — a static bar looked hung.  Hidden only once BOTH the tree has
        # finished populating and the worker thread is done (covers any header
        # scan that runs after metadata_ready); see _maybe_hide_load_progress.
        self._tree_done   = False
        self._worker_done = False
        self._metadata_ready_fired = False
        self._load_start = time.monotonic()
        self._case_open_begin()
        # Retire any still-running worker from a previous archive first — same
        # non-blocking pattern as _thumb_worker above, so a stale worker can
        # never clobber this load's state or crash on GC while running.
        self._retire_worker(getattr(self, 'worker', None))
        # header_scan_tier is always 0 here (no automatic scan) — the
        # examiner picks tiers explicitly via Process Case, opened
        # (pre-ticked, not auto-run) right after the first-load
        # Timestamp Display dialog's OK; see
        # _open_process_dialog_for_new_case. This SUPERSEDES a design
        # from earlier the same day (2026-09-25) where CaseSettingsDialog
        # itself chose a tier and triggered a real background scan here —
        # see that class's own docstring and CLAUDE.md for the full
        # history of what replaced it and why (direct instruction:
        # "instead of doing the head[er] scan in the background can we
        # instead just... after the user has selected how they want to
        # deal with the time and date[,] the ok should be tied to opening
        # process case").
        self.worker = ZipMetadataWorker(zip_path, case_dir=self._case_dir)
        self.worker.status_update.connect(self.status_bar.showMessage)
        self.worker.metadata_ready.connect(self.on_metadata_ready)
        self.worker.archive_mismatch.connect(
            lambda msg: QMessageBox.critical(self, "Archive Mismatch", msg))
        self.worker.finished.connect(self._on_load_worker_finished)
        self._ios_system_check = None
        self._system_notice_pending = False
        self._system_check_act.setEnabled(False)
        self._system_check_seq = getattr(self, '_system_check_seq', 0) + 1
        _seq = self._system_check_seq
        self.worker.system_check_ready.connect(
            lambda result, is_new, seq=_seq: self._on_system_check_ready(result, is_new, seq))
        self._system_check_arrived = False
        self.worker.system_check_finished.connect(
            lambda seq=_seq: setattr(self, '_system_check_arrived', True)
            if seq == getattr(self, '_system_check_seq', 0) else None)
        self.worker.start()

    def _open_process_dialog_for_new_case(self) -> None:
        """Opens Process Case with sensible defaults pre-ticked for a
        brand-new case, right after the first-load Timestamp Display
        dialog's OK — added 2026-09-26, direct request replacing the
        earlier automatic-background-header-scan design (see
        CaseSettingsDialog's own docstring, and start_loading's comment
        above, for the superseded mechanism this replaces): "instead of
        doing the head[er] scan in the background can we instead just[,]
        after the user has selected how they want to deal with the time
        and date[,] the ok should be tied to opening process case and the
        hash check should be checked[,] the tier one should be ticked,
        zip and embedded media." Integrity defaults to checked already
        for any fresh case (ProcessDialog.__init__'s own
        self._load_last_integrity_run() is None check) — nothing extra
        needed for that one.

        Deliberately does NOT auto-run (unlike auto_archive_selection's
        own Search-Coverage-reminder use, or the design this replaces) —
        the examiner reviews these pre-ticked defaults and clicks Run
        themselves. This now bundles a full header scan + archive
        extraction + embedded-media sweep, a real combined cost worth a
        deliberate confirmation rather than firing unattended the moment
        a case is created."""
        if not self.zip_path:
            return
        # The system check runs beside the parse (_start_system_check): its
        # notice comes first, so wait for it to end (at most a minute).
        waited = getattr(self, '_process_dialog_waits', 0)
        if not getattr(self, '_system_check_arrived', True) and waited < 300:
            self._process_dialog_waits = waited + 1
            QTimer.singleShot(200, self._open_process_dialog_for_new_case)
            return
        self._process_dialog_waits = 0
        if getattr(self, '_system_notice_pending', False):
            self._show_system_check_dialog()   # what the case leaves out, first
        self._open_process_dialog(preselect_nested=True, preselect_header_scan=True,
                                  preselect_embedded_media=True)

    def on_metadata_ready(self, data, folder_map, guid_map, zip_names, ffs_adapter, missing_plist_paths, folder_sizes, zip_ui_paths=None, metadata_only_folders=None):
        self._metadata_ready_fired = True
        # Precomputed on the worker thread (ZipMetadataWorker._set_ui_extras);
        # each item falls back to being computed here if it's missing.
        extras = getattr(self.worker, '_ui_extras', None) or {}
        # Read on the worker; used once by the _inject_* calls below.
        self._prefetched_nested_archives = extras.get('nested_archives')
        self._prefetched_embedded_media = extras.get('embedded_media')
        self._prefetched_nested_plan = extras.get('nested_plan')
        self._prefetched_embedded_plan = extras.get('embedded_plan')
        self.full_metadata = data
        self.folder_map = folder_map
        # parsed LevelDB folders from the snapshot (None: work them out)
        self._stored_leveldb_dirs = extras.get('leveldb_dirs')
        # New case: research colors depend on this device's iOS version
        self._research_row_cache = {}
        self._research_ios_cache = None
        self.guid_to_bundle = guid_map
        self.zip_names = zip_names
        self._adapter = ffs_adapter
        # the shared ignore list's app entries resolve through this case's
        # GUID map, in this process and in Process Case's stage process
        ffs_adapter.set_guid_map(guid_map, folder_map)
        self._android_user_data_path = (
            extras['android_user_data'] if 'android_user_data' in extras
            else self._detect_android_user_data(folder_map))
        self._missing_plist_paths = set(missing_plist_paths)
        self._folder_sizes = folder_sizes
        self._zip_ui_paths = zip_ui_paths
        self._metadata_only_folders = metadata_only_folders or set()
        self._header_type_overrides = {}
        self._media_exif = getattr(self, '_media_exif', {}) or {}
        self._attachment_links = getattr(self, '_attachment_links', {}) or {}
        self._duplicate_files = getattr(self, '_duplicate_files', {}) or {}
        self._recompute_duplicate_groups()
        self._file_count_cache = {}
        if 'file_counts' in extras:
            # Already read by the worker, which loads the same folder_data
            # blob for the sizes anyway (23 MB on IOS17, so not "tens of ms").
            self._file_count_cache = extras['file_counts']
        elif self._case_dir:
            # Counts stay synchronous: row building falls back to a full
            # recursive walk for any uncached folder — async here would
            # reintroduce that stall.
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    self._file_count_cache, _ = load_folder_data(db)
            except Exception:
                pass
        if self._zip_handle:
            # CachedZipView holds no real handle of its own and
            # deliberately has no close() -- only a real zipfile.ZipFile
            # (the fallback case) needs closing here.
            if isinstance(self._zip_handle, zipfile.ZipFile):
                self._zip_handle.close()
            self._zip_handle = None
        self._zip_open_future = None
        self._local_extra_delta  = getattr(self.worker, '_local_extra_delta', None)
        # ZipMetadataWorker.run() already ensured the local .zcd cache is
        # valid before metadata parsing even started (see its own "Ensure
        # local .zcd exists" step) -- but building the CachedZipView itself
        # is NOT actually cheap: confirmed via direct profiling that
        # parsing a real 830k-entry central directory through
        # zipfile.ZipFile() costs ~1.6-3.9s of pure CPU time, found while
        # investigating a real user-reported beach ball on case load.
        # This whole slot runs synchronously between two frames -- same
        # "anything slow here is a beach ball" reasoning as
        # _start_case_meta_load a few lines below -- so this is now
        # submitted to the background pool instead of built here directly.
        # zip_cd_cache.load() itself is separately memoized in-memory per
        # .zcd file now too (2026-09-15, found via a direct user question
        # about why the already-cached data wasn't being reused), so this
        # is only ever the real, unavoidable FIRST parse cost for this
        # archive in this process -- every later caller anywhere in the
        # app (keyword search, "Interpret as SQL Record", media
        # thumbnails, nested-archive extraction, ...) gets it for free
        # regardless of whether this background build has finished yet.
        # _get_zip_handle()'s own existing lazy-fallback path already
        # knows how to wait on self._zip_open_future (or build fresh if it
        # somehow fails) -- nothing else needed to wire this up, that
        # mechanism was already there for exactly this shape of future.
        if self._case_dir:
            self._zip_open_future = _CASE_OPEN_POOL.submit(
                _build_cached_zip_view, self.zip_path, self._case_dir)
            self._track_load_job('archive index', self._zip_open_future)
        self._time_cols = self._detect_time_columns(data)
        self._has_link_count_data = any(
            v.get('links') is not None
            for v in islice((v for v in data.values() if v), 500))
        # Not sampled: folders carry no hashes, a sample could be all
        # folders, and a repeated path is rare. any() stops at the first hit.
        if 'meta_col_keys' in extras:
            self._meta_col_keys = extras['meta_col_keys']
        else:
            self._recompute_meta_col_keys(data)
        self.file_headers = (['Name'] + [h for h, _ in self._time_cols]
                             + ['Type', 'Size (Bytes)', 'Files', 'App', 'Path'])
        self._update_filter_columns(self.file_headers)
        # (Progress bar stays indeterminate/animated — hidden later once the
        # tree and worker are both finished, not here.)
        self.save_recent_list(self.zip_path)
        fmt_label = "GrayKey" if ffs_adapter.format == FfsAdapter.FORMAT_GRAYKEY else "Cellebrite"
        self._inject_nested_archives()
        # Re-establish any LevelDB folder decoded in an earlier session of
        # this same case — see leveldb_viewer.py's own docstring for why
        # this needs no separate persisted DB table the way nested
        # archives do (re-decoding from already-extracted files is cheap;
        # re-scanning a huge zip's own central directory is what nested
        # archives are avoiding). Must run AFTER _inject_nested_archives
        # (harmless either order in practice, but this one relies on
        # folder_map already reflecting this case's real archive layout).
        self._rescan_decoded_leveldb_folders()
        # Must run after both of the above — same "folder_map already
        # reflects this case's real layout" reasoning as the LevelDB
        # rescan's own comment just above.
        self._inject_embedded_media()
        # Never left for a later re-inject (after Process Case) to pick up.
        self._prefetched_nested_archives = self._prefetched_embedded_media = None
        self._prefetched_nested_plan = self._prefetched_embedded_plan = None
        # The tree is built once the case-open jobs are done
        # (_build_tree_when_case_ready, after _start_case_meta_load below).
        # Fetch device label and populate device_info after archive is loaded.
        # Always schedule so device_info is repopulated after a schema rebuild
        # even when the label is already cached in ffs_archives.json.
        QTimer.singleShot(0, partial(self._fetch_and_store_label, self.zip_path))
        self._refresh_artifact_tab()
        # No auto-selected report at case load any more (removed
        # 2026-09-15, per direct user request, alongside the former
        # hardcoded "Apps" tree node that used to auto-populate here — the
        # per-app inventory it showed is now a normal parser script,
        # artifacts/ios|android/app_report.py, run manually from the "Run
        # Artifact Parsers" dialog like every other report). A freshly
        # loaded case starts on the blank "Select a Report or Script..."
        # placeholder, same as it always did before any parser had run.
        self._artifact_act.setEnabled(True)
        self._mcp_act.setEnabled(True)
        self._timestamp_display_act.setEnabled(True)
        self._import_bookmarks_act.setEnabled(True)
        # Header-type overrides and the photo index can take seconds of DB
        # reads on a big case; this whole slot runs between two frames, so
        # anything slow here is a beach ball.  Load them on the background
        # pool and repaint when they land.
        self._start_case_meta_load()
        # The case's metadata (830k dicts on IOS17) lives for the whole
        # session; every full garbage-collection pass rescanned all of it.
        # Building the File Browser rows after ticking the root set off
        # passes that froze the window ~0.5 s each in the frozen exe.
        # gc.freeze() moves everything alive now out of those scans;
        # reference counting still frees it, and start_loading unfreezes.
        gc.freeze()
        gc.enable()   # paused while the snapshot loaded (_try_load_from_snapshot)
        # Start background precomputation of folder counts if not already cached.
        if extras.get('file_counts_fresh'):
            # Counted on the worker from the folders as parsed; the archives
            # and media containers added since are folders now, so they and
            # every folder above them are counted again here (the rest is
            # cached, so a few lookups), as a count made after they were
            # added would have them. Then saved, as the precompute did.
            for c in list(getattr(self, '_nested_archive_map', {}) or {}) + \
                    list(getattr(self, '_embedded_media_containers', ()) or ()):
                p = c
                while True:
                    self._file_count_cache.pop(p, None)
                    if not p:
                        break
                    p = p.rsplit('/', 1)[0] if '/' in p else ''
            for c in list(getattr(self, '_nested_archive_map', {}) or {}) + \
                    list(getattr(self, '_embedded_media_containers', ()) or ()):
                p = c
                while True:
                    self._count_files_recursive(p)
                    if not p:
                        break
                    p = p.rsplit('/', 1)[0] if '/' in p else ''
            self._save_folder_counts_to_db()
        elif len(self._file_count_cache) < len(self.folder_map):
            self._start_precompute_folder_counts()
        # LevelDB/IndexedDB indexing for Keyword Search — moved
        # 2026-10-12 from an automatic QTimer.singleShot fired right
        # here into an explicit Process Case stage (see ProcessDialog's
        # own "Index LevelDB..." checkbox) — direct request: it used to
        # run at the exact same moment the Process Case dialog opens for
        # a brand-new case, competing for the same CPU/UI thread as
        # whatever the examiner just asked that dialog to do.
        self._build_tree_when_case_ready(fmt_label, missing_plist_paths)

    # The case-open jobs the folder tree waits for (2026-12-05, owner: "keep
    # the wait only for what the tree needs"): the types and case results
    # (the rows' Type and the File Browser's refresh), the empty folders
    # (hide-empty in the tree), the folder file counts (the Files column,
    # else counted on the window), the archive index (reading a file) and
    # the folder list (else built on the window by the first big tick). The
    # User Media list, saving the counts, the header-scan counts, the device
    # label and the archive checks finish after the tree; Process Case and
    # the iOS System Check notice still wait for all of them
    # (_after_case_ready).
    _TREE_NEEDS = frozenset({'file types and case results', 'empty folders',
                             'folder file counts', 'archive index', 'folder list'})

    def _build_tree_when_case_ready(self, fmt_label, missing_plist_paths):
        """Show the folder tree only once the case-open jobs are done
        (_load_jobs_running), so the case visibly isn't ready until it is;
        the load bar keeps running and the status bar names what's left.
        Before 2026-11-03 the tree came first and those jobs ran beside it
        and beside whatever the examiner started next (Process Case), all
        contending for one Python lock. Dropped if another case is opened
        meanwhile.

        From 2026-11-21 every job was waited for (the examiner's choice);
        since 2026-12-05 (owner) only _TREE_NEEDS: the rest no longer holds
        Python's lock for long (off_window's rule), and the dialogs after
        the tree (_after_case_ready) still wait for all of it, so a new
        case's Process Case dialog never opens beside them (that stuttered
        the window up to 1.9 s on 2.19 million entries)."""
        metadata = self.full_metadata

        def _poll():
            if self.full_metadata is not metadata:
                return
            # only what the tree and the first File Browser view use
            # (_TREE_NEEDS); the rest finishes after, named in the open bar
            busy = [n for n in self._load_jobs_running() if n in self._TREE_NEEDS]
            if getattr(self, '_case_meta_applied', None) is not metadata and self._case_dir:
                busy.append('case results')
            if busy:
                self.status_bar.showMessage(
                    "Preparing case: " + ", ".join(dict.fromkeys(busy)) + "…")
                QTimer.singleShot(50, _poll)
                return
            self.reload_tree_entirely()
            self.tree_model.setHorizontalHeaderLabels([f"Folder Structure — {fmt_label}"])
            self._after_case_ready(metadata)
        _poll()

    def _after_case_ready(self, metadata) -> None:
        """Once the tree is in (and no other dialog is open): on a new case
        Process Case opens (_open_process_dialog_for_new_case), with the
        iOS System Check first if it found signs of jailbreaking; on an
        older case the System Check shows only if it found signs and has
        not been shown. Times show in UTC; Tools ▸ Timestamp Display
        changes that (no first-load prompt since 2026-11-21)."""
        if self.full_metadata is not metadata:
            return
        if not getattr(self, '_tree_done', True) or QApplication.activeModalWidget() is not None:
            QTimer.singleShot(100, lambda: self._after_case_ready(metadata))
            return
        # The dialogs that follow wait for every case-open job and the
        # archive checks (the System Check's result decides the notice):
        # work beside a new case's dialogs stuttered the window (2026-11-21).
        if self._load_jobs_running() or not getattr(self, '_worker_done', True):
            QTimer.singleShot(100, lambda: self._after_case_ready(metadata))
            return
        timing = getattr(self, '_open_timing', None)
        if timing is not None:
            self._open_timing = None
            timing.rename('open_case', 'open_case (new case)'
                          if getattr(self, '_new_case_first_load', False) else 'open_case (reopen)')
            timing.close()
        gen = getattr(self, '_case_open_gen', 0)
        if getattr(self, '_new_case_first_load', False):
            self._new_case_first_load = False
            # still locked while Process Case runs (it is modal) and while
            # the jobs it starts finish
            self._open_process_dialog_for_new_case()
            self._unlock_case_when_idle(gen)
        else:
            self._set_case_lock(False)
            if getattr(self, '_system_notice_pending', False):
                self._show_system_check_dialog()
        # Which parsers this case has, worked out now on a worker thread and
        # saved in casecache.db, so Run Artifact Parsers opens at once (on a
        # reopen the saved list is read, a few ms)
        self._art_find_runner_parsers(show=False)

    def _start_header_tier_count(self, with_tier3: bool | None = None):
        """Count each header-scan tier's files once per case, on the
        background pool (_header_tier_counts), for the Process Case dialog
        and the stale-tier banner. Neither counts on the GUI thread any more:
        the dialog's count at open was the pause before it appeared.

        *with_tier3* None (case load): Tier 3 is counted only if the case
        already completed it (its stale check needs it); True: asked for by
        the dialog (_request_header_tier3_count), keeping the counts it has
        until the new ones land."""
        if with_tier3 is None:
            self._header_tier_counts = None
        self._header_tier_count_seq += 1
        my_seq = self._header_tier_count_seq
        ui_metadata, adapter = self.full_metadata, self._adapter
        zip_path, case_dir = self.zip_path, self._case_dir

        def _count():
            tier3 = with_tier3
            if tier3 is None:
                tier3 = False
                if case_dir:
                    try:
                        with closing(_open_results_db(case_dir)) as db:
                            tier3 = load_case_setting(db, 'header_scan_complete_tier', '0') == '3'
                    except Exception:
                        pass
            # the parse child saves these counts after it reports done
            wait_for_parse_tail(case_dir)
            # Copied here, not on the GUI thread (see _copy_metadata).
            meta = _copy_metadata(ui_metadata)
            infos = _cd_cache_load(zip_path, case_dir) if case_dir else None
            z = CachedZipView(zip_path, infos) if infos is not None else None
            return _header_tier_counts_cached(meta, adapter, z, tier3, case_dir)

        fut = _CASE_OPEN_POOL.submit(_count)
        self._track_load_job('header-scan counts', fut)

        def _poll():
            if my_seq != self._header_tier_count_seq:
                return   # a newer load or Tier 3 request superseded this one
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                counts = fut.result()
            except Exception:
                counts = None
            if counts is None:
                return
            self._header_tier_counts = counts
            _upgrade_header_scan_count(self._case_dir, counts)
            self._refresh_header_scan_indicator()
            self.header_tier_counts_ready.emit(counts)

        QTimer.singleShot(50, _poll)

    def _request_header_tier3_count(self):
        """Process Case asks for the Tier 3 count when Tier 3 is picked
        (not counted at load, see _header_tier_counts). Ignored if it is
        already counted or being counted."""
        counts = self._header_tier_counts
        if counts is not None and 3 in counts['files']:
            return
        if getattr(self, '_tier3_count_seq', None) == self._header_tier_count_seq:
            return   # the running count already includes Tier 3
        self._start_header_tier_count(with_tier3=True)
        self._tier3_count_seq = self._header_tier_count_seq

    def _track_load_job(self, name: str, fut) -> None:
        """Note a case-open background job, so Process Case can wait for
        it (_load_jobs_running). A newer job of the same name replaces it."""
        self.__dict__.setdefault('_load_jobs', {})[name] = fut

    def _load_jobs_running(self) -> list:
        """Names of the case-open background jobs still running."""
        return [n for n, f in self.__dict__.get('_load_jobs', {}).items() if not f.done()]

    def _start_case_meta_load(self):
        """Load the heavy per-case DB extras after metadata_ready — header-
        type overrides and the photo index — on the background pool, apply
        on the main thread, and repaint the current view so the late-
        arriving types/photo columns show up."""
        case_dir = self._case_dir
        if not case_dir:
            return
        self._start_header_tier_count()
        self._start_empty_folder_scan()
        rules    = self._photo_flag_rules
        zip_path = self.zip_path
        adapter  = self._adapter
        listed   = self.full_metadata
        self._case_meta_seq = getattr(self, '_case_meta_seq', 0) + 1
        my_seq = self._case_meta_seq

        def _load():
            overrides = {}
            media_exif = {}
            duplicates = {}
            possible = {}
            links = {}
            try:
                with closing(_open_cache_db(case_dir)) as db:
                    overrides = load_header_types(db)
                    media_exif = load_media_metadata(db)
                    for p_, cell in load_media_metadata_other(db).items():
                        if p_ in media_exif:
                            media_exif[p_]['_other'] = cell
                    duplicates = _without_hidden_captures(load_duplicate_files(db), listed)
                    possible = _without_hidden_captures(load_possible_duplicates(db), listed)
            except Exception:
                pass
            # artifact_attachment_links lives in caseresults.db, not
            # casecache.db (alongside the artifact_<script> report
            # tables it points into — see db_utils.py's own
            # _open_results_db) — a SEPARATE connection, not an oversight.
            try:
                with closing(_open_results_db(case_dir)) as db:
                    links = load_attachment_links(db)
            except Exception:
                pass
            tz = self._load_or_detect_timezone_settings(zip_path, adapter, case_dir)
            return (overrides, _build_photo_index(case_dir, rules), tz, media_exif,
                    (duplicates, _duplicate_groups_for(duplicates), possible), links)

        fut = _CASE_OPEN_POOL.submit(_load)
        self._track_load_job('file types and case results', fut)
        # The folder list a big tick reads (_all_folder_names), built now so
        # ticking a large branch never has to.
        # on the case-open lane, one job at a time: several busy Python
        # threads at once starved the window of Python's lock for up to
        # 8.7 s on a first open of 2.19 million entries (2026-11-21)
        self._track_load_job('folder list', _CASE_OPEN_POOL.submit(self._all_folder_names))

        def _poll():
            if my_seq != self._case_meta_seq:
                return  # a newer archive load superseded this one
            if not fut.done():
                QTimer.singleShot(30, _poll)
                return
            try:
                overrides, photos, tz, media_exif, duplicates, links = fut.result()
            except Exception:
                return
            # A real, higher-impact instance of the SAME gap
            # _on_header_types_cleared's own docstring already documents
            # (found 2026-09-19, direct user report that a decoded
            # LevelDB folder's Type column showed 'Other' for every
            # single row, not just after a manual rescan): this
            # background load reads ONLY the persisted, real-file
            # magic-byte overrides from casecache.db and then REPLACES
            # the whole _header_type_overrides object outright — wiping
            # out any LevelDB-derived per-record override
            # _rescan_decoded_leveldb_folders already populated moments
            # earlier during this same case-load sequence (it runs
            # synchronously, well before this background DB read/poll
            # ever completes). Since LevelDB records are synthetic, not
            # real archive entries, they're never in casecache.db's own
            # header_types table to begin with — so EVERY case load hit
            # this, not just an explicit rescan. Re-populating here the
            # same way the manual-rescan path already does closes it.
            self._header_type_overrides = overrides
            self._reapply_leveldb_type_overrides()
            self._photo_index = photos
            self._media_exif = media_exif
            # Grouped on the background thread (_duplicate_groups_for).
            self._duplicate_files, self._duplicate_groups, self._possible_duplicates = duplicates
            self._attachment_links = links
            self._note_unmatched_photo_links(links)
            gc.freeze()   # these live all session too — see on_metadata_ready
            (self._handset_zone_name, self._acquisition_zone_name,
             self._manual_zone_name,
             self._timestamp_display_mode, is_first_load, archive) = tz
            self._archive_offset_detect = archive.get('detect')
            self._archive_zone_choice = archive.get('choice') or ''
            self._refresh_timestamp_mode_indicator()
            self._refresh_header_scan_indicator()
            self._refresh_embedded_media_button()
            self._refresh_current_file_view(preserve_filter=True)
            # The User Media count (Views dropdown) was first built
            # at tree-done, BEFORE these header-type overrides existed —
            # _is_media_file counts a header-detected picture/video as
            # media, so that early count was short. Real report
            # 2026-10-17: CTF26 showed "User Media (1,294)" but clicking
            # it selected 3,913 files; reproduced exactly (0 overrides →
            # 1,294; 5,049 overrides loaded → 3,913). Recount now.
            self._refresh_view_counts()        # starts the User Media list
            # A new case: Process Case opens once the tree is in
            # (_after_case_ready). Times show in UTC; the Timestamp Display
            # dialog is no longer shown first (owner, 2026-11-21), it stays
            # in the Tools menu.
            self._new_case_first_load = is_first_load
            self._case_meta_applied = self.full_metadata

        QTimer.singleShot(10, _poll)

    def _on_system_check_ready(self, result, is_new: bool, seq: int) -> None:
        """ios_system_check's result arrived (ZipMetadataWorker). Shown at
        case open only when it found signs of jailbreaking or sideloading
        (owner, 2026-11-21), once per case (case_settings NOTICE_SETTING),
        after the tree is in (_after_case_ready; before Process Case on a
        new case). Otherwise only from Tools ▸ iOS System Check."""
        import ios_system_check
        if seq != getattr(self, '_system_check_seq', 0):
            return   # a newer archive load superseded this one
        self._ios_system_check = result
        self._system_check_act.setEnabled(result is not None)
        if result is None or not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                shown = load_case_setting(db, ios_system_check.NOTICE_SETTING, '')
        except Exception:
            shown = ''
        if shown == ios_system_check.LOGIC_VERSION:
            return
        self._system_notice_pending = ios_system_check.has_findings(result)

    def _show_system_check_dialog(self) -> None:
        """What this case does not show, and the jailbreak/sideloading check
        (ios_system_check.notice_html). Records that it was shown."""
        import ios_system_check
        result = getattr(self, '_ios_system_check', None)
        if result is None:
            QMessageBox.information(self, "iOS System Check",
                                    "No result for this case: it is not an iOS case, "
                                    "or the check has not run yet.")
            return
        self._system_notice_pending = False
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    save_case_setting(db, ios_system_check.NOTICE_SETTING,
                                      ios_system_check.LOGIC_VERSION)
            except Exception:
                pass
        dlg = QDialog(self)
        dlg.setWindowTitle("iOS System Check")
        lay = QVBoxLayout(dlg)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setHtml(ios_system_check.notice_html(result))
        lay.addWidget(text)
        ok = QPushButton("OK")
        ok.setDefault(True)
        ok.clicked.connect(dlg.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(ok)
        lay.addLayout(row)
        dlg.resize(640, 520 if ios_system_check.has_findings(result) else 440)
        dlg.exec()

    def _set_case_lock(self, locked: bool) -> None:
        """Everything in the window but the status bar greyed out while a
        case is opened, new or reopened, so nothing is clicked on a case
        that is half there (owner request 2026-12-11). Locked by
        _case_open_begin; unlocked by _after_case_ready (reopen: when every
        case-open job is done; new case: when Process Case has closed and
        its jobs are done) or _case_open_end on a failed open. Dialogs are
        their own windows and still work."""
        self._case_locked = locked
        central = self.centralWidget()
        if central is None:
            return
        overlay = getattr(self, '_case_lock_overlay', None)
        if overlay is None:
            overlay = self._case_lock_overlay = _CaseLockOverlay(central)
        central.setEnabled(not locked)
        self.menuBar().setEnabled(not locked)
        if locked:
            overlay.show_over("Opening case — please wait until it has fully loaded.\n"
                              "Progress is shown in the status bar below.")
        else:
            overlay.hide()

    def _unlock_case_when_idle(self, gen: int) -> None:
        """Unlock once every case-open job and the load worker are done
        (Process Case can start more), for the case-open *gen*."""
        if gen != getattr(self, '_case_open_gen', 0) or not getattr(self, '_case_locked', False):
            return
        if (self._load_jobs_running() or not getattr(self, '_worker_done', True)
                or getattr(self, '_process_dialog_waits', 0)     # Process Case still to open
                or not getattr(self, '_tree_done', True)
                or QApplication.activeModalWidget() is not None):
            QTimer.singleShot(200, lambda: self._unlock_case_when_idle(gen))
            return
        self._set_case_lock(False)

    def _case_open_begin(self) -> None:
        self._set_case_lock(True)
        self._case_open_gen = getattr(self, '_case_open_gen', 0) + 1
        self._case_opening = True
        self._case_open_stage = ""
        self._case_open_tree_s = None
        self._job_result = ""
        self._case_open_tick()
        self._job_clock.start()

    def _case_open_tick(self) -> None:
        if not self._case_opening:
            self._job_clock.stop()
            return
        secs = int(time.monotonic() - getattr(self, '_load_start', time.monotonic()))
        # The count-up only: what the open is doing is the status text on
        # the left (the worker's status_update), which this used to repeat
        # word for word (owner 2026-12-11).
        self._job_slot_show(f"Opening case…  {secs // 60}:{secs % 60:02d}")

    def _case_open_end(self, opened: bool) -> None:
        """The load bar's end (_maybe_hide_load_progress): tree shown and
        the load worker done; then, as Process Case does, the case-open
        background jobs (_load_jobs_running), so the time is to a case
        that is fully ready. It stays in the slot until the next case, and
        goes in the case's activity log."""
        if not self._case_opening:
            return
        running = self._load_jobs_running() if opened else []
        if running:
            gen = self._case_open_gen
            stage = "Finishing: " + ", ".join(running) + "…"
            if stage != self._case_open_stage:       # not every 200 ms
                self._case_open_stage = stage
                self.status_bar.showMessage(stage)

            def again():
                if self._case_open_gen == gen:     # not a newer case's open
                    self._case_open_end(opened)
            QTimer.singleShot(200, again)
            return
        self._case_opening = False
        self._job_clock.stop()
        secs = time.monotonic() - getattr(self, '_load_start', time.monotonic())
        if opened:
            text = f"Case opened in {self._duration_text(secs)}"
            tree = self._case_open_tree_s
            if tree is not None and secs - tree >= 1:
                text += f"  (folder tree at {self._duration_text(tree)})"
        else:
            text = f"Case open stopped after {self._duration_text(secs)}"
            self._set_case_lock(False)      # no _after_case_ready follows
        self._job_result = text
        self._job_slot_idle()
        self._log(text)

    def _on_load_worker_finished(self):
        """The metadata worker thread has fully exited (including any header
        scan that ran after metadata_ready).  Hide the load bar only if the
        tree has also finished — whichever completes last."""
        self._worker_done = True
        gc.enable()   # normally already on again (on_metadata_ready)
        if not getattr(self, '_metadata_ready_fired', False):
            # metadata_ready never fired for this load (the worker hit an
            # exception before emitting it — see ZipMetadataWorker.run's
            # except clause) — there is no tree population to wait for, so
            # don't leave the bar spinning on a load that already failed.
            self._tree_done = True
        self._maybe_hide_load_progress()

    def _maybe_hide_load_progress(self):
        """Hide the indeterminate load bar once both the tree population and the
        worker thread are done, so it keeps animating while either is still
        working."""
        if getattr(self, '_tree_done', False) and getattr(self, '_worker_done', False):
            self._case_open_end(opened=getattr(self, '_metadata_ready_fired', False))

    def _on_tree_loaded(self, root_item):
        self.tree_view.expand(self.tree_model.indexFromItem(root_item))
        self.tree_view.horizontalScrollBar().setValue(0)
        self._tree_populating = False
        if hasattr(self, '_adapter'):
            fmt_label = "GrayKey" if self._adapter.format == FfsAdapter.FORMAT_GRAYKEY else "Cellebrite"
            self.tree_model.setHorizontalHeaderLabels([f"Folder Structure — {fmt_label}"])
        self._tree_done = True
        self._maybe_hide_load_progress()
        elapsed = time.monotonic() - getattr(self, '_load_start', time.monotonic())
        self._case_open_tree_s = elapsed
        self.status_bar.showMessage(
            f"Loaded: {os.path.basename(self.zip_path)}  —  {elapsed:.1f}s")
        if hasattr(self, '_adapter') and self._adapter.format == FfsAdapter.FORMAT_GRAYKEY:
            QTimer.singleShot(0, self._expand_to_private_var)
        QTimer.singleShot(0, self._fit_splitter_to_tree)
        QTimer.singleShot(0, self._refresh_bookmark_panel)
