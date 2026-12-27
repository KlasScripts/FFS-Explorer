"""Process Case window (ProcessDialog): picks and runs the case stages. Moved from ffs-explorer.py."""
import embedded_media_skip_list
import nested_archive
import os
import process_stages
import re
import stage_host
import stage_timing
import startup_log
from app_prefs import _apply_worker_processes, _format_tool_ts_local, _worker_setting_text
from bg_pools import _BG_POOL
from contextlib import closing
from db_utils import ResultsNotSaved, _open_cache_db, _open_results_db, clear_header_types, complete_run_log, count_duplicate_groups, load_case_setting, load_header_types, load_last_run, load_nested_archives, load_run_history, must_save, save_case_setting, start_run_log
from dialog_helpers import ERROR_COLOR
from file_types import _get_file_type
from header_scan_helpers import HEADER_SCAN_STOPPED_KEY, _HEADER_SCAN_TIER_LABELS, _classify_header_scan_results, _confirm_tier3, _header_scan_staleness, _save_header_scan_count, _save_ignore_list_used, _show_scan_folders_dialog
from keyword_search import format_byte_size
from media_list_dialogs import EmbeddedMediaSkipListDialog, NotFullyScannedDialog
from path_change_check import _do_path_change_check
from process_stage_workers import DuplicateDetectionWorker, EmbeddedMediaScanWorker, HeaderScanWorker, IntegrityCheckWorker, MediaMetadataScanWorker, NestedArchiveWorker, _extract_sidecar_hashes, _integrity_sidecar_path, _run_stage
from process_stages import _collect_nested_archive_candidates, _copy_metadata
from zip_cd_cache import cache_path as _cd_cache_path
from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QButtonGroup, QCheckBox, QDialog, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout


