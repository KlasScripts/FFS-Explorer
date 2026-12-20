"""file_actions.py — FileActionsMixin (inherited by FastZipBrowser): the File Browser's per-file actions — adding an entry to the embedded-media skip list (scoped to the app, its GUID or Android user folder generalised: _app_scoped_skip_entry), the User Media ignore list, searching one file for embedded media, extracting from the context menu, scanning the selected files' headers, and the nested-archive time note. Moved verbatim from ffs-explorer.py (step 2n)."""
from PySide6.QtCore import Qt
from app_prefs import _load_prefs
from contextlib import closing
from db_utils import _open_results_db
from db_utils import complete_run_log
from db_utils import start_run_log
from functools import partial
from media_list_dialogs import _ask_skip_reason
from process_stage_workers import NestedArchiveWorker
from process_stage_workers import SingleFileScanWorker
from selection_state import _TREE_PLACEHOLDER
from single_file_embedded_media import SingleFileEmbeddedMediaDialog
from single_file_embedded_media import SingleFileEmbeddedMediaWorker
import embedded_media_skip_list
import os
import re
import user_media_ignore_list


class FileActionsMixin:
    # Android apps' own EXTERNAL-storage per-app directory
    # (data/media/<user>/Android/data/<package>/...) — confirmed via
    # this project's own real archive as the actual location of exactly
    # the recurring-across-many-apps cache pattern this feature was built
    # for (Google Maps' own map_cache.db, bundled inside WhatsApp,
    # Telegram, Signal, ... under THIS prefix, not data/data/<package>/).
    # NOT folded into FfsAdapter.container_parents() itself (used more
    # broadly by app_intelligence.py/App Report for a different purpose)
    # — a real, deliberate scope decision to avoid risking a ripple
    # effect on that shared, more sensitive function for a need specific
    # to this one feature.
    _ANDROID_EXTERNAL_APP_RE = re.compile(r'^data/media/\d+/Android/data/([^/]+)/(.*)$')

    # Android's OTHER real OS-level multi-user directories, checked
    # 2026-09-24 against three independent real Android archives (14
    # JoshHickman, 15 CTF25 Cellebrite, 14 CTF26 Magnet) after the user
    # asked directly whether "other locations... are not consistent
    # between handset[s]" the way data/media/<user>/ is. All nine showed
    # user id "0" on all three real devices — no real evidence of a
    # different value has actually been observed in this project's own
    # test data, but Android's real multi-user mechanism (a work profile
    # or secondary user) genuinely can assign a different one, so this is
    # a real, just-not-yet-observed risk, closed here at negligible cost
    # rather than left open because it hasn't bitten anyone yet.
    _ANDROID_MULTIUSER_RE = re.compile(
        r'^(data/(?:system/users|system_ce|system_de|misc_ce|misc_de|'
        r'user|user_de)|data/misc/vold/user_keys/(?:ce|de))/\d+(/.*)?$')

    # A real GUID (36-char hyphenated hex) ANYWHERE else in a path —
    # confirmed 2026-09-24 against a real iOS archive that an app has a
    # SECOND, separate GUID-named container beyond the Data container
    # container_parents()/container_bundle_id already resolve:
    # Containers/Bundle/Application/<GUID>/<AppName>.app/... (see
    # CLAUDE.md's own "iOS app registry (LaunchServices)" entry — this
    # Bundle GUID is confirmed different per-install from the Data
    # container's own GUID, and there's no equivalent bundle-id map for
    # it built at metadata-parse time to resolve it the same clean way).
    # Wildcarding just the GUID segment (not resolving it to a bundle id)
    # still generalizes usefully in practice: everything AROUND it,
    # including the real app-identifying "<AppName>.app" folder name
    # (Signal.app, Telegram.app, ...), stays literal.
    _GUID_ANYWHERE_RE = re.compile(
        r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')

    def _app_scoped_skip_entry(self, ui_path: str) -> str:
        """The skip-list entry to add for *ui_path*, in priority order:
        (1) Android external-storage per-app dir → package/relative;
        (2) a FfsAdapter.container_parents()-recognized app container
        (Android internal storage, every iOS container shape
        container_bundle_id can resolve) → bundle-or-package-id/relative;
        (3) a real Android OS-level multi-user directory → the same path
        with the per-user numeric id wildcarded; (4) any OTHER real GUID
        segment found anywhere in the path → the same path with just that
        segment wildcarded; (5) otherwise, the full literal path, for a
        genuinely stable system path with no known-variable segment at
        all. Added 2026-09-24, direct follow-up concern: "there should
        not be a risk of a user accidentally doing a db that for one app
        is irrelevant but for another has useful stuff" (tiers 1-2), then
        "is this true for other location[s]... on both android and ios?"
        (tiers 3-4, after checking real data rather than assuming either
        way — see this method's own tier comments above for what was
        actually confirmed on real archives)."""
        m = self._ANDROID_EXTERNAL_APP_RE.match(ui_path)
        if m:
            return f"{m.group(1)}/{m.group(2)}"
        for parent in self._adapter.container_parents(self.folder_map):
            prefix = parent + '/'
            if ui_path.startswith(prefix):
                rest = ui_path[len(prefix):]
                child_name, _, relative = rest.partition('/')
                bundle_id = self._adapter.container_bundle_id(
                    f'{parent}/{child_name}', self.guid_to_bundle)
                if bundle_id and relative:
                    return f"{bundle_id}/{relative}"
                break
        m = self._ANDROID_MULTIUSER_RE.match(ui_path)
        if m:
            return f"{m.group(1)}/*{m.group(2) or ''}"
        g = self._GUID_ANYWHERE_RE.search(ui_path)
        if g:
            return ui_path[:g.start()] + '*' + ui_path[g.end():]
        return ui_path

    def _toggle_embedded_media_skip_list(self, ui_path: str, was_on_list: bool) -> None:
        """Right-click "Add to"/"Remove from Embedded-Media Skip List" —
        added 2026-09-24, the natural workflow this feature was actually
        built for: an examiner reviewing a big database decides right
        there that it's not worth ever scanning again, rather than
        having to open the Process Case dialog and type the filename in
        by hand. Adds via _app_scoped_skip_entry — app-scoped whenever
        possible, a bare basename only for a file outside any app
        container — rather than always adding a bare, unscoped filename;
        a deliberately BROADER entry (matching a filename across every
        app, e.g. a bundled third-party SDK cache confirmed identical
        everywhere it appears) is still possible, just only via the
        "View/Edit List…" dialog's own "Add…" button, where typing a
        bare filename is a conscious choice rather than this action's
        own default. Removing targets every entry that currently matches
        this file (embedded_media_skip_list.find_matching_entries), not
        a single guessed one, since a scoped entry added here and a
        broader one added separately via the dialog could both apply to
        the same file. Shows the ACTUAL entry text added/removed in the
        status bar, not just the bare filename, so the examiner can see
        exactly what scope was applied. Reads/writes whichever platform's
        own store applies to the currently open archive
        (_skip_list_platform) — never the other platform's list."""
        platform = self._skip_list_platform()
        if was_on_list:
            entries = embedded_media_skip_list.find_matching_entries(
                self._adapter.canonical_app_path(
                    ui_path, self.guid_to_bundle, self.folder_map),
                platform=platform)
            for entry in entries:
                embedded_media_skip_list.remove_entry(entry, platform)
            self.status_bar.showMessage(
                f"Removed from embedded-media skip list: {', '.join(entries)}", 6000)
        else:
            entry = self._app_scoped_skip_entry(ui_path)
            reason = _ask_skip_reason(self, entry)
            if reason is None:
                return
            embedded_media_skip_list.add_entry(entry, platform, *reason)
            self.status_bar.showMessage(
                f"Added to embedded-media skip list: {entry}", 6000)

    def _canonical_user_media_entry(self, ui_path: str) -> str:
        """Canonicalize *ui_path* (GUID → bundle id, see FfsAdapter.
        canonical_app_path()) before it's stored in or compared against
        user_media_ignore_list.py's own GLOBAL, cross-case list — added
        2026-10-10, direct correction: a raw per-install GUID stored
        there would only ever match the one case it was added from."""
        return self._adapter.canonical_app_path(
            ui_path, self.guid_to_bundle, self.folder_map)

    def _add_to_user_media_ignore_list(self, paths: list) -> None:
        """Right-click "Add to User Media Ignore List" — added
        2026-09-27. Only ever reachable from the menu when Preferences'
        own "Allow adding..." checkbox is on (see show_table_context_
        menu), but re-checked here too, defensively, since this is a
        real exclusion with real evidentiary risk if it were ever
        triggered some other way."""
        if not _load_prefs().get('user_media_ignore_editable', False):
            return
        canonical_paths = [self._canonical_user_media_entry(p) for p in paths]
        user_media_ignore_list.add_entries(canonical_paths)
        n = len(paths)
        self.status_bar.showMessage(
            f"Added {n:,} item{'s' if n != 1 else ''} to the User Media "
            "ignore list", 6000)

    def _remove_from_user_media_ignore_list(self, paths: list) -> None:
        """Right-click "Remove from User Media Ignore List" — always
        available regardless of the "Allow adding..." preference, since
        undoing an existing exclusion carries none of the risk adding a
        new one does (see user_media_ignore_list.py's own docstring)."""
        for p in paths:
            user_media_ignore_list.remove_entry(self._canonical_user_media_entry(p))
        n = len(paths)
        self.status_bar.showMessage(
            f"Removed {n:,} item{'s' if n != 1 else ''} from the User "
            "Media ignore list", 6000)

    def _search_embedded_media_for_file(self, ui_path: str) -> None:
        """Manual, single-file "Search for Embedded Media" context-menu
        action — see SingleFileEmbeddedMediaWorker/Dialog's own
        docstrings for the full design. Non-modal (.show(), not .exec())
        so the examiner can keep browsing while it runs, same
        "don't block the GUI thread" reasoning every other worker in
        this file already follows — the dialog's own closeEvent/reject
        guard stop it being closed out from under a still-running
        worker."""
        if not self.zip_path or not self._case_dir:
            return
        dlg = SingleFileEmbeddedMediaDialog(ui_path, parent=self)
        # "Scan Anyway" (processing_registry check-first, 2026-09-23):
        # wired once, here, at dialog creation — restarts the same
        # search on the same dialog with force_rescan=True, rather than
        # popping a second window.
        dlg.scan_anyway_requested.connect(
            partial(self._run_single_file_embedded_media_search, dlg,
                    ui_path, True))
        self._run_single_file_embedded_media_search(dlg, ui_path, False)
        dlg.show()

    def _run_single_file_embedded_media_search(self, dlg: 'SingleFileEmbeddedMediaDialog',
                                               ui_path: str, force_rescan: bool) -> None:
        worker = SingleFileEmbeddedMediaWorker(
            self.zip_path, self._case_dir, ui_path, self._adapter,
            force_rescan=force_rescan)
        dlg._worker = worker
        self._single_file_embedded_worker = worker

        worker.unsupported.connect(dlg.show_unsupported)
        worker.already_processed.connect(dlg.show_already_processed)
        worker.started_scan.connect(dlg.show_scanning)
        worker.finished_scan.connect(
            partial(self._on_single_file_embedded_media_finished, dlg))

        worker.start()

    def _on_single_file_embedded_media_finished(self, dlg: 'SingleFileEmbeddedMediaDialog',
                                                 summary: dict) -> None:
        dlg.show_result(summary)
        if summary.get('total_hits', 0) > 0:
            # Reuses the exact same injection + tree-update logic the
            # bulk ProcessDialog scan already triggers on its own
            # completion — a single-file hit needs the identical
            # treatment (container becomes a real folder, "Embedded
            # Media" button count refreshed), just reached from a
            # different trigger.
            self._on_embedded_media_scan_injected()

    def _extract_from_context_menu(self, ui_path: str) -> None:
        """Extract a single archive right-click entry without opening ProcessDialog."""
        if not self.zip_path or not self._case_dir:
            return
        self.status_bar.showMessage(f"Extracting {os.path.basename(ui_path)}…")
        worker = NestedArchiveWorker(
            self.zip_path,
            self._case_dir,
            [ui_path],
            self.full_metadata,
            self._adapter,
            self._local_extra_delta,
        )
        # partial binds ui_path; the signal appends (ok, err, newly extracted).
        worker.finished.connect(partial(self._on_context_extract_done, ui_path))
        self._context_extract_worker = worker
        worker.start()

    def _on_context_extract_done(self, ui_path: str, ok: int, err: int, _new: int = 0) -> None:
        if ok > 0:
            saved_checked = set(self._checked_folders)
            parent_path = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ''

            self._inject_nested_archives()

            # Collect siblings already in the tree before inserting the new zip.
            parent_item = self._find_tree_item(parent_path)
            sibling_paths: list[str] = []
            zip_item = None
            if parent_item is not None and not self._item_has_placeholder(parent_item):
                for row in range(parent_item.rowCount()):
                    child = parent_item.child(row)
                    cp = child.data(Qt.ItemDataRole.UserRole)
                    if cp and cp != _TREE_PLACEHOLDER:
                        sibling_paths.append(cp)
                zip_item = self._insert_tree_folder_item(
                    parent_item, ui_path, Qt.CheckState.Unchecked)

            # Auto-tick the zip only when every sibling was already ticked —
            # so it joins the background aggregate list without extra user action.
            if sibling_paths and all(s in saved_checked for s in sibling_paths):
                self._checked_folders.add(ui_path)
                if zip_item is not None:
                    self._tree_populating = True
                    try:
                        zip_item.setCheckState(Qt.CheckState.Checked)
                    finally:
                        self._tree_populating = False

            # Always navigate into the archive so its contents are shown immediately.
            self.navigate_tree_to_path(ui_path)

            self.status_bar.showMessage(
                f"Extracted: {os.path.basename(ui_path)}", 5000)
        else:
            self.status_bar.showMessage(
                f"Extraction failed ({err} error(s)): {os.path.basename(ui_path)}", 5000)

    def _scan_selected_headers(self, ui_paths: list, primary_path: str | None = None):
        if not self.zip_path or not ui_paths:
            return
        n = len(ui_paths)
        self.status_bar.showMessage(f"Scanning {n} file header(s)…")
        self._single_scan_paths        = ui_paths
        self._single_scan_primary_path = primary_path
        self._single_scan_run_id: int | None = None
        if self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    self._single_scan_run_id = start_run_log(
                        db, 'header_scan_single',
                        total=n,
                        notes='\n'.join(ui_paths),
                    )
            except Exception:
                pass
        self._single_scan_worker = SingleFileScanWorker(
            self.zip_path, ui_paths, self._adapter,
            self._local_extra_delta, case_dir=self._case_dir,
        )
        self._single_scan_worker.done.connect(self._on_single_scan_done)
        self._single_scan_worker.start()

    def _on_single_scan_done(self, results: dict):
        n_total   = len(self._single_scan_paths)
        n_updated = len(results)
        if self._case_dir and self._single_scan_run_id is not None:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    complete_run_log(db, self._single_scan_run_id,
                                     processed=n_total, output_rows=n_updated)
            except Exception:
                pass
        primary = getattr(self, '_single_scan_primary_path', None)

        def refresh():
            self._refresh_current_file_view(preserve_filter=True, select_path=primary)
            if results:
                self._refresh_view_counts()   # the User Media count depends on these types
            self.status_bar.showMessage(
                f"Header scan: {n_updated} of {n_total} file(s) identified"
            )
        # saved by the worker (_save_header_types_now); merged, then shown
        self._apply_header_types(results, then=refresh)


    # Column widths of the File Browser, in pixels; any other column is as
    # wide as its heading, at least _COL_WIDTH_OTHER.
    _COL_WIDTHS = {'Name': 280, 'Created': 170, 'Changed': 170, 'Modified': 170,
                   'Accessed': 170, 'Type': 110, 'Size (Bytes)': 100, 'Files': 70,
                   'App': 200, 'Path': 480, 'UUID': 270, 'MD5': 250,
                   'Taken': 170, 'Taken (EXIF)': 170, 'Other Metadata (EXIF)': 260}
    _COL_WIDTH_OTHER = 120







    def _nested_archive_times_text(self, archive: str) -> str:
        """The unpacked archive's own file-system times, as the case's
        time setting shows them, e.g. "Created 2024-07-02 10:00:00 UTC,
        Modified ...": when the zip was written on the phone."""
        meta = self.full_metadata.get(archive) or {}
        parts = [f"{h} {self.format_ts(meta.get(k))}" for h, k in self._time_cols
                 if k != 'atime' and meta.get(k)]
        return ', '.join(parts) or 'no time recorded'

    def _local_time_tip_for_row(self, ui_path):
        meta = self.full_metadata.get(ui_path) or {}
        archive = meta.get('_archive_path') or ''
        return ("This time comes from the zip's DOS field inside an unpacked archive. It is "
                "the local clock of whatever made that zip, zone unknown: not UTC, not "
                "converted by the Time setting, and not on the Timeline.\n\n"
                f"The file arrived on the phone inside {archive.rsplit('/', 1)[-1] or 'the archive'}, "
                f"written on the phone: {self._nested_archive_times_text(archive)}.")

    def _update_nested_time_note(self) -> None:
        """The line above the file table when the open folder is inside an
        unpacked archive whose files have only a local DOS time."""
        note = getattr(self, '_nested_time_note', None)
        if note is None:
            return
        path = getattr(self, '_view_path', '') or ''
        archive = next((a for a in getattr(self, '_nested_archive_map', {})
                        if path == a or path.startswith(a + '/')), None)
        n = 0
        if archive:
            cache = self.__dict__.setdefault('_nested_local_counts', {})
            if archive not in cache:
                pre = archive + '/'
                fm_ = self.full_metadata
                cache[archive] = sum(1 for p in fm_ if p.startswith(pre)
                                     and (m := fm_.get(p)) and m.get('mtime_local'))
            n = cache[archive]
        if not n:
            note.setVisible(False)
            return
        note.setText(
            f"⚠ {n:,} file(s) in {archive.rsplit('/', 1)[-1]} have only the zip's own time, "
            f"shown in orange: local to whatever made the zip, zone unknown, not UTC and not "
            f"on the Timeline. They arrived on the phone with the archive, written: "
            f"{self._nested_archive_times_text(archive)}.")
        note.setVisible(True)
