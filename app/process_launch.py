"""process_launch.py — ProcessLaunchMixin (inherited by FastZipBrowser): what the window works out before Process Case and opening it — unextracted archive count, the LevelDB folders and their search coverage, indexing LevelDB folders in batches, and the Process Case dialog (_open_process_dialog). Moved verbatim from ffs-explorer.py (step 2k)."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox
from contextlib import closing
from db_utils import _open_cache_db
from db_utils import indexed_leveldb_folders
from db_utils import load_nested_archives
from db_utils import save_blob
from lazy_selection_model import FRAME_BUDGET_SECS
from leveldb_viewer import _looks_like_leveldb_dir
from process_dialog import ProcessDialog
from process_stage_workers import LevelDbIndexWorker
from process_stages import _discover_all_archives
from process_stages import _leveldb_index_rows_version
import file_table
import startup_log
import time


class ProcessLaunchMixin:
    def _unextracted_archive_count(self) -> int:
        """Number of discoverable archives not yet successfully extracted.

        Used by keyword search to skip the coverage reminder when there is
        nothing left to extract."""
        overrides = getattr(self, '_header_type_overrides', {}) or {}
        archives = _discover_all_archives(self.full_metadata, self._adapter,
                                          overrides)
        if not archives:
            return 0
        records: dict = {}
        if self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    records = {r['ui_path']: r
                               for r in load_nested_archives(db)}
            except Exception:
                records = {}
        extracted = {p for p, r in records.items() if not r.get('error_msg')}
        return sum(1 for a in archives if a['ui_path'] not in extracted)

    def _leveldb_dirs_now(self) -> list:
        """[p for p in self.folder_map if _looks_like_leveldb_dir(...)], in
        that order, without reading every folder's children: the parsed
        folders come from the snapshot (ffs_metadata._leveldb_dirs) and
        only the folders added or replaced since are checked."""
        import file_table
        fm = self.folder_map
        stored = getattr(self, '_stored_leveldb_dirs', None)
        if stored is None or not isinstance(fm, file_table.FolderMap):
            return [p for p in fm if _looks_like_leveldb_dir(fm, p)]
        top, gone = fm.top, fm.gone
        cands = [p for p in stored if p not in gone
                 and (p not in top or _looks_like_leveldb_dir(fm, p))]
        known = set(stored)
        cands += [p for p in list(top) if p not in known and _looks_like_leveldb_dir(fm, p)]

        def place(p):       # folder_map order: stored folders in place, then added ones
            j = fm._locate(p)
            return (0, j) if j >= 0 else (1, 0)
        return sorted(cands, key=place)

    def _leveldb_search_coverage(self) -> tuple[list, list]:
        """(all_leveldb_paths, unindexed_paths) — one shared predicate so
        the coverage count (below) and the actual indexing action can
        never drift apart, the same "one shared predicate, never two
        copies that could disagree" principle _header_candidate_matches
        already established for the header-scan tiers above. A folder
        counts as unindexed either because it's never been indexed at
        all, or because leveldb_viewer.leveldb_decode_logic_version() no
        longer matches what the cached index was built under — a version
        mismatch invalidates the WHOLE table at once (simpler and safer
        than trying to track which specific folders a given code change
        could have affected), same "app_intelligence_scan_key" pattern
        app_intelligence.py already uses for the identical staleness
        problem elsewhere in this project.

        A REAL bug found and fixed 2026-09-20, by direct user report: a
        folder the examiner had already BROWSED into (double-clicked,
        triggering _decode_leveldb_folder) before ever running Keyword
        Search was PERMANENTLY invisible to this discovery step — once
        decoded, folder_map[ui_path] holds virtual per-record children,
        not the real CURRENT/.ldb files _looks_like_leveldb_dir's own
        structural check looks for, so a folder the examiner had already
        looked at (exactly the ones most likely worth searching) could
        never be indexed at all, no matter how many times indexing ran.
        Reproduced directly against the user's own real case before
        fixing: a genuine Local Storage record
        ('.../Local Storage/leveldb/000041_...', value
        '1720919794105') had zero rows in leveldb_search_index — not a
        stale-version gap, not a missed click, the folder was simply
        never a candidate at all once decoded. Fixed by also including
        every key already in self._leveldb_folder_map — decoded or not,
        a real LevelDB/IndexedDB folder is a real LevelDB/IndexedDB
        folder either way."""
        all_paths = list(dict.fromkeys(
            self._leveldb_dirs_now()
            + list(self._leveldb_folder_map.keys())
        ))
        if not all_paths or not self._case_dir:
            return all_paths, list(all_paths)
        from leveldb_viewer import leveldb_decode_logic_version
        current_version = leveldb_decode_logic_version()
        already_indexed: set = set()
        try:
            with closing(_open_cache_db(self._case_dir)) as db:
                if _leveldb_index_rows_version(db) == current_version:
                    already_indexed = indexed_leveldb_folders(db)
        except Exception:
            already_indexed = set()
        unindexed = [p for p in all_paths if p not in already_indexed]
        return all_paths, unindexed

    def _undecoded_leveldb_folder_count(self) -> int:
        """Number of real LevelDB/IndexedDB folders not yet indexed for
        Keyword Search — used by the Search Coverage reminder exactly the
        way _unextracted_archive_count already is for nested archives."""
        _, unindexed = self._leveldb_search_coverage()
        return len(unindexed)

    def _index_leveldb_folders_batched(self, ui_paths: list, on_progress=None, on_done=None,
                                       cancel_check=None):
        """Index every path in *ui_paths* for Keyword Search coverage —
        writes to casecache.db's leveldb_search_index table, which
        deliberately never touches folder_map/full_metadata (see
        index_leveldb_folder_for_search, app/leveldb_viewer.py, for the
        measured real cost that design choice avoids: a real 234-folder
        archive would otherwise bloat full_metadata by ~17x for a single
        search).

        Two halves since 2026-11-05. Resolving each folder's files to
        archive entries (plan_leveldb_search_index) needs the GUI's zip
        handle, so it runs here on the main thread, frame-budgeted, without
        reading anything. Reading and decoding them runs on
        LevelDbIndexWorker. Until then both ran here between frames, and
        the budget was only checked between folders, so one large folder
        froze the window: measured on the current code, Android 15 CTF25
        (314 folders) froze for up to 3.8 s, Android 14 JoshHickman (234)
        for up to 0.67 s, IOS17 (19) for 0.42 s.

        *on_progress(done, total)* and *on_done(failed)* are optional
        callbacks, called on the main thread; *failed* is
        [(ui_path, reason)] for each folder not indexed. Rows are written
        per folder, so a cancelled run keeps what it finished.

        *cancel_check* — checked once per folder, here and on the worker.
        The 'leveldb_search_index_version' marker ("a full pass is on
        record", _leveldb_index_on_record) is written only when every
        folder was indexed and the run was not cancelled; until 2026-11-05
        it was also written when folders had failed, and those had been
        saved as indexed with no records."""
        from leveldb_viewer import leveldb_decode_logic_version
        version = leveldb_decode_logic_version()
        state = {'idx': 0}
        total = len(ui_paths)
        jobs: list = []
        failed: list = []

        def _plan(deadline):
            while state['idx'] < total:
                if cancel_check and cancel_check():
                    return True
                ui_path = ui_paths[state['idx']]
                state['idx'] += 1
                existing_entry = self._leveldb_folder_map.get(ui_path)
                if existing_entry is not None:
                    real_children = list(existing_entry.get('real_children') or [])
                else:
                    real_children = list(self.folder_map.get(ui_path) or [])
                try:
                    jobs.append(self.plan_leveldb_search_index(ui_path, real_children))
                except Exception as exc:
                    failed.append((ui_path, f"{type(exc).__name__}: {exc}"))
                if time.monotonic() >= deadline:
                    return False
            return True

        def _finished(failed_all, cancelled):
            self._release_worker(self._leveldb_index_worker)
            self._leveldb_index_worker = None
            if (self._case_dir and not cancelled and not failed_all
                    and state['idx'] == total):
                try:
                    with closing(_open_cache_db(self._case_dir)) as db:
                        save_blob(db, 'leveldb_search_index_version', '1', version.encode())
                except Exception as exc:
                    startup_log.message('WARNING', f"LevelDB index: marker not saved ({exc})")
            if on_done:
                on_done(failed_all)

        def _start_worker():
            if not self._case_dir:
                _finished([(p, "no case folder") for p in ui_paths], False)
                return
            worker = LevelDbIndexWorker(self._case_dir, jobs, version,
                                        failed=failed, cancel_check=cancel_check)
            if on_progress:
                worker.progress.connect(on_progress)
            worker.finished_index.connect(_finished)
            self._leveldb_index_worker = worker
            worker.start()

        def _batch():
            if _plan(time.monotonic() + FRAME_BUDGET_SECS):
                _start_worker()
            else:
                QTimer.singleShot(0, _batch)

        QTimer.singleShot(0, _batch)

    _SEARCH_TAB_INDEX = 2   # matches center_tabs.addTab(search_tab, "Keyword Search")

    def _open_process_dialog(self, preselect_nested=False, resume_search=False,
                             auto_archive_selection=False,
                             preselect_header_scan=False, preselect_embedded_media=False):
        if not self.zip_path:
            QMessageBox.information(self, "No Archive", "Open an FFS archive first.")
            return
        dlg = ProcessDialog(
            zip_path=self.zip_path,
            case_dir=self._case_dir,
            ffs_adapter=self._adapter,
            ui_metadata=self.full_metadata,
            delta=self._local_extra_delta,
            preselect_nested=preselect_nested,
            auto_archive_selection=auto_archive_selection,
            preselect_header_scan=preselect_header_scan,
            preselect_embedded_media=preselect_embedded_media,
            is_android=self._is_android_archive(),
            guid_to_bundle=self.guid_to_bundle,
            folder_map=self.folder_map,
            leveldb_coverage_fn=self._leveldb_search_coverage,
            leveldb_index_fn=self._index_leveldb_folders_batched,
            tier_counts=self._header_tier_counts,
            request_tier3_count_fn=self._request_header_tier3_count,
            load_jobs_running_fn=self._load_jobs_running,
            parent=self,
        )
        self.header_tier_counts_ready.connect(dlg.set_tier_counts)
        dlg.header_types_cleared.connect(self._on_header_types_cleared)
        dlg.header_scan_done.connect(self._on_header_scan_done)
        # ProcessDialog persists the new tier itself (it already owns the
        # case_dir/case_settings write at the moment the scan completes) —
        # this connection only refreshes the blue banner to match, no
        # second persist. See ProcessDialog._on_header_done.
        dlg.header_scan_tier_done.connect(lambda _t: self._refresh_header_scan_indicator())
        dlg.nested_extraction_done.connect(self._on_nested_extraction_done)
        dlg.embedded_media_scan_done.connect(self._on_embedded_media_scan_injected)
        dlg.media_metadata_scan_done.connect(self._on_media_metadata_scan_done)
        dlg.duplicate_detection_done.connect(self._on_duplicate_detection_done)
        # Keyword Search tab is greyed out only for the real duration of
        # this stage (moved 2026-10-12 from an automatic, always-on grey-
        # out — see ProcessDialog's own "Index LevelDB..." checkbox) —
        # searching mid-index would just silently miss whatever hasn't
        # been indexed yet.
        dlg.leveldb_indexing_started.connect(
            lambda: self.center_tabs.setTabEnabled(self._SEARCH_TAB_INDEX, False))
        dlg.leveldb_indexing_done.connect(
            lambda: self.center_tabs.setTabEnabled(self._SEARCH_TAB_INDEX, True))
        dlg.exec()
        try:
            self.header_tier_counts_ready.disconnect(dlg.set_tier_counts)
        except (RuntimeError, TypeError):
            pass
        # A cancelled/never-run indexing stage must not leave the tab
        # permanently stuck disabled if the dialog closes any other way
        # (e.g. the window's own close button rather than the Cancel
        # button reaching leveldb_indexing_done).
        self.center_tabs.setTabEnabled(self._SEARCH_TAB_INDEX, True)
        # Came here from a keyword search — run that search automatically
        # once the dialog closes, whether or not anything was extracted.
        if resume_search and self.search_field.text().strip():
            self._skip_search_reminder_once = True
            self._start_keyword_search()