class ProcessDialog(QDialog):
    """Lets the user view header-scan history and re-run the file header scan."""
    header_scan_done       = Signal(object)
    header_scan_tier_done  = Signal(int)   # a tier upgrade run finished (its tier), or stopped partway (0) — see _on_header_done
    header_types_cleared   = Signal()   # emitted before a rescan so the main window can reset
    nested_extraction_done = Signal()   # emitted after NestedArchiveWorker finishes
    embedded_media_scan_done = Signal()   # emitted after EmbeddedMediaScanWorker finishes
    media_metadata_scan_done = Signal(object)   # MediaMetadataScanWorker's saved results
    leveldb_indexing_started = Signal()   # emitted right before the LevelDB indexing stage starts
    leveldb_indexing_done    = Signal()   # emitted once it finishes (or is skipped as "nothing to do")
    duplicate_detection_done = Signal(object)   # DuplicateDetectionWorker's saved results

    _RUN_TYPE           = 'header_scan'
    _RUN_TYPE_INTEGRITY = 'integrity_check'
    _RUN_TYPE_DEDUP      = 'duplicate_detection'
    _RUN_TYPE_MEDIA_METADATA = 'media_metadata'

    def __init__(self, zip_path, case_dir, ffs_adapter, ui_metadata,
                 delta=None, preselect_nested=False,
                 auto_archive_selection=False,
                 preselect_header_scan=False, preselect_embedded_media=False,
                 is_android=False, guid_to_bundle=None, folder_map=None,
                 leveldb_coverage_fn=None, leveldb_index_fn=None,
                 tier_counts=None, request_tier3_count_fn=None,
                 load_jobs_running_fn=None, parent=None):
        super().__init__(parent)
        # () -> names of the main window's case-open jobs still running
        # (FastZipBrowser._load_jobs_running). Run waits for them first.
        self._load_jobs_running_fn = load_jobs_running_fn
        # _header_tier_counts' result, built once per case in the background
        # by the main window; None until it arrives (set_tier_counts). Never
        # counted here: counting at open was the pause before this dialog
        # appeared. Tier 3 is counted only on request (picking it).
        self._tier_counts = tier_counts
        self._request_tier3_count_fn = request_tier3_count_fn
        # Both callables only — FastZipBrowser owns the real engine
        # (_leveldb_search_coverage/_index_leveldb_folders_batched)
        # since resolving each folder's files uses the GUI's own zip
        # handle (see _index_leveldb_folders_batched's own docstring; the
        # reading and decoding run on LevelDbIndexWorker since 2026-11-05).
        # Moved into an explicit, checked-by-default stage 2026-10-12,
        # direct request: "the leveldb processing that is do[ne] is
        # started after the data is loaded into the gui and at the same
        # time that the process dialog opens[;] can we instead have it
        # as an option in the process case and have [it] ticked on...
        # like media data processing."
        self._leveldb_coverage_fn = leveldb_coverage_fn
        self._leveldb_index_fn = leveldb_index_fn
        self._leveldb_indexing_active = False
        self._media_metadata_worker: MediaMetadataScanWorker | None = None
        # Needed to canonicalize a candidate's GUID → bundle id before
        # checking it against embedded_media_skip_list.py's own entries
        # — see FfsAdapter.canonical_app_path()'s docstring, added
        # 2026-10-10 as a real fix for bundle-id-scoped entries that
        # never matched anything before this.
        self._guid_to_bundle = guid_to_bundle or {}
        self._folder_map     = folder_map
        # preselect_header_scan/preselect_embedded_media (added 2026-09-26) are
        # for FastZipBrowser._open_process_dialog_for_new_case — the
        # first-load flow that hands off from the Timestamp Display
        # dialog straight to here with sensible defaults pre-ticked
        # (never auto-run — see that method's own docstring for why).
        # Which platform's own embedded-media skip list applies to this
        # case — see embedded_media_skip_list.py's own "one list per
        # platform" entry, 2026-09-24.
        self._skip_list_platform = 'android' if is_android else 'ios'
        self.setWindowTitle("Process Case")
        self.setModal(True)
        # Widened/heightened 2026-09-22 to accommodate the embedded-media
        # controls (checkbox + scope radios + coverage label) added the
        # same day, and the longer per-file progress line that scan emits
        # (e.g. "Embedded-media sweep: 1,487 / 1,490 — map_cache.db —
        # found so far: 1,552 picture(s), 0 video(s)") — the previous
        # 620px width wrapped that onto multiple lines, and the dialog
        # had no reserved height for the new controls beyond auto-sizing.
        self.setMinimumSize(820, 640)
        self._zip_path        = zip_path
        self._case_dir        = case_dir
        self._adapter         = ffs_adapter
        self._ui_metadata     = ui_metadata
        self._delta           = delta
        self._candidate_count      = 0   # recomputed once an upgrade tier is actually picked
        self._pending_upgrade_tier = 0   # set by _run_operations right before a scan actually starts
        self._scan_worker:      HeaderScanWorker     | None = None
        self._nested_worker:    NestedArchiveWorker  | None = None
        self._integrity_worker: IntegrityCheckWorker | None = None
        self._embedded_media_worker: EmbeddedMediaScanWorker | None = None
        self._dedup_worker: DuplicateDetectionWorker | None = None
        self._host = None             # the run's stage process (stage_host), while it runs
        self._stage_failures: list[str] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        layout.addWidget(QLabel(f"<b>Archive:</b> {os.path.basename(zip_path)}"))

        # Case folder row
        case_row = QHBoxLayout()
        case_row.addWidget(QLabel("Case folder:"))
        self._case_edit = QLineEdit(case_dir or "")
        self._case_edit.setReadOnly(True)
        case_row.addWidget(self._case_edit, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.setFixedWidth(80)
        browse_btn.clicked.connect(self._browse_case)
        case_row.addWidget(browse_btn)
        layout.addLayout(case_row)

        self._chk_integrity = QCheckBox("Check data integrity")
        self._chk_integrity.setToolTip(
            "Computes the SHA256 of the FFS zip and compares it against the "
            "value recorded at capture\n(the .ufd file for Cellebrite, the "
            ".pdf report for GrayKey, next to the zip).\n"
            "A mismatch means the data has changed since acquisition.")
        # Ticked by default for a fresh case; once a check is on record it
        # starts unticked so a huge zip isn't re-hashed on every Run.
        self._chk_integrity.setChecked(
            self._load_last_integrity_run() is None)
        layout.addWidget(self._chk_integrity)

        integrity_row = QHBoxLayout()
        integrity_row.setContentsMargins(22, 0, 0, 0)   # align under checkbox text
        self._integrity_label = QLabel()
        self._integrity_label.setWordWrap(True)
        integrity_row.addWidget(self._integrity_label, 1)
        self._integrity_hist_btn = QPushButton("Full History…")
        self._integrity_hist_btn.clicked.connect(self._show_integrity_history)
        integrity_row.addWidget(self._integrity_hist_btn)
        layout.addLayout(integrity_row)

        layout.addWidget(QLabel("<hr><b>Operations</b>"))

        # Header scan: UPGRADE-ONLY — no downgrade and no re-running an
        # already-done tier (a fresh case may genuinely sit at Tier 0,
        # never scanned at all — case creation no longer auto-runs a scan
        # of its own; this dialog is opened pre-ticked to Tier 1 instead,
        # see FastZipBrowser._open_process_dialog_for_new_case — so Tier 0
        # is an ordinary starting state here, not just a legacy-case
        # edge case). See TODO.md item 20.
        layout.addWidget(QLabel("<b>Header scan</b>"))
        header_status_row = QHBoxLayout()
        self._header_status_label = QLabel()
        self._header_status_label.setWordWrap(True)
        header_status_row.addWidget(self._header_status_label, 1)
        scan_folders_btn = QPushButton("Folders Left Out…")
        scan_folders_btn.setToolTip(
            "Standard reads every file except those in folders that hold no user "
            "data (app installs, the phone's system files): this shows each one "
            "with the reason. Files there keep their extension-based type unless "
            "Everything is used. User Media and Search use the same list.")
        scan_folders_btn.clicked.connect(self._show_scan_folders)
        header_status_row.addWidget(scan_folders_btn)
        layout.addLayout(header_status_row)

        # A real QButtonGroup/QRadioButton set — added 2026-09-26, direct
        # request: "the process case dialog should have a radiobutton
        # group for the 3 tiers and default to tier 1 if not already
        # run[;] a user can then decide to upgrade." Previously this was
        # a set of manually-exclusive QCheckBoxes with NO default
        # selection, per a real Qt quirk found and worked around at the
        # time: an exclusive-group radio button couldn't be reliably
        # programmatically unchecked back to "nothing selected" from
        # within its own click handler (confirmed by direct testing —
        # QButtonGroup.checkedId() kept reporting the just-clicked id
        # regardless, even deferred via QTimer.singleShot). That quirk
        # only mattered because the old design needed a genuine "nothing
        # chosen yet" state; this new design never does — there is
        # ALWAYS a default selection (the lowest tier not yet run, Tier 1
        # for a fresh case), so a real radio group works cleanly:
        # switching the checked button to a DIFFERENT valid tier (as
        # opposed to unchecking to nothing) is a normal, reliable
        # QButtonGroup operation. All three tiers are always shown, not
        # just the remaining upgrades — one already run is disabled and
        # labeled "(already run)" for context, rather than disappearing,
        # so the group reads as the case's whole progression at a glance.
        self._tier_radios_container = QVBoxLayout()
        layout.addLayout(self._tier_radios_container)
        self._tier_button_group = QButtonGroup(self)
        self._tier_button_group.setExclusive(True)
        self._tier_radios: dict[int, QRadioButton] = {}
        self._selected_upgrade_tier = 0
        self._current_tier = 0
        self._rebuild_tier_upgrade_ui()

        self._chk_nested = QCheckBox("Unpack archives (zip, gzip) in the review locations")
        self._chk_nested.setChecked(False)
        self._chk_nested.setToolTip(
            "Finds archive files in app containers, iCloud/Files, Mail and SMS "
            "locations\nand unpacks every one, so search, parsers and the media "
            "stages see their files.\nLeft packed: app developer content (Lottie "
            "animations, Android libraries), listed in the log.\n"
            "An archive that would unpack to over 20 GB, or over 1000 times its size, "
            "or fill the case drive, is not unpacked and is listed as failed.\n"
            "Archives with a wrong or missing extension are found by the "
            "header scan, which runs first. Folders on the ignore list are "
            "not unpacked.")
        layout.addWidget(self._chk_nested)

        # Embedded-media sweep (added 2026-09-22, see app/embedded_media_scan.py
        # and CLAUDE.md's own "Embedded-media sweep" Conventions entry).
        # Placed here, right after archive extraction, and run LAST in the
        # operation chain (_continue_after_nested) per direct instruction —
        # so a database or plist that only existed inside a nested archive
        # just extracted above is already visible to this scan by the time
        # it runs, never missed because it ran first.
        self._chk_embedded_media = QCheckBox(
            "Scan databases, property lists and web cache records for embedded media")
        self._chk_embedded_media.setChecked(False)
        self._chk_embedded_media.setToolTip(
            "Finds image/video content embedded inside SQLite BLOB cells and "
            "plist NSData values, across every SQLite database and plist file "
            "in the archive (or just app/user-accessible areas, per the scope "
            "below) — including content recovered from freed pages, in-page "
            "freeblocks, and WAL history, not just what's currently live.\n"
            "Also opens browser web cache records (Chrome and other Chromium "
            "apps: <hash>_0 and <hash>_s files) and shows the cached picture "
            "or video as a child of the record, with its Source URL.\n"
            "Runs AFTER archive extraction above, so a database or plist that "
            "only existed inside a nested archive is included too.")
        layout.addWidget(self._chk_embedded_media)

        embedded_scope_row = QHBoxLayout()
        embedded_scope_row.setContentsMargins(22, 0, 0, 0)
        self._embedded_scope_group = QButtonGroup(self)
        self._rb_embedded_scope_app = QRadioButton("App/user-accessible areas only")
        self._rb_embedded_scope_all = QRadioButton("Whole user partition (exhaustive)")
        self._rb_embedded_scope_app.setChecked(True)
        self._embedded_scope_group.addButton(self._rb_embedded_scope_app, 0)
        self._embedded_scope_group.addButton(self._rb_embedded_scope_all, 1)
        embedded_scope_row.addWidget(self._rb_embedded_scope_app)
        embedded_scope_row.addWidget(self._rb_embedded_scope_all)
        embedded_scope_row.addStretch()
        layout.addLayout(embedded_scope_row)

        self._embedded_scope_label = QLabel()
        self._embedded_scope_label.setWordWrap(True)
        self._embedded_scope_label.setStyleSheet("color: grey; padding-left: 22px;")
        layout.addWidget(self._embedded_scope_label)

        # Known-noise skip list — added 2026-09-24, direct request: "we
        # are reviewing some big db and it can take a while to check
        # them but there are some db that either have no media file and
        # are unlikely to ever have any... [or] will never be of use...
        # i would like a list of sqlite db that are not worth looking
        # at." See app/embedded_media_skip_list.py for the store itself
        # (a global, hand-editable list — an examiner builds it up over
        # time from real casework, it's never auto-populated). Checked
        # by default since the whole point is to save time on a database
        # already confirmed not worth scanning.
        embedded_skip_row = QHBoxLayout()
        embedded_skip_row.setContentsMargins(22, 0, 0, 0)
        self._chk_embedded_media_skip_list = QCheckBox(
            "Skip databases/property lists on the known-noise list")
        self._chk_embedded_media_skip_list.setChecked(True)
        self._chk_embedded_media_skip_list.setToolTip(
            "Excludes any file matching an entry you've added to the "
            "known-noise list — a database confirmed to either hold no "
            "embedded media at all, or only ever app/UI graphics (icons, "
            "launcher art) with no evidentiary value. Uncheck to scan "
            "everything regardless of this list.")
        embedded_skip_row.addWidget(self._chk_embedded_media_skip_list)
        self._embedded_skip_list_btn = QPushButton("View/Edit List…")
        self._embedded_skip_list_btn.clicked.connect(self._show_embedded_media_skip_list_dialog)
        embedded_skip_row.addWidget(self._embedded_skip_list_btn)
        self._not_scanned_btn = QPushButton("Not Fully Scanned…")
        self._not_scanned_btn.setToolTip(
            "The files the embedded-media sweep could not read, or read only in part, "
            "and why. Media in them may have been missed.")
        self._not_scanned_btn.clicked.connect(
            lambda: NotFullyScannedDialog(self._case_dir, self).exec())
        embedded_skip_row.addWidget(self._not_scanned_btn)
        embedded_skip_row.addStretch()
        layout.addLayout(embedded_skip_row)

        for rb in (self._rb_embedded_scope_app, self._rb_embedded_scope_all):
            rb.toggled.connect(self._update_embedded_scope_label)
        self._chk_embedded_media.toggled.connect(self._on_embedded_media_toggled)
        self._on_embedded_media_toggled(False)   # scope controls start hidden

        # LevelDB/IndexedDB indexing for Keyword Search — moved
        # 2026-10-12 from an automatic QTimer.singleShot fired right
        # after case load into this explicit, checked-by-default stage
        # — direct request: "the leveldb processing that is do[ne] is
        # started after the data is loaded into the gui and at the same
        # time that the process dialog opens[;] can we instead have it
        # as an option in the process case and have [it] ticked on...
        # like media [meta]data processing." It used to race the
        # Process Case dialog opening for a brand-new case, competing
        # for the same CPU/UI thread as whatever the examiner just
        # asked that dialog to do. Runs FIRST among the new/moved
        # stages (before the header scan) — unlike media metadata,
        # nothing else in this chain needs it to have run first, and it
        # doesn't need anything else to have run first either.
        self._chk_leveldb = QCheckBox(
            "Index LevelDB/IndexedDB folders for Keyword Search")
        # Ticked only until a complete indexing pass is on record (owner
        # request, 2026-11-01: a stage done once starts unticked; tick it to
        # redo). Re-ticked by a run that unpacks new archives.
        self._chk_leveldb.setChecked(not self._leveldb_index_on_record())
        self._chk_leveldb.setToolTip(
            "Indexes every LevelDB/IndexedDB folder (Chrome/WebKit local "
            "storage, app caches, etc.) not already covered so Keyword "
            "Search can find records inside them. Unticking this just "
            "means Keyword Search runs with whatever coverage this case "
            "already has — run it again later from here at any time.")
        layout.addWidget(self._chk_leveldb)

        # Media metadata (EXIF / video info) — added 2026-10-11, direct
        # request: "i kind of think i should just do a media pass after
        # the header check via type i.e. pic[t]ure, png and video[,] get
        # all the exif and add it as ad[d]itional columns in the
        # browser." Runs LAST (after header scan, nested-archive
        # extraction, and the embedded-media sweep above — "for the zips
        # and embe[d]ded it should be done as part of the process like
        # the header review"), scoped the SAME in-scope-for-processing
        # way the header scan already is (see
        # _collect_media_metadata_candidates — direct correction: "we
        # are only doing this in the [folders] that are marked as place
        # to include"). Checked by default — direct instruction ("lets
        # make it that it is a[u]tomat[ic]ly tick[ed] but the user can
        # untick it if they want") — real cost confirmed low (benchmarked
        # against real archive data before shipping this: ~0.6ms/image,
        # ~12ms/video, and a lazy zip-slice reader so a large video's
        # metadata read touches only the bytes it actually needs, not
        # the whole file).
        self._chk_media_metadata = QCheckBox(
            "Extract media metadata (EXIF / video info) into new File Browser columns")
        # Same rule as LevelDB above: ticked until a complete run is on record.
        self._chk_media_metadata.setChecked(not self._media_metadata_on_record())
        self._chk_media_metadata.setToolTip(
            "Reads EXIF (photos) and container metadata (videos) — taken "
            "date, camera, GPS, duration, dimensions, software — for "
            "every Picture/Graphic/Video file in the folders marked for "
            "processing (same scope as the header scan), plus any "
            "already-extracted nested-archive and embedded-media files. "
            "Shown as new \"(EXIF)\" columns in the File Browser.")
        layout.addWidget(self._chk_media_metadata)

        # Duplicate detection (app/duplicate_scan.py) — added 2026-10-16,
        # direct request, runs as the new LAST stage (after media
        # metadata — see DuplicateDetectionWorker's own docstring for
        # why appending was simplest). Checked by default, same
        # "automatically ticked but the user can untick it" convention
        # as media metadata above — real cost is low because size+CRC32
        # (both free, already parsed from the central directory) filter
        # the archive down to real candidates BEFORE any file is
        # actually read; MD5 only ever runs on that much smaller set.
        self._chk_dedup = QCheckBox(
            "Detect duplicate files (size + CRC32, MD5-confirmed) into new File Browser columns")
        # Ticked for a fresh case; starts unticked once a COMPLETE run's
        # results are on record — same convention as "Check data
        # integrity" above. Direct request, 2026-10-20: the archive never
        # changes, so a later Process Case run (e.g. a header-scan tier
        # upgrade) shouldn't silently redo it. See
        # _dedup_results_on_record for why the run log alone isn't enough.
        self._chk_dedup.setChecked(not self._dedup_results_on_record())
        # Only groups holding a picture or video are read to confirm (what
        # Hide Duplicates, the User Media count, bookmarks and the Timeline
        # use); the others are listed as possible duplicates. 2026-11-22:
        # IOS17 16,678 files to read instead of 161,934.
        self._chk_dedup_media_only = QCheckBox(
            "    Confirm only groups with a picture or video (faster; the rest are shown as possible duplicates)")
        self._chk_dedup_media_only.setChecked(True)
        self._chk_dedup_media_only.setToolTip(
            "Files with the same size and CRC32 are possible duplicates. Reading them to confirm\n"
            "takes time; the duplicate features (Hide Duplicates, User Media count, bookmarks,\n"
            "Timeline) only use pictures and videos. Untick to confirm every group.")
        self._chk_dedup.toggled.connect(self._chk_dedup_media_only.setEnabled)
        self._chk_dedup_media_only.setEnabled(self._chk_dedup.isChecked())
        self._chk_dedup.setToolTip(
            "Groups files by size and CRC32 (free — already read from the "
            "zip's own central directory) across the WHOLE archive, then "
            "MD5-hashes only the files inside a multi-member group to "
            "confirm they are genuinely byte-identical (CRC32 alone can "
            "coincidentally collide between unrelated files). On GrayKey "
            "archives (and new-layout Cellebrite iOS), files already "
            "proven identical by a shared inode skip the MD5 read "
            "entirely — a real hardlink IS the same file, no hash needed. "
            "On GrayKey archives, files whose SHA-256 GrayKey recorded at "
            "acquisition are grouped on that hash with no reads at all. "
            "Shown as new \"Duplicate Count\" and \"MD5\" columns in the "
            "File Browser, present only for files confirmed to have a "
            "real duplicate elsewhere in the archive.")
        layout.addWidget(self._chk_dedup)
        layout.addWidget(self._chk_dedup_media_only)

        # Stats block
        self._stats_label = QLabel()
        self._stats_label.setWordWrap(True)
        layout.addWidget(self._stats_label)

        # Progress / status. Word-wrap added 2026-09-22 alongside the
        # wider/taller dialog above — the embedded-media scan's own
        # per-file progress line (file name + running picture/video
        # tally) routinely runs longer than a single line comfortably
        # fits, and this label previously had no wrap at all.
        # The integrity check runs beside the other stages
        # (_start_integrity_check), so it has its own line.
        self._integrity_label = QLabel()
        self._integrity_label.setWordWrap(True)
        self._integrity_label.setVisible(False)
        layout.addWidget(self._integrity_label)
        # Duplicate detection runs beside the stages after unpacking
        # (_start_dedup_beside), so it has its own line too.
        self._dedup_label = QLabel()
        self._dedup_label.setWordWrap(True)
        self._dedup_label.setVisible(False)
        layout.addWidget(self._dedup_label)
        self._dedup_pending = False
        self._dedup_beside = False
        self._finish_after_dedup = False
        self._status_label = QLabel()
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)
        self._finish_after_integrity = False
        self._integrity_pending = False    # started, its done() not handled yet

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._run_btn = QPushButton("Run")
        self._run_btn.clicked.connect(self._run_operations)
        btn_row.addWidget(self._run_btn)
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._cancel_btn)
        self._close_btn = QPushButton("Close")
        self._close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._refresh_stats()
        if preselect_nested:
            self._chk_nested.setChecked(True)
        if auto_archive_selection and self._scan_complete():
            # Came from keyword search with the scan already done — jump
            # straight to the archive-selection step.
            self._chk_integrity.setChecked(False)
            self._chk_nested.setChecked(True)
            QTimer.singleShot(0, self._run_operations)
        # preselect_header_scan/preselect_embedded_media — the new-case flow's
        # own defaults (see FastZipBrowser._open_process_dialog_for_new_case)
        # — tick the boxes but deliberately never auto-run; the examiner
        # reviews and clicks Run themselves.
        if preselect_header_scan and 2 in self._tier_radios and self._tier_radios[2].isEnabled():
            self._tier_radios[2].setChecked(True)
        if preselect_embedded_media:
            self._chk_embedded_media.setChecked(True)

    # ── Stats display ─────────────────────────────────────────────────────────

    def _load_last_run(self) -> dict | None:
        if not self._case_dir:
            return None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return load_last_run(db, self._RUN_TYPE)
        except Exception:
            return None

    def _load_last_integrity_run(self) -> dict | None:
        if not self._case_dir:
            return None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return load_last_run(db, self._RUN_TYPE_INTEGRITY)
        except Exception:
            return None

    def _load_integrity_history(self) -> list[dict]:
        if not self._case_dir:
            return []
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return load_run_history(db, self._RUN_TYPE_INTEGRITY)
        except Exception:
            return []

    def _refresh_integrity_status(self):
        last = self._load_last_integrity_run()
        if last is None:
            self._integrity_label.setText(
                "<i>No data integrity check recorded.</i>")
            self._integrity_hist_btn.setVisible(False)
            return
        run_at  = _format_tool_ts_local(last['run_at'])
        passed  = (last['output_rows'] or 0) > 0
        verdict = ("<span style='color:#2e7d32'>Passed</span>" if passed else
                   "<span style='color:#c62828'>⚠ FAILED — data may be "
                   "compromised</span>")
        self._integrity_label.setText(
            f"<b>Last check:</b> {run_at} — {verdict}")
        self._integrity_hist_btn.setVisible(True)

    def _show_scan_folders(self):
        try:
            android = self._adapter.is_android(self._folder_map)
        except Exception:
            android = None
        _show_scan_folders_dialog(self, self._adapter, android)

    def _show_integrity_history(self):
        history = self._load_integrity_history()
        dlg = QDialog(self)
        dlg.setWindowTitle("Data Integrity Check History")
        dlg.setMinimumSize(620, 280)
        lay = QVBoxLayout(dlg)
        tree = QTreeWidget()
        tree.setHeaderLabels(["Checked At", "Result", "Computed SHA256"])
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        for run in history:
            passed = (run['output_rows'] or 0) > 0
            notes  = run['notes'] or ''
            sha    = ''
            m = re.search(r'sha256=([0-9a-f]{64})', notes)
            if m:
                sha = m.group(1)
            item = QTreeWidgetItem([
                _format_tool_ts_local(run['run_at']),
                "Passed" if passed else "FAILED",
                sha,
            ])
            if not passed:
                item.setForeground(1, QColor('#c62828'))
            tree.addTopLevelItem(item)
        for col in range(3):
            tree.resizeColumnToContents(col)
        lay.addWidget(tree)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)
        dlg.exec()

    def _load_nested_archives_summary(self) -> list[dict]:
        if not self._case_dir:
            return []
        try:
            with closing(_open_cache_db(self._case_dir)) as db:
                return load_nested_archives(db)
        except Exception:
            return []

    def _refresh_stats(self):
        if not hasattr(self, '_stats_label'):
            # _rebuild_tier_upgrade_ui's own initial call (from __init__)
            # now programmatically selects a default tier radio — added
            # 2026-09-26 — which fires _on_process_tier_toggled ->
            # _refresh_stats before _stats_label exists yet (it's built
            # later in __init__). Harmless no-op here: __init__'s own
            # final _refresh_stats() call, after every widget exists,
            # renders the correct state either way.
            return
        last = self._load_last_run()

        lines = []
        if self._selected_upgrade_tier > 0:
            if self._candidate_count is None:
                lines.append("<b>Files this upgrade will scan:</b> counting…")
            else:
                lines.append(f"<b>Files this upgrade will scan:</b> {self._candidate_count:,}")

        if last is None:
            lines.append("No previous header scan recorded.")
        else:
            run_at   = _format_tool_ts_local(last['run_at'])
            scanned  = last['processed'] or 0
            changed  = last['output_rows'] or 0
            lines.append(
                f"<b>Header scan:</b> {run_at} — "
                f"{scanned:,} scanned, {changed:,} types identified"
            )
            if not last['complete']:
                lines.append(
                    "<i>⚠ Previous scan was incomplete. "
                    "Re-running will clear previous results and start fresh.</i>"
                )

        self._refresh_integrity_status()

        nested = self._load_nested_archives_summary()
        if nested:
            last_at = max(r['processed_at'] for r in nested).replace('T', ' ')
            lines.append(
                f"<b>Nested archives extracted:</b> {len(nested):,} — "
                f"last run {last_at}"
            )
            # Set by a run that unpacked new archives (_on_nested_done); the
            # progress line it was first shown on is overwritten by later stages.
            if getattr(self, '_unpacked_check_line', ''):
                lines.append(self._unpacked_check_line)
        else:
            lines.append("No nested archives extracted yet.")

        # Duplicate detection status — added 2026-10-16, direct request:
        # "again at the bottom of this dialog i want a bit of text to
        # indicate that it is done or not." Same shape as the header-scan
        # block above (last['complete'] drives the same "re-running will
        # start fresh" warning).
        dedup_last = self._load_last_dedup_run()
        if dedup_last is None:
            lines.append("No duplicate detection recorded yet.")
        else:
            run_at = _format_tool_ts_local(dedup_last['run_at'])
            n_files = dedup_last['output_rows'] or 0
            n_groups = re.search(r'(\d+) group', dedup_last['notes'] or '')
            n_groups = n_groups.group(1) if n_groups else '0'
            lines.append(
                f"<b>Duplicate detection:</b> {run_at} — "
                f"{n_files:,} file(s) in {n_groups} group(s) confirmed"
            )
            if not dedup_last['complete']:
                lines.append(
                    "<i>⚠ Previous duplicate detection was cancelled before "
                    "finishing. Re-running will clear previous results and "
                    "start fresh.</i>"
                )
            elif dedup_last.get('later_cancelled'):
                lines.append(
                    "<i>A later run was cancelled and saved nothing; these are "
                    "the results of the last complete run.</i>"
                )

        self._stats_label.setText("<br>".join(lines))

    def _dedup_results_on_record(self) -> bool:
        """True when the last duplicate-detection run completed AND its
        results are still present. The run log lives in caseresults.db
        but the results live in casecache.db, a reconstructable cache
        that is deleted and recreated on a schema change — trusting the
        log alone would leave the box unticked with no results to show.
        A complete run that genuinely found no duplicates (output_rows
        0) counts as on record."""
        run = self._load_last_dedup_run()
        if not run or not run['complete']:
            return False
        if not run['output_rows']:
            return True
        try:
            with closing(_open_cache_db(self._case_dir)) as db:
                return count_duplicate_groups(db) > 0
        except Exception:
            return False

    _STAGE_NAMES = {process_stages.STAGE_LEVELDB: 'LevelDB indexing',
                    process_stages.STAGE_MEDIA_METADATA: 'EXIF/video metadata',
                    process_stages.STAGE_DUPLICATES: 'duplicates',
                    process_stages.STAGE_EMBEDDED_MEDIA: 'embedded media'}

    def _stage_checkbox(self, stage: str):
        """The checkbox of a process_stages stage key."""
        return {process_stages.STAGE_LEVELDB: self._chk_leveldb,
                process_stages.STAGE_MEDIA_METADATA: self._chk_media_metadata,
                process_stages.STAGE_DUPLICATES: self._chk_dedup,
                process_stages.STAGE_EMBEDDED_MEDIA: self._chk_embedded_media}[stage]

    def _leveldb_index_on_record(self) -> bool:
        """process_stages.leveldb_index_on_record for this case."""
        return process_stages.leveldb_index_on_record(self._case_dir)

    def _media_metadata_on_record(self) -> bool:
        """process_stages.media_metadata_on_record for this case."""
        return process_stages.media_metadata_on_record(self._case_dir)

    def _load_last_dedup_run(self) -> dict | None:
        if not self._case_dir:
            return None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                history = load_run_history(db, self._RUN_TYPE_DEDUP)
        except Exception:
            return None
        if not history:
            return None
        # A cancelled run saves nothing (DuplicateDetectionWorker.run), so
        # the results on record are the last complete run's.
        done = next((h for h in history if h['complete']), None)
        if done is None:
            return history[0]                    # only cancelled runs
        if not history[0]['complete']:
            done = dict(done, later_cancelled=True)
        return done

    # ── Case folder browse ────────────────────────────────────────────────────

    def _browse_case(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Case Folder",
                                                  self._case_edit.text())
        if not folder:
            return
        # Only whether the case folder has this archive's .zcd copy: hashing
        # it here read the whole file on the window (3.3 s, v0.50.152 test);
        # _do_path_change_check reads it on a worker.
        has_sidecar = os.path.isfile(_cd_cache_path(self._zip_path, folder))
        if not has_sidecar:
            btn = QMessageBox.question(
                self, "New Case Folder",
                f"The selected folder does not contain any existing case data "
                f"for this archive:\n\n{folder}\n\n"
                "Are you sure you want to use this as the case folder?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if btn != QMessageBox.StandardButton.Yes:
                return
        elif not _do_path_change_check(self, self._zip_path, folder):
            return   # mismatch — error shown, keep current case folder
        self._case_dir = folder
        self._case_edit.setText(folder)
        self._rebuild_tier_upgrade_ui()
        self._refresh_stats()

    # ── Operations ────────────────────────────────────────────────────────────

    def _scan_complete(self) -> bool:
        last = self._load_last_run()
        return last is not None and bool(last.get('complete'))

    def _load_current_header_tier(self) -> int:
        """0 if genuinely unknown (a legacy case predating this feature, no
        case_dir yet, or a scan that's still running in the background) —
        every tier 1/2/3 is then still offered as a fresh choice.
        Otherwise the tier this case's `header_types` cache is actually
        COMPLETE for (case_settings, key 'header_scan_complete_tier') —
        deliberately NOT the same as 'header_scan_tier' (see that key's
        own comment at its write site): a real race was found and fixed
        here — 'header_scan_tier' is persisted the MOMENT a tier is
        chosen, before its scan has even started, specifically so the
        banner can show the examiner's choice immediately even while a
        large Tier 3 scan is still running. Reading that same optimistic
        value here to decide whether the underlying data is trustworthy
        (available upgrades, and _show_archive_selection's own unscoped
        discovery) would answer both wrong while a scan is in flight —
        confirmed directly: opening this dialog (or checking "Find and
        select archives") shortly after choosing Tier 3 at case creation,
        before its background scan finished, showed archives outside
        scan_folders() as still 'Other' and silently excluded, exactly
        because the scan simply hadn't reached them yet despite the tier
        already reading '3'. See TODO.md item 20/21."""
        if not self._case_dir:
            return 0
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return int(load_case_setting(db, 'header_scan_complete_tier', '0'))
        except Exception:
            return 0

    def _rebuild_tier_upgrade_ui(self):
        """(Re)builds the tier radio group for whatever tier is currently
        persisted for self._case_dir — called once from __init__ and
        again from _browse_case, since switching case folders can
        genuinely switch which tiers are still available to upgrade to
        (a different case may already be further along).

        All three tiers are always shown; a tier already run is disabled
        and labeled "(already run)" rather than omitted, so the group
        reads as the case's whole progression, not just a menu of
        upgrades. Direct follow-up, 2026-09-26: "if teir 1 has already
        been run it should be greyed out but also selected[;] this
        should also be tru[e] if te[i]r 2 is run both 1 and 2 grey out
        and 2 selected and if all then all 3 grey out and tier 3
        selected." — the HIGHEST already-run tier is both disabled AND
        checked, reflecting current status at a glance, not just left
        unchecked; the user then moves the selection to a higher,
        enabled tier to actually request an upgrade. For a never-scanned
        case (current_tier 0), Tier 1 is the default instead — enabled
        and checked, a real actionable choice, not just status."""
        for rb in self._tier_radios.values():
            self._tier_button_group.removeButton(rb)
            rb.deleteLater()
        while self._tier_radios_container.count():
            self._tier_radios_container.takeAt(0)   # only ever holds these radio buttons

        self._current_tier = self._load_current_header_tier()
        # Is the HIGHEST already-run tier's own "complete" claim actually
        # backed by real coverage? Added 2026-10-10, direct report: a
        # case's 'complete' flag can claim a tier is done while most of
        # its real candidates were never scanned (see
        # _header_scan_staleness's own docstring). Only the highest tier
        # needs checking — a LOWER already-run tier is always subsumed by
        # a genuinely-complete higher one, and if the highest is itself
        # stale, that already covers everything beneath it too.
        self._current_tier_stale = False
        self._current_tier_gap_count = 0
        if self._current_tier > 0:
            staleness = _header_scan_staleness(self._case_dir, self._tier_counts)
            if staleness is not None:
                _, self._current_tier_stale, _cur, self._current_tier_gap_count = staleness
        self._selected_upgrade_tier = 0
        self._checked_tier_radio_id = 0
        self._tier_radios = {}
        for t in (2, 3):    # Standard and Everything (Tier 1 no longer offered)
            already_done = t <= self._current_tier
            stale_highest = already_done and t == self._current_tier and self._current_tier_stale
            label = _HEADER_SCAN_TIER_LABELS[t]
            if stale_highest:
                label = (f"{label} (already run, but {self._current_tier_gap_count:,} "
                         "file(s) may be unscanned — select to rerun)")
            elif already_done:
                label = f"{label} (already run)"
            rb = QRadioButton(label)
            rb.setEnabled(not already_done or stale_highest)
            if stale_highest:
                rb.setStyleSheet(f"color: {ERROR_COLOR};")
            self._tier_button_group.addButton(rb, t)
            self._tier_radios[t] = rb
            self._tier_radios_container.addWidget(rb)
        # Connect AFTER every radio exists, so the default selection below
        # (and any later real click) fires the handler with the full
        # dict/button-group already populated.
        for t, rb in self._tier_radios.items():
            rb.toggled.connect(lambda checked, t=t: self._on_process_tier_toggled(t, checked))
        self._candidate_count = 0
        # The highest already-run tier (status only, disabled) — or
        # Standard as a real, actionable default when nothing (or only the
        # older Tier 1) has run yet.
        default_tier = min(max(self._current_tier, 2), 3)
        # Tier 3 never needs its own confirm gate for this programmatic
        # default selection — only a deliberate user click should ever
        # show that dialog. _tier_building_default is checked (via
        # getattr, so it's safe even before this attribute has ever been
        # set) inside _on_process_tier_toggled.
        self._tier_building_default = True
        try:
            self._tier_radios[default_tier].setChecked(True)
        finally:
            self._tier_building_default = False
        self._update_header_status_label()

    def _load_requested_header_tier(self) -> int:
        """The tier last CHOSEN (written the moment it's picked, before
        its own scan starts) — read here only to detect and warn about a
        scan still running in the background, never to gate a real
        decision (see _load_current_header_tier's own comment for why
        that distinction matters)."""
        if not self._case_dir:
            return 0
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return int(load_case_setting(db, 'header_scan_tier', '0'))
        except Exception:
            return 0

    def _update_header_status_label(self):
        if self._current_tier <= 0:
            text = "No header scan recorded yet for this case."
        else:
            text = f"Current: {_HEADER_SCAN_TIER_LABELS[self._current_tier]}"
        if self._current_tier >= 3:
            text += " — already at the maximum tier, nothing higher to upgrade to."
        requested = self._load_requested_header_tier()
        if requested > self._current_tier:
            text += (f" ⚠ A Tier {requested} scan was requested and is still "
                     "running in the background — archive/type data may be "
                     "incomplete until it finishes.")
        # Stale-completion warning — added 2026-10-10, direct request to
        # also surface this here (not just the red radio label above),
        # same ERROR_COLOR this project converges every "something's
        # wrong" indicator on. Select the highlighted radio below to
        # rerun it.
        if getattr(self, '_current_tier_stale', False):
            text += (f' <span style="color:{ERROR_COLOR}; font-weight:bold;">'
                     f'⚠ {self._current_tier_gap_count:,} candidate file(s) under this '
                     'tier may never have been scanned — select the highlighted tier '
                     'below to rerun it.</span>')
        self._header_status_label.setText(text)

    def _on_process_tier_toggled(self, tier_id: int, checked: bool):
        """The tier radio group's one connected slot — see
        _rebuild_tier_upgrade_ui's own docstring for the design (a real
        QButtonGroup/QRadioButton set, replacing the earlier manually-
        exclusive checkboxes). QButtonGroup's own exclusivity means the
        previously-checked radio fires toggled(False) and the new one
        fires toggled(True) — only the latter matters here. Tier 3 gets
        the same shared confirm gate as CaseSettingsDialog's own picker
        (_confirm_tier3), but only for a deliberate user click — never
        for the programmatic default selection _rebuild_tier_upgrade_ui
        makes on open (see its own _tier_building_default flag).

        tier_id <= self._current_tier means this is an already-run tier's
        own radio, checked only to show current status at a glance (see
        _rebuild_tier_upgrade_ui) — never a real upgrade request, so
        self._selected_upgrade_tier stays/becomes 0 and no candidate
        count is computed for it. EXCEPT when tier_id is the highest
        tier AND it's flagged stale (self._current_tier_stale) — added
        2026-10-10: that radio is deliberately left ENABLED precisely so
        selecting it again starts a real rerun, not just a status
        re-display — see _rebuild_tier_upgrade_ui's own handling of
        stale_highest for why it's the only already-run tier this can
        ever apply to."""
        if not checked:
            return
        if (tier_id == 3 and not getattr(self, '_tier_building_default', False)
                and not _confirm_tier3(self)):
            # Revert to whichever radio was actually checked before this
            # click — a normal "select a different valid button"
            # operation, not the unreliable "uncheck back to nothing"
            # case a plain QRadioButton can't do. Tracked separately from
            # self._selected_upgrade_tier (below), since that's 0 both
            # "nothing chosen" and "the checked radio is just status" —
            # a real, previously-checked radio always exists by the time
            # a user can click Tier 3 here.
            prev = self._checked_tier_radio_id
            if prev and prev in self._tier_radios:
                self._tier_radios[prev].setChecked(True)
            return
        self._checked_tier_radio_id = tier_id
        stale_rerun = tier_id == self._current_tier and self._current_tier_stale
        if tier_id <= self._current_tier and not stale_rerun:
            self._selected_upgrade_tier = 0
            self._candidate_count = 0
            self._refresh_stats()
            return
        self._selected_upgrade_tier = tier_id
        # Deliberately just a COUNT here, not a file-path list — matching
        # Tier 1's own always-been-count-only display (see _refresh_stats'
        # "Files this upgrade will scan: N" line and _on_header_progress's
        # own live countdown once the scan actually runs). A per-path
        # list was tried and explicitly walked back per direct feedback:
        # the two tiers should behave the same way Tier 1 already did,
        # not gain an extra widget Tier 1 never had.
        self._candidate_count = self._tier_file_count(tier_id)
        if self._candidate_count is None and tier_id == 3 and self._request_tier3_count_fn:
            self._request_tier3_count_fn()   # arrives through set_tier_counts
        self._refresh_stats()

    def _tier_file_count(self, tier: int) -> int | None:
        """Files *tier* will read, or None while the background count runs
        (or, for Tier 3, until it is asked for)."""
        if self._tier_counts is None:
            return None
        return self._tier_counts['files'].get(tier)

    def set_tier_counts(self, tier_counts: dict) -> None:
        """The main window's background count arrived while this dialog was
        open. Mid-run only the number is kept (rebuilding the radios would
        reset the tier the run is using); otherwise the radios are rebuilt,
        since the stale warning depends on it, and the examiner's choice is
        put back."""
        self._tier_counts = tier_counts
        if not self._run_btn.isEnabled():
            return
        chosen = self._checked_tier_radio_id
        self._rebuild_tier_upgrade_ui()
        rb = self._tier_radios.get(chosen)
        if rb is not None and rb.isEnabled() and not rb.isChecked():
            self._tier_building_default = True   # no Tier 3 confirm: already confirmed
            try:
                rb.setChecked(True)
            finally:
                self._tier_building_default = False
        self._refresh_stats()

    def _on_embedded_media_toggled(self, checked: bool):
        """Scope radios + coverage label + skip-list controls are only
        meaningful once the scan itself is actually selected — hidden
        otherwise, same "don't show a choice that doesn't apply yet"
        convention the header-scan tier's own coverage label already
        follows."""
        self._rb_embedded_scope_app.setVisible(checked)
        self._rb_embedded_scope_all.setVisible(checked)
        self._embedded_scope_label.setVisible(checked)
        self._chk_embedded_media_skip_list.setVisible(checked)
        self._embedded_skip_list_btn.setVisible(checked)
        if checked:
            self._update_embedded_scope_label()
            self._grow_to_fit()

    def _grow_to_fit(self):
        """Ticking the embedded-media scan shows four more rows; at the
        dialog's fixed height Qt squashed the tier radios to a few pixels
        each. Grow to the preferred height instead (never shrink, never
        past the screen)."""
        self.layout().activate()
        want = self.sizeHint().height()
        screen = self.screen().availableGeometry().height() if self.screen() else want
        want = min(want, screen - 40)
        if self.height() < want:
            self.resize(self.width(), want)

    def _update_embedded_scope_label(self):
        """Direct instruction: "clearly indicate the current head tier
        level and indicate what it means" was about the Search Coverage
        dialog, but the SAME principle applies here — state plainly what
        the chosen scope covers and, just as importantly, that deleted-
        content recovery (freed pages/freeblocks/WAL history) is always
        included regardless of scope, never a separate silent toggle."""
        if self._rb_embedded_scope_all.isChecked():
            text = ("Covers: every SQLite database, plist and web cache "
                    "record in the entire archive, including OS/system areas.")
        else:
            text = ("Covers: SQLite databases, plists and web cache records everywhere "
                    "except the folders that hold no user data — the same as the header "
                    "scan and User Media — minus the ignore list.")
        text += (" Includes content recovered from freed pages, in-page "
                "freeblocks, and WAL history, not just what's currently live.")
        self._embedded_scope_label.setText(text)

    def _run_operations(self):
        upgrade_tier  = self._selected_upgrade_tier   # 0 if none picked
        run_scan      = upgrade_tier > 0
        run_integrity = self._chk_integrity.isChecked()
        if (not run_integrity and not run_scan
                and not self._chk_nested.isChecked()
                and not self._chk_embedded_media.isChecked()
                and not self._chk_media_metadata.isChecked()
                and not self._chk_leveldb.isChecked()
                and not self._chk_dedup.isChecked()):
            self._status_label.setText("Nothing to do — no operations selected.")
            return
        self._run_btn.setEnabled(False)
        self._close_btn.setEnabled(False)
        self._cancel_btn.setVisible(True)
        self._cancel_btn.setEnabled(True)
        self._scan_cancelled = False
        self._cancel_all = False
        self._integrity_cancelled = False
        self._status_label.setText("")
        self._post_integrity_scan = run_scan
        self._pending_upgrade_tier = upgrade_tier if run_scan else 0
        self._run_integrity = run_integrity
        self._finish_after_integrity = False
        self._dedup_beside = self._dedup_pending = self._finish_after_dedup = False
        self._dedup_label.setVisible(False)
        cpu = _apply_worker_processes()     # the counts the stages will use, for the log
        self._stage_log = stage_timing.StageLog(self._case_dir, _worker_setting_text())
        self._stage_failures = []
        self._start_stage_host(cpu)
        self._wait_for_case_open()

    def _start_stage_host(self, cpu: int) -> None:
        """The run's stages go to a process of their own (stage_host): in
        this one they shared the window's interpreter lock and stalled it
        1-6 s at a time (IOS17, 2026-12-08). Started now, its imports run
        while the case finishes opening; if it cannot start, the stages run
        on threads here as before."""
        self._close_stage_host()
        # Duplicate hashing runs beside the sweep and media metadata, and
        # each would otherwise start its own full process pool (A-98).
        share = stage_host.share_pool(
            self._chk_dedup.isChecked(),
            self._chk_embedded_media.isChecked() or self._chk_media_metadata.isChecked())
        try:
            self._host = stage_host.StageHost.start(
                {'cpu': cpu, 'disk': process_stages.DISK_PROCESSES, 'share_pool': share})
        except stage_host.HostUnavailable as exc:
            startup_log.message('warning', f"Process Case: no stage process ({exc})")
            self._host = None

    def _close_stage_host(self) -> None:
        host, self._host = getattr(self, '_host', None), None
        if host is not None:
            host.close_later()

    def _on_stage_failed(self, stage: str, text: str, kept: bool = True) -> None:
        """A stage ended without its result (its process ended, it raised,
        or its results could not be saved): said in the status line now and
        kept for the end of the run, never shown as a normal finish.
        *kept*: False for the header scan, which clears its earlier results
        first."""
        line = (f"{stage} did not finish: {text}. "
                + ("What it saved before is kept; run it again." if kept else "Run it again."))
        self._stage_failures.append(line)
        self._status_label.setText(line)

    def _stage_begin(self, name: str) -> None:
        """stage_timing: *name* starts now, the stage before it ends."""
        log = getattr(self, '_stage_log', None)
        if log is not None:
            log.begin(name)

    def _wait_for_case_open(self):
        """Start the first stage only once the case-open jobs are done.
        Run pressed straight after a case opened used to start the stages
        while those were still running (IOS17: ~12 s of Python work on four
        background threads), so both shared one Python lock and the window
        stalled for up to 1.3 s at a time (measured 2026-11-03)."""
        self._waiting_for_case_open = False
        if self._scan_cancelled or getattr(self, '_cancel_all', False):
            self._status_label.setText("Cancelled before any stage started.")
            self._finish_operations()
            return
        busy = self._load_jobs_running_fn() if self._load_jobs_running_fn else []
        if busy:
            self._waiting_for_case_open = True    # keeps the dialog open (closeEvent)
            self._status_label.setText(
                "Waiting for the case to finish opening ("
                + ", ".join(busy) + ")…")
            QTimer.singleShot(200, self._wait_for_case_open)
            return
        self._status_label.setText("")
        if self._run_integrity:
            self._start_integrity_check()
        else:
            self._continue_after_integrity()

    # Stage order (2026-11-01): integrity -> header scan -> nested archives ->
    # LevelDB indexing -> embedded media -> EXIF -> duplicates. Every stage
    # that reads files comes after unpacking, so it covers the unpacked ones;
    # LevelDB used to run before the header scan.

    def _continue_after_integrity(self):
        if self._stop_all_requested():
            return
        if self._post_integrity_scan:
            self._start_header_scan()
        elif self._chk_nested.isChecked():
            self._show_archive_selection()
        else:
            self._continue_after_nested()

    def _start_leveldb_stage(self):
        self._start_dedup_beside()
        if self._chk_leveldb.isChecked() and self._leveldb_coverage_fn and self._leveldb_index_fn:
            self._start_leveldb_indexing()
        else:
            self._continue_after_leveldb_indexing()

    def _start_leveldb_indexing(self):
        self._stage_begin('leveldb_index')
        self.leveldb_indexing_started.emit()
        _, unindexed = self._leveldb_coverage_fn()
        if not unindexed:
            self._status_label.setText(
                "LevelDB/IndexedDB indexing: already fully covered — nothing to do.")
            self.leveldb_indexing_done.emit()
            self._continue_after_leveldb_indexing()
            return
        total = len(unindexed)

        def _progress(done, total_):
            remaining = total_ - done
            if remaining > 0:
                self._status_label.setText(
                    f"Indexing LevelDB/IndexedDB folders for search: "
                    f"{remaining:,} of {total_:,} remaining…")

        def _done(failed=()):
            self._leveldb_indexing_active = False
            self._leveldb_index_failed = list(failed)
            if failed:
                self._status_label.setText(
                    f"Indexed {total - len(failed):,} of {total:,} LevelDB/IndexedDB "
                    f"folder(s) for search; {self._leveldb_failed_text()}")
            else:
                self._status_label.setText(
                    f"Indexed {total:,} LevelDB/IndexedDB folder(s) for search.")
            self.leveldb_indexing_done.emit()
            self._continue_after_leveldb_indexing()

        self._leveldb_indexing_active = True
        # Not in the stage process: each job holds open archive handles
        # (ZipEntry, made by plan_leveldb_search_index), and the decoding
        # is already on worker processes (leveldb_index_job).
        self._leveldb_index_fn(unindexed, on_progress=_progress, on_done=_done,
                              cancel_check=lambda: self._scan_cancelled)

    def _leveldb_failed_text(self) -> str:
        """One line on the folders the last indexing run could not read
        (reasons are in the log). Keyword Search does not cover them; the
        stage stays ticked so the next run tries them again."""
        failed = getattr(self, '_leveldb_index_failed', [])
        names = ", ".join(p.rsplit('/', 1)[-1] for p, _ in failed[:3])
        more = f" and {len(failed) - 3:,} more" if len(failed) > 3 else ""
        return (f"{len(failed):,} could not be read and are not covered by "
                f"Keyword Search ({names}{more}; reasons in Tools ▸ Open Log Folder).")

    def _continue_after_leveldb_indexing(self):
        if self._stop_all_requested():
            return
        if self._chk_embedded_media.isChecked():
            self._start_embedded_media_scan()
        else:
            self._continue_after_embedded_media()

    # ── Data integrity check ──────────────────────────────────────────────────

    def _start_integrity_check(self):
        sidecar, kind, candidates = _integrity_sidecar_path(
            self._zip_path, self._adapter)
        if sidecar is None:
            tried = "\n".join(
                f"  • {os.path.basename(c)}" for c in candidates
                if not c.endswith(('.PDF', '.UFD', '.SHA256')))
            if 'PDF' in kind:
                stem = os.path.splitext(
                    os.path.basename(self._zip_path))[0].split('_', 1)[0]
                if '-' in stem:
                    prefix = stem.split('-', 1)[0] + '-'
                    tried += f"\n  • a .pdf starting with '{prefix}'"
                tried += "\n  • any single .pdf file in the same folder"
            QMessageBox.warning(
                self, "Integrity Check Skipped",
                f"No {kind} was found next to the archive — there is "
                "nothing to check the data against.\n\n"
                f"Looked for:\n{tried}\n\n"
                "The data integrity check was skipped.")
            self._continue_after_integrity()
            return
        if 'PDF' in kind:
            udid_re = re.compile(r'^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}$')
            zip_id = os.path.splitext(
                os.path.basename(self._zip_path))[0].split('_', 1)[0]
            pdf_id = os.path.splitext(
                os.path.basename(sidecar))[0].split('_', 1)[0]
            if (udid_re.match(zip_id) and udid_re.match(pdf_id)
                    and zip_id.lower() != pdf_id.lower()):
                QMessageBox.warning(
                    self, "Integrity Check Skipped",
                    "The GrayKey report found next to the archive belongs to "
                    "a DIFFERENT device:\n\n"
                    f"  Archive UDID: {zip_id}\n"
                    f"  Report UDID:  {pdf_id}\n\n"
                    "The archive cannot be verified against this report.\n"
                    "The data integrity check was skipped.")
                self._continue_after_integrity()
                return
        try:
            self._expected_hashes = _extract_sidecar_hashes(sidecar)
        except OSError as exc:
            QMessageBox.warning(self, "Integrity Check Skipped",
                                f"Could not read {os.path.basename(sidecar)}:\n"
                                f"{exc}\n\nThe data integrity check was skipped.")
            self._continue_after_integrity()
            return
        if not self._expected_hashes:
            QMessageBox.warning(
                self, "Integrity Check Skipped",
                f"No SHA256 value could be found in "
                f"{os.path.basename(sidecar)}.\n\n"
                "The data integrity check was skipped.")
            self._continue_after_integrity()
            return
        # Beside the other stages, not before them (2026-11-18): it reads the
        # whole zip once and nothing else needs its result, but it was a
        # third of an IOS17 run (15.7 of 43.5 s on one core) with every
        # other stage waiting. hashlib and file reads release the GIL.
        self._integrity_label.setText("Hashing archive (SHA256)…")
        self._integrity_label.setVisible(True)
        self._integrity_worker = IntegrityCheckWorker(self._zip_path, host=self._host)
        self._integrity_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The data integrity hash", t))
        self._integrity_worker.progress.connect(self._on_integrity_progress)
        self._integrity_worker.done.connect(self._on_integrity_done)
        self._integrity_pending = True
        if getattr(self, '_stage_log', None) is not None:
            self._stage_log.begin('integrity_hash', sequential=False)
        self._integrity_worker.start()
        self._continue_after_integrity()

    def _on_integrity_progress(self, done_bytes: int, total: int):
        gb = 1024 ** 3
        pct = (done_bytes / total * 100) if total else 0
        self._integrity_label.setText(
            f"Hashing archive (SHA256): {done_bytes / gb:.1f} / "
            f"{total / gb:.1f} GB ({pct:.0f}%)")

    def _on_integrity_done(self, digest: str):
        self._integrity_pending = False
        if getattr(self, '_stage_log', None) is not None:
            self._stage_log.end('integrity_hash')
        if not digest:
            self._integrity_label.setText(
                "Integrity check cancelled." if getattr(self, '_integrity_cancelled', False)
                else "Integrity check failed — could not read the archive.")
            self._finish_waiting_for_integrity()
            return
        matched = digest in self._expected_hashes
        recorded = True
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    run_id = start_run_log(
                        db, self._RUN_TYPE_INTEGRITY, total=1,
                        notes=f"sha256={digest} "
                              f"{'match' if matched else 'MISMATCH'}")
                    complete_run_log(db, run_id, processed=1,
                                     output_rows=1 if matched else 0)
            except Exception as exc:
                recorded = False
                self._stage_failures.append(
                    f"The integrity check result ({'match' if matched else 'MISMATCH'}) could not "
                    f"be recorded in the case ({type(exc).__name__}). Run it again.")
        if matched:
            self._integrity_label.setText(
                "Integrity check passed — SHA256 matches the capture record.")
        else:
            QMessageBox.warning(
                self, "Data Integrity Warning",
                "The SHA256 hash of the FFS archive does NOT match the value "
                "recorded at capture.\n\n"
                f"Computed: {digest}\n\n"
                "The data has changed since it was captured and may be "
                "compromised.")
            self._integrity_label.setText(
                "⚠ Integrity check FAILED — archive hash does not match the "
                "capture record.")
        self._chk_integrity.setChecked(not recorded)
        self._refresh_stats()
        self._finish_waiting_for_integrity()

    def _finish_waiting_for_integrity(self):
        """The other stages ended before the hash: finish now."""
        if self._finish_after_integrity:
            self._finish_after_integrity = False
            self._finish_operations()

    def _start_header_scan(self):
        self._stage_begin('header_scan')
        self._run_id: int | None = None

        if self._case_dir:
            # No tier is on record from here until the scan has finished and
            # saved: the earlier results are cleared next, and if this run
            # fails (a full disk) there may be no second chance to say so.
            try:
                with must_save('the start of this run'):
                    with closing(_open_results_db(self._case_dir)) as results_db:
                        self._record_no_header_tier(results_db)
                        self._run_id = start_run_log(results_db, self._RUN_TYPE,
                                                     total=self._candidate_count or 0)
                    with closing(_open_cache_db(self._case_dir)) as cache_db:
                        clear_header_types(cache_db)
            except ResultsNotSaved as exc:
                self._on_stage_failed("The header scan", str(exc))
                self.header_scan_tier_done.emit(0)
                if self._chk_nested.isChecked():
                    self._show_archive_selection()
                else:
                    self._continue_after_nested()
                return
        self.header_types_cleared.emit()

        self._status_label.setText("Starting header scan…")
        # None if the background count hasn't arrived: the worker's first
        # progress signal (its full candidate count) fills it in.
        self._candidate_count = self._tier_file_count(self._pending_upgrade_tier)
        self._scan_worker = HeaderScanWorker(
            self._zip_path, self._ui_metadata,
            self._adapter,
            delta=self._delta,
            case_dir=self._case_dir,
            tier=self._pending_upgrade_tier,
            host=self._host,
        )
        self._scan_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The header scan", t, kept=False))
        self._scan_worker.progress.connect(self._on_header_progress)
        self._scan_worker.done.connect(self._on_header_done)
        self._scan_worker.start()

    def _on_header_progress(self, remaining: int):
        if self._candidate_count is None:
            self._candidate_count = remaining   # first signal: the full count
        self._status_label.setText(
            f"Scanning headers: {remaining:,} files remaining…"
            if remaining > 0 else "Finishing header scan…"
        )

    @staticmethod
    def _record_no_header_tier(results_db) -> None:
        """No header scan is complete for this case; the banner says it
        stopped."""
        save_case_setting(results_db, 'header_scan_complete_tier', '0')
        save_case_setting(results_db, 'header_scan_tier', '0')
        save_case_setting(results_db, HEADER_SCAN_STOPPED_KEY, '1')

    def _record_header_scan(self, n_total: int, n_found: int) -> None:
        """A finished header scan: the tier it reached (the complete tier
        last, so a save that fails partway leaves none), then its run-log
        entry. Both tier keys get the same value here: this is a real
        completion (_load_current_header_tier says how they can differ)."""
        tier = self._pending_upgrade_tier
        with closing(_open_results_db(self._case_dir)) as results_db:
            if tier > 0:
                # what the tier covered: _header_scan_staleness says why
                _save_header_scan_count(results_db, tier, self._tier_counts,
                                        self._ui_metadata, self._adapter)
                save_case_setting(results_db, HEADER_SCAN_STOPPED_KEY, '0')
                save_case_setting(results_db, 'header_scan_tier', str(tier))
                save_case_setting(results_db, 'header_scan_complete_tier', str(tier))
            if self._run_id is not None:
                copies = getattr(self._scan_worker, 'copies_read_once', 0)
                complete_run_log(
                    results_db, self._run_id, processed=n_total, output_rows=n_found,
                    notes=(f"{copies:,} files proven identical to another copy "
                           f"(same GrayKey SHA-256 or inode, size and CRC-32) were "
                           f"read once; each copy has the same result") if copies else None)

    def _on_header_done(self, results: dict):
        n_found   = len(results)
        n_total   = self._candidate_count or 0
        # a failed scan counts as cancelled: its tier is not reached
        cancelled = self._scan_cancelled or bool(getattr(self._scan_worker, 'failed_text', ''))

        # The types were saved by the worker (process_stages.header_scan). A
        # cancelled or failed scan leaves no tier on record, as
        # _start_header_scan left it: the earlier results are gone.
        if self._case_dir and not cancelled:
            try:
                with must_save('the end of this run'):
                    self._record_header_scan(n_total, n_found)
            except ResultsNotSaved as exc:
                cancelled = True
                self._on_stage_failed("The header scan", str(exc), kept=False)

        self.header_scan_done.emit(results)
        if cancelled:
            self.header_scan_tier_done.emit(0)      # the banner shows it stopped
        if not cancelled and self._pending_upgrade_tier > 0:
            self.header_scan_tier_done.emit(self._pending_upgrade_tier)
            # stages done before that go by type run again
            # (process_stages.due_after_header_upgrade)
            for stage in process_stages.due_after_header_upgrade(self._case_dir):
                self._stage_checkbox(stage).setChecked(True)

        # A skipped header scan still goes on to extraction; only "Stop all
        # stages" ends the run (via _continue_after_nested's check below).
        if self._chk_nested.isChecked() and not getattr(self, '_cancel_all', False):
            self._show_archive_selection()
        else:
            # Tier 2/3 re-check every file, not just unknown-extension
            # ones, so a raw n_found count would mostly be boring
            # reconfirmations of what the extension already said — see
            # _classify_header_scan_results for why only "newly
            # identified" and "mismatch found" are reported (Tier 1's own
            # message is unaffected: every one of its results is already
            # 'newly_identified' by construction, so the number shown is
            # identical to what n_found always was).
            new, mismatch = _classify_header_scan_results(results)
            if cancelled:
                msg = (f"Header scan stopped partway — {new:,} newly identified before it stopped")
                if mismatch:
                    msg += f", {mismatch:,} mismatched extension{'s' if mismatch != 1 else ''} found"
                msg += (". No header scan is recorded as complete for this case now; "
                        "run Standard again.")
            else:
                msg = (f"Header scan done — {new:,} newly identified")
                if mismatch:
                    msg += f", {mismatch:,} mismatched extension{'s' if mismatch != 1 else ''} found"
                msg += f", from {n_total:,} candidate{'s' if n_total != 1 else ''}."
            self._status_label.setText(msg)
            self._continue_after_nested()

    def _show_archive_selection(self):
        """Load header overrides, discover archives, then unpack every new
        one (no picker since 2026-11-26). Discovery is UNSCOPED (whole archive, not just
        app/user-accessible areas) once this case's effective tier is
        Tier 3 — see TODO.md item 21 for why Tier 3 alone doesn't already
        guarantee this without the explicit check below, and
        _discover_all_archives's own docstring for what unscoped changes."""
        self._stage_begin('nested_archives')

        # The effective tier accounts for an upgrade that just completed
        # in THIS run (self._current_tier isn't refreshed from
        # case_settings until _finish_operations, which runs after this
        # method) as well as whatever was already persisted before this
        # run started.
        effective_tier = self._current_tier
        if not self._scan_cancelled and self._pending_upgrade_tier > effective_tier:
            effective_tier = self._pending_upgrade_tier
        unscoped = effective_tier >= 3
        if unscoped:
            self._status_label.setText(
                "Reviewing every embedded archive across the whole case "
                "(Tier 3) — most turn out to be app-internal SDK/telemetry "
                "caches, not evidence; extraction usually isn't necessary "
                "before a routine search.")
        elif self._load_requested_header_tier() > effective_tier:
            # Real symptom this guards against, confirmed directly: a
            # Tier 3 scan requested at case creation runs in the
            # background and can still be in progress when this dialog
            # opens — without this note, the list silently looks scoped
            # to app/user areas with no indication that more may appear
            # once the scan actually finishes.
            self._status_label.setText(
                f"Note: a Tier {self._load_requested_header_tier()} scan is "
                "still running in the background — this list is limited to "
                "app/user-accessible areas until it completes.")

        # The search reads every path: on the background pool, not the GUI
        # thread (0.75 s of frozen window on IOS17, 2026-11-18). This method
        # runs again with the result; the part above is cheap and the same.
        found = getattr(self, '_archives_found', None)
        if found is None:
            meta, adapter = _copy_metadata(self._ui_metadata), self._adapter
            fut = _BG_POOL.submit(_run_stage, self._host, 'discover_archives', dict(
                case_dir=self._case_dir, ui_metadata=meta, ffs_adapter=adapter,
                unscoped=unscoped))
            self._status_label.setText(
                (self._status_label.text() + "\n" if self._status_label.text() else "")
                + "Looking for archives…")

            def _poll():
                if not fut.done():
                    QTimer.singleShot(50, _poll)
                    return
                try:
                    self._archives_found = fut.result()
                except Exception as exc:
                    # the stage process failed: nothing unpacked this run, said so
                    self._archives_found = []
                    self._on_stage_failed("Looking for archives", str(exc) or type(exc).__name__)
                self._show_archive_selection()
            QTimer.singleShot(50, _poll)
            return
        self._archives_found = None
        archives = found

        # Build lookup: ui_path -> DB record (includes error_msg)
        db_records: dict[str, dict] = {}
        if self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    db_records = {r['ui_path']: r for r in load_nested_archives(db)}
            except Exception:
                pass

        already_extracted = {p for p, r in db_records.items() if not r.get('error_msg')}
        already_failed    = {p for p, r in db_records.items() if r.get('error_msg')}

        # New: not yet attempted. Done: succeeded. Failed: previously errored (retryable).
        new_archives  = [a for a in archives if a['ui_path'] not in db_records]
        done_archives = [a for a in archives if a['ui_path'] in already_extracted]

        # Include ALL DB failure records — even ones outside current scan paths.
        arch_lookup = {a['ui_path']: a for a in archives}
        failed_archives = []
        for path in already_failed:
            err = db_records[path].get('error_msg', '')
            discovered = arch_lookup.get(path)
            if discovered:
                failed_archives.append(dict(discovered, error_msg=err))
            else:
                failed_archives.append({
                    'ui_path':   path,
                    'file_type': _get_file_type(path.rsplit('/', 1)[-1]),
                    'error_msg': err,
                    'mtime':     0,
                })

        # No archives, or the selection cancelled: carry on with the later
        # stages (they used to be skipped silently: _finish_operations).
        if not new_archives and not done_archives and not failed_archives:
            self._status_label.setText("No archive files found across all scanned locations.")
            self._continue_after_nested()
            return

        # Every archive found is unpacked, no picker (2026-11-26, owner
        # request): only an app's developer content is left packed
        # (nested_archive.SKIP_EXTENSIONS), and an archive that failed
        # before is not tried again. Both are counted and logged.
        skipped = [(a['ui_path'], nested_archive.skip_reason(a['ui_path']))
                   for a in new_archives]
        skipped = [(p_, why) for p_, why in skipped if why]
        skip_set = {p_ for p_, _ in skipped}
        todo = [a['ui_path'] for a in new_archives if a['ui_path'] not in skip_set]
        if skipped:
            startup_log.message('warning', f"Process Case: {len(skipped):,} archive(s) "
                                           "left packed as app developer content:")
            for p_, why in skipped[:200]:
                startup_log.message('warning', f"  {p_}: {why}")
        notes = []
        if done_archives:
            notes.append(f"{len(done_archives):,} already unpacked")
        if failed_archives:
            notes.append(f"{len(failed_archives):,} failed before (not retried)")
        if skipped:
            notes.append(f"{len(skipped):,} left packed as app developer content (see the log)")
        self._nested_notes = notes
        if not todo:
            self._status_label.setText(
                "No new archives to unpack" + (f": {', '.join(notes)}." if notes else "."))
            self._continue_after_nested()
            return
        self._start_nested_extraction(candidates=todo)

    def _start_nested_extraction(self, candidates: list[str] | None = None):
        if candidates is None:
            overrides = {}
            if self._case_dir:
                try:
                    with closing(_open_cache_db(self._case_dir)) as db:
                        overrides = load_header_types(db)
                except Exception:
                    pass
            candidates = _collect_nested_archive_candidates(
                self._ui_metadata, self._adapter, overrides)

        if not candidates:
            self._status_label.setText("No Archive-type files found in app data.")
            self._continue_after_nested()
            return

        self._status_label.setText(
            f"Extracting {len(candidates):,} archive(s)")
        self._nested_worker = NestedArchiveWorker(
            self._zip_path, self._case_dir, candidates,
            self._ui_metadata, self._adapter,
            self._delta, host=self._host,
        )
        self._nested_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("Archive unpacking", t))
        self._nested_errors: list[str] = []
        self._nested_worker.progress.connect(self._on_nested_progress)
        self._nested_worker.item_error.connect(self._on_nested_error)
        self._nested_worker.types_updated.connect(self.header_scan_done.emit)
        self._nested_worker.finished.connect(self._on_nested_done)
        self._nested_worker.start()

    def _on_nested_progress(self, done: int, total: int, ui_path: str):
        # Clearly named phase ("Nested archive extraction", never just
        # "Processing…") plus the exact file currently being decompressed
        # — direct feedback that a bare count wasn't informative enough
        # to tell at a glance what this step was actually doing.
        name = ui_path.rsplit('/', 1)[-1] if ui_path else ''
        suffix = f" — {name}" if name else ""
        self._status_label.setText(
            f"Nested archive extraction: {done:,} / {total:,}{suffix}")

    def _on_nested_error(self, ui_path: str, msg: str):
        self._nested_errors.append(f"{os.path.basename(ui_path)}: {msg}")

    def _on_nested_done(self, ok: int, err: int, new: int = 0):
        msg = f"Nested archives: {ok:,} extracted"
        if ok - new:
            msg += f" ({ok - new:,} of them already, earlier)"
        if err:
            first = self._nested_errors[0] if self._nested_errors else "unknown error"
            msg += f", {err:,} failed ({first})"
        notes = getattr(self, '_nested_notes', None)
        if notes:
            msg += "; " + ", ".join(notes)
        msg += "."
        # Rebuild compound gzip type overrides from the DB and push to the file
        # browser.  Done here (main thread) so it covers skipped files too and
        # avoids cross-thread signal chain issues.
        self._apply_gzip_type_overrides()
        if new:
            # Counted off the window (a file check per unpacked archive and a
            # pass over every unpacked file: 1.75 s frozen on IOS17,
            # v0.50.152 test); shown in the summary when it lands.
            self._start_unpacked_check_summary()
            # Newly unpacked files are in nothing done before: the stages
            # after this one run again (process_stages.due_after_unpacking).
            redo = [(self._STAGE_NAMES[st], self._stage_checkbox(st))
                    for st in process_stages.due_after_unpacking(self._case_dir)]
            ticked = [name for name, chk in redo if not chk.isChecked()]
            for _name, chk in redo:
                chk.setChecked(True)
            if ticked:
                msg += f" Re-ticked for the {new:,} newly unpacked archive(s): {', '.join(ticked)}."
        if not self._nested_worker.failed_text:      # else _on_stage_failed said so
            self._status_label.setText(msg)
        self.nested_extraction_done.emit()
        self._continue_after_nested()

    def _start_unpacked_check_summary(self) -> None:
        """_unpacked_header_check_summary on the background pool; the line
        goes on the progress label if that still shows the unpacking result,
        and into the summary (_refresh_stats) either way."""
        if not self._case_dir:
            return
        fut = _BG_POOL.submit(_unpacked_header_check_summary, self._case_dir)

        def _poll():
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                line = fut.result()
                if not line:
                    return
                self._unpacked_check_line = line
                text = self._status_label.text()
                if text.startswith("Nested archives:"):
                    self._status_label.setText(f"{text} {line}")
            except Exception:          # includes the dialog having closed meanwhile
                pass
        QTimer.singleShot(50, _poll)

    def _apply_gzip_type_overrides(self):
        """Emit every single-entry gzip-extracted archive's detected content
        type (e.g. 'JSON — gzip') as header_scan_done, so the file browser
        Type column updates. The reading (a file open and a query per
        archive) is on the background pool: on the GUI thread it froze the
        window 21-29 s after extraction on Windows (1,333 archives on
        IOS17; 0.2 s on the Mac), 2026-11-19."""
        if not self._case_dir:
            return
        fut = _BG_POOL.submit(_run_stage, getattr(self, '_host', None),
                              '_gzip_archive_types', {'case_dir': self._case_dir})

        def _poll():
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                types = fut.result()
                if types:
                    self.header_scan_done.emit(types)
            except Exception:          # includes the dialog having closed meanwhile
                pass
        QTimer.singleShot(50, _poll)

    def _running_stage(self):
        """(name, worker) of the stage running now, worker 'leveldb' for
        the LevelDB indexing (no QThread of its own here), or None. The
        integrity hash runs beside the other stages, so it counts only
        when nothing else is running."""
        for w, name in ((self._scan_worker, 'header scan'),
                        (self._nested_worker, 'archive extraction'),
                        (self._embedded_media_worker, 'embedded-media sweep'),
                        (self._media_metadata_worker, 'EXIF/video metadata'),
                        (self._dedup_worker, 'duplicate detection')):
            if w and w.isRunning():
                return name, w
        if getattr(self, '_leveldb_indexing_active', False):
            return 'LevelDB/IndexedDB indexing', 'leveldb'
        if self._integrity_worker and self._integrity_worker.isRunning():
            return 'data integrity hash', self._integrity_worker
        return None

    def _ask_cancel_choice(self, stage_name: str, hash_too: bool = False) -> str | None:
        """'all', 'stage', 'hash' or None (keep running). Before 2026-11-20
        Cancel silently stopped the running stage and the integrity hash,
        and the later stages then started anyway (a header-scan cancel also
        skipped archive extraction), so one press never meant "stop".
        *hash_too*: the integrity hash is running beside *stage_name*, so it
        gets its own button (2026-12-12): "Skip this stage" pressed to get
        rid of the hash used to stop the header scan or the sweep instead."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Cancel Process Case")
        box.setText(f"Stop every stage, or skip only the one running now ({stage_name})?")
        lines = [f"Skip {stage_name}: it is not recorded as finished, and the "
                 "stages after it still run."]
        if hash_too:
            lines.append("Skip the integrity hash: only the hash stops; "
                         f"{stage_name} and the stages after it carry on.")
        lines.append("Stop all stages: nothing more starts and the hash stops too.")
        lines.append("What is already saved is kept either way.")
        box.setInformativeText("\n".join(lines))
        all_btn = box.addButton("Stop all stages", QMessageBox.ButtonRole.DestructiveRole)
        skip_btn = box.addButton(f"Skip {stage_name}", QMessageBox.ButtonRole.AcceptRole)
        hash_btn = (box.addButton("Skip the integrity hash", QMessageBox.ButtonRole.AcceptRole)
                    if hash_too else None)
        keep_btn = box.addButton("Keep running", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(keep_btn)
        box.setEscapeButton(keep_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is all_btn:
            return 'all'
        if clicked is skip_btn:
            return 'stage'
        if hash_btn is not None and clicked is hash_btn:
            return 'hash'
        return None

    def _integrity_hash_running(self) -> bool:
        w = getattr(self, '_integrity_worker', None)
        return bool(w and w.isRunning())

    def _on_cancel(self):
        if getattr(self, '_waiting_for_case_open', False):
            # no stage has started yet: nothing to choose between
            self._cancel_all = True
            self._scan_cancelled = True
            return
        stage = self._running_stage()
        if stage is None:
            return                       # between stages: nothing running to cancel
        choice = self._ask_cancel_choice(
            stage[0], hash_too=(stage[1] is not self._integrity_worker
                                and self._integrity_hash_running()))
        if choice is None:
            return
        if choice == 'hash':
            if self._integrity_hash_running():
                self._integrity_cancelled = True
                self._integrity_worker.requestInterruption()
            return
        if choice == 'all':
            self._cancel_all = True
            self._scan_cancelled = True
            self._cancel_btn.setEnabled(False)
            if self._running_stage() is not None:
                # not if the run ended while the question was open: its own
                # end message is already showing
                self._status_label.setText("Stopping — no further stage will start…")
            for w in (self._scan_worker, self._nested_worker, self._embedded_media_worker,
                      self._media_metadata_worker, self._dedup_worker):
                if w and w.isRunning():
                    w.requestInterruption()
            if self._integrity_worker and self._integrity_worker.isRunning():
                self._integrity_cancelled = True
                self._integrity_worker.requestInterruption()
            return
        # Only the stage that was running when Cancel was pressed: if it
        # ended while the question was open, nothing is cancelled.
        _name, w = stage
        if w == 'leveldb':
            if getattr(self, '_leveldb_indexing_active', False):
                self._scan_cancelled = True          # its cancel_check reads this
        elif w.isRunning():
            if w is self._integrity_worker:
                self._integrity_cancelled = True
            else:
                self._scan_cancelled = True
            w.requestInterruption()

    def _stop_all_requested(self) -> bool:
        """Called where the next stage would start: True (and the run is
        finished) after "Stop all stages"; otherwise the next stage starts
        uncancelled, whatever happened to the one before."""
        if not getattr(self, '_cancel_all', False):
            self._scan_cancelled = False
            return False
        text = self._status_label.text()
        self._status_label.setText(
            (text + "\n" if text and not text.startswith("Stopping") else "")
            + "Stopped — the remaining stages were not run.")
        self._finish_operations()
        return True

    # ── Embedded-media sweep ────────────────────────────────────────────────

    def _continue_after_nested(self):
        """Runs after archive extraction (or in its place), on to LevelDB
        indexing and then the embedded-media sweep. Files unpacked from
        nested archives are swept too: their types come from unpacking
        (nested_archive.classify_unpacked, merged in
        _header_type_overrides_snapshot) and EmbeddedMediaScanWorker reads
        them from the unpacked archive (nested_archive.unpacked_file_index).
        Before 2026-10-22 this comment claimed so, but neither was true:
        they were typed by name only and every read silently failed."""
        if self._stop_all_requested():
            return
        self._start_leveldb_stage()

    def _continue_after_embedded_media(self):
        """Media-metadata extraction (app/media_metadata_scan.py) runs
        after EVERYTHING else before it, direct request: "it should be
        done as part of the process like the header review," reading
        nested-archive/embedded-media content that must already exist by
        the time this runs. No longer the real last stage — duplicate
        detection (_continue_after_media_metadata) was appended after it,
        2026-10-16."""
        if self._stop_all_requested():
            return
        if self._chk_media_metadata.isChecked():
            self._start_media_metadata_scan()
        else:
            self._continue_after_media_metadata()

    def _start_embedded_media_scan(self):
        self._stage_begin('embedded_media')
        scan_folders = (tuple(self._adapter.scan_folders())
                        if self._rb_embedded_scope_app.isChecked() else None)
        skip_entries = (embedded_media_skip_list.load(self._skip_list_platform)
                       if self._chk_embedded_media_skip_list.isChecked() else None)
        self._status_label.setText("Finding databases and property lists to scan…")
        self._embedded_media_worker = EmbeddedMediaScanWorker(
            self._zip_path, self._case_dir, self._ui_metadata,
            None, self._adapter,     # header types read on the worker
            self._delta, scan_folders, skip_entries,
            self._guid_to_bundle, self._folder_map, host=self._host,
        )
        self._embedded_media_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The embedded-media sweep", t))
        self._embedded_media_worker.discovery_done.connect(self._on_embedded_media_discovery)
        self._embedded_media_worker.progress.connect(self._on_embedded_media_progress)
        self._embedded_media_worker.finished_scan.connect(self._on_embedded_media_finished)
        self._embedded_media_worker.start()

    def _show_embedded_media_skip_list_dialog(self):
        EmbeddedMediaSkipListDialog(
            platform=self._skip_list_platform, ui_metadata=self._ui_metadata,
            adapter=self._adapter, guid_to_bundle=self._guid_to_bundle,
            folder_map=self._folder_map,
            parent=self).exec()

    def _on_embedded_media_discovery(self, n_databases: int, n_plists: int,
                                     n_already_scanned: int, n_skip_listed: int,
                                     n_cache: int = 0):
        self._embedded_media_totals = (n_databases, n_plists)
        if n_databases == 0 and n_plists == 0 and n_cache == 0:
            self._status_label.setText(
                "Embedded-media sweep: no SQLite databases, property "
                "lists or web cache records found to scan.")
            return
        msg = (f"Embedded-media sweep: found {n_databases:,} database(s), "
              f"{n_plists:,} property list(s) and {n_cache:,} web cache "
              "record(s) to scan…")
        notes = []
        if n_skip_listed:
            # embedded_media_skip_list.py -- an examiner-maintained "not
            # worth scanning" list, excluded before anything else so its
            # own count never overlaps processing_registry's below.
            notes.append(f"{n_skip_listed:,} on the known-noise skip list")
        if n_already_scanned:
            # processing_registry (db_utils.py) already covers these under
            # the current scan logic version -- skipped, not re-read.
            notes.append(f"{n_already_scanned:,} already scanned")
        if notes:
            msg += f" ({', '.join(notes)}, skipped)"
        self._status_label.setText(msg)

    def _on_embedded_media_progress(self, index: int, total: int,
                                    ui_path: str, file_size: int, counts: dict):
        name = ui_path.rsplit('/', 1)[-1] if ui_path else ''
        # Size shown right alongside the file name -- direct request, so a
        # large database taking visibly longer reads as "expected, it's
        # just big" rather than "did this hang?" (format_byte_size, same
        # helper the Search-scope-files dialog already used, promoted to
        # module level for this second real caller).
        suffix = f" — {name} ({format_byte_size(file_size)})" if name else ""
        found = (f"found so far: {counts['live_pictures']:,} picture(s), "
                f"{counts['live_videos']:,} video(s)")
        recovered = counts['recovered_pictures'] + counts['recovered_videos']
        if recovered:
            found += (f" ({counts['recovered_pictures']:,} picture(s) and "
                      f"{counts['recovered_videos']:,} video(s) recovered "
                      "from deleted content)")
        self._status_label.setText(
            f"Embedded-media sweep: {index:,} / {total:,}{suffix} — {found}")

    def _on_embedded_media_finished(self, summary: dict):
        if summary.get('error'):
            self._status_label.setText(
                f"Embedded-media sweep failed: {summary['error']}")
        else:
            total_hits = summary.get('total_hits', 0)
            recovered = (summary.get('recovered_pictures', 0)
                        + summary.get('recovered_videos', 0))
            complete = summary.get('complete', True)
            msg = (f"Embedded-media sweep {'done' if complete else 'stopped partway — not finished'}"
                  f" — {total_hits:,} item(s) found "
                  f"{'across' if complete else 'so far, of'} {summary.get('total_files', 0):,} file(s)")
            if recovered:
                msg += f", {recovered:,} recovered from deleted content"
            skip_notes = []
            skip_listed = summary.get('skip_listed', 0)
            if skip_listed:
                skip_notes.append(f"{skip_listed:,} on the known-noise skip list")
            already_scanned = summary.get('already_scanned', 0)
            if already_scanned:
                skip_notes.append(f"{already_scanned:,} already scanned")
            if skip_notes:
                msg += f" ({', '.join(skip_notes)}, skipped)"
            msg += "."
            not_full = summary.get('not_fully_scanned', 0)
            if not_full:
                msg += (f" {not_full:,} file(s) could not be fully scanned, so media in them "
                        "may be missing: see Not Fully Scanned….")
            if not complete:
                msg += (" It is not recorded as finished: the views that need it "
                        "will ask for it again, and the next run reads only the "
                        "files it did not reach.")
            self._status_label.setText(msg)
            if self._case_dir and complete:
                try:
                    with closing(_open_results_db(self._case_dir)) as db:
                        _save_ignore_list_used(
                            db, 'embedded_media',
                            everything=not self._rb_embedded_scope_app.isChecked())
                except Exception:
                    pass
        self.embedded_media_scan_done.emit()
        self._continue_after_embedded_media()

    def _start_media_metadata_scan(self):
        self._stage_begin('media_metadata')
        # Everything on the worker: the header types, the unpacked and
        # embedded files (read from the case folder) and the main-archive
        # candidates. All grow with the case (A-101).
        self._status_label.setText("Media metadata: finding Picture/Graphic/Video files…")
        self._media_metadata_worker = MediaMetadataScanWorker(
            self._zip_path, self._case_dir, self._ui_metadata, self._adapter,
            None, None, delta=self._delta, run_type=self._RUN_TYPE_MEDIA_METADATA,
            host=self._host)
        self._media_metadata_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("The EXIF/video metadata stage", t))
        self._media_metadata_worker.progress.connect(self._on_media_metadata_progress)
        self._media_metadata_worker.done.connect(self._on_media_metadata_done)
        self._media_metadata_worker.start()

    def _on_media_metadata_progress(self, remaining: int):
        self._status_label.setText(
            f"Media metadata: {remaining:,} file(s) remaining…"
            if remaining > 0 else "Finishing media metadata scan…")

    def _on_media_metadata_done(self, results: dict):
        # Already saved by the worker; a failed run said so (_on_stage_failed).
        if not self._media_metadata_worker.failed_text:
            self._status_label.setText(
                f"Media metadata scan done — {len(results):,} file(s) yielded "
                "EXIF/video metadata.")
            self.media_metadata_scan_done.emit(results)
        self._continue_after_media_metadata()

    def _continue_after_media_metadata(self):
        """The end of the chain. Duplicate detection (app/duplicate_scan.py)
        reads only the file list, the unpacked archives and the header
        types, so it runs beside LevelDB, the embedded-media sweep and the
        media metadata stage (_start_dedup_beside, 2026-11-28: it is mostly
        a few large files hashed on one core each, and other stages' work
        fills the rest of the machine meanwhile); _finish_operations waits
        for it. Started here only if it did not start there."""
        if self._stop_all_requested():
            return
        if self._chk_dedup.isChecked() and not self._dedup_beside:
            self._start_dedup_scan()
        else:
            self._finish_operations()

    def _start_dedup_beside(self):
        """Start duplicate detection beside the stages still to come
        (once per run), when it is ticked and the run has a case folder."""
        if self._dedup_beside or not self._chk_dedup.isChecked() or not self._case_dir:
            return
        if self._stop_all_requested():
            return
        self._dedup_beside = True
        self._dedup_pending = True
        self._dedup_label.setVisible(True)
        self._start_dedup_scan()

    def _dedup_text(self, text: str) -> None:
        (self._dedup_label if self._dedup_beside else self._status_label).setText(text)

    def _start_dedup_scan(self):
        if self._dedup_beside:
            if getattr(self, '_stage_log', None) is not None:
                self._stage_log.begin('duplicates', sequential=False)
        else:
            self._stage_begin('duplicates')
        # Candidates, save and run log are all on the worker (see
        # DuplicateDetectionWorker.run), including the "no .zcd cache:
        # honestly skip" check.
        if not self._case_dir:
            self._status_label.setText("Duplicate detection: no case folder — skipped.")
            self._finish_operations()
            return
        self._dedup_text("Duplicate detection: listing files…")
        confirm = None
        if self._chk_dedup_media_only.isChecked():
            confirm = process_stages.MediaGroupConfirmer(case_dir=self._case_dir)
        self._dedup_worker = DuplicateDetectionWorker(
            self._zip_path, self._case_dir, self._ui_metadata, self._adapter,
            self._RUN_TYPE_DEDUP, confirm_group=confirm, host=self._host)
        self._dedup_worker.stage_failed.connect(
            lambda t: self._on_stage_failed("Duplicate detection", t))
        self._dedup_worker.collected.connect(lambda n: self._dedup_text(
            f"Duplicate detection: checking {n:,} file(s) for size+CRC32 matches…"))
        self._dedup_worker.skipped.connect(self._on_dedup_skipped)
        self._dedup_worker.progress.connect(self._on_dedup_progress)
        self._dedup_worker.done.connect(self._on_dedup_done)
        self._dedup_worker.start()

    def _on_dedup_skipped(self, reason: str):
        self._dedup_text(f"Duplicate detection: {reason} — skipped.")
        self._dedup_ended()

    def _dedup_ended(self):
        """Duplicate detection is over: beside the others, finish if the
        chain was waiting for it; at the end of the chain, finish now."""
        if getattr(self, '_stage_log', None) is not None:
            self._stage_log.end('duplicates')
        if self._dedup_beside:
            self._dedup_pending = False
            if self._finish_after_dedup:
                self._finish_after_dedup = False
                self._finish_operations()
            return
        self._finish_operations()

    def _on_dedup_progress(self, done: int, total: int):
        if total == 0:
            self._dedup_text(
                "Duplicate detection: no size+CRC32 matches found — nothing to MD5-confirm.")
        else:
            self._dedup_text(
                f"Duplicate detection: MD5-confirming {done:,} / {total:,} "
                "candidate file(s)…")

    def _on_dedup_done(self, results: dict, complete: bool):
        # Saved, logged and counted by the worker.
        n_groups = getattr(getattr(self, '_dedup_worker', None), 'n_groups', 0)
        if getattr(getattr(self, '_dedup_worker', None), 'failed_text', ''):
            self._dedup_text(
                "Duplicate detection did not finish — the previous results, if any, are kept.")
        elif not complete:
            # not saved (DuplicateDetectionWorker.run): earlier results stay
            self._dedup_text(
                "Duplicate detection cancelled — nothing saved; the previous "
                "results, if any, are kept.")
        else:
            self._dedup_text(
                f"Duplicate detection done — {len(results):,} file(s) in "
                f"{n_groups:,} group(s) confirmed byte-identical.")
            self.duplicate_detection_done.emit(results)
        self._dedup_ended()

    def _finish_operations(self):
        if self._dedup_pending:
            # duplicates still running beside: finish when it ends (_dedup_ended)
            self._finish_after_dedup = True
            if getattr(self, '_stage_log', None) is not None:
                self._stage_log.end()      # the last chain stage, not the wait
            self._status_label.setText("Waiting for duplicate detection to finish…")
            return
        if self._integrity_pending:
            # the last stage ended before the hash: finish when it does
            # (_finish_waiting_for_integrity). A flag, not isRunning(): the
            # thread can still be ending after its done() was handled.
            self._finish_after_integrity = True
            if getattr(self, '_stage_log', None) is not None:
                self._stage_log.end()      # the last stage, not the wait for the hash
            return
        if getattr(self, '_stage_log', None) is not None:
            log, self._stage_log = self._stage_log, None
            log.close()
        self._close_stage_host()
        failures = getattr(self, '_stage_failures', None)
        if failures:
            text = self._status_label.text()
            self._status_label.setText(
                (text + "\n" if text and text not in failures else "") + "\n".join(failures))
            self._stage_failures = []
        if getattr(self, '_leveldb_index_failed', None):
            # Later stages replace the status line; keep this one visible.
            self._status_label.setText(
                (self._status_label.text() + "\n" if self._status_label.text() else "")
                + "LevelDB/IndexedDB: " + self._leveldb_failed_text())
            self._leveldb_index_failed = []
        self._run_btn.setEnabled(True)
        self._close_btn.setEnabled(True)
        self._cancel_btn.setVisible(False)
        self._rebuild_tier_upgrade_ui()
        self._refresh_stats()

    def _is_scanning(self) -> bool:
        return ((bool(self._scan_worker and self._scan_worker.isRunning())) or
                (bool(self._nested_worker and self._nested_worker.isRunning())) or
                (bool(self._integrity_worker and
                      self._integrity_worker.isRunning())) or
                (bool(self._embedded_media_worker and
                      self._embedded_media_worker.isRunning())) or
                (bool(self._media_metadata_worker and
                      self._media_metadata_worker.isRunning())) or
                (bool(self._dedup_worker and self._dedup_worker.isRunning())) or
                self._leveldb_indexing_active
                or getattr(self, '_waiting_for_case_open', False))

    def closeEvent(self, event):
        if self._is_scanning():
            event.ignore()
        else:
            super().closeEvent(event)

    def accept(self):
        if self._is_scanning():
            return
        super().accept()

    def reject(self):
        if self._is_scanning():
            return
        super().reject()


def _unpacked_header_check_summary(case_dir: str) -> str:
    """One line on the header check unpacked files got as they were
    unpacked (nested_archive.classify_unpacked: extension first, then
    the file's own bytes for an unknown extension, the same rule the
    File Browser applies to the main archive). Unpacking IS that check;
    this only reports it, so the examiner can see it happened. Qt-free:
    run on the background pool (ProcessDialog._start_unpacked_check_summary)."""
    try:
        index = nested_archive.unpacked_file_index(case_dir)
    except Exception:
        return ""
    by_content = sum(1 for _s, entry, ft in index.values()
                     if ft != 'Other' and _get_file_type(entry.rsplit('/', 1)[-1]) == 'Other')
    unknown = sum(1 for _s, _e, ft in index.values() if ft == 'Other')
    by_ext = len(index) - by_content - unknown
    return (f"Header check of all {len(index):,} unpacked files: {by_ext:,} typed by "
            f"extension, {by_content:,} from their content, {unknown:,} unknown.")
