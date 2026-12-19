"""bookmark_panel.py — the window's bookmark panel and selection groups:
the groups list, colours, New Group / Add to group / Show group, saving the
current selection as a group, Selected Files, the user-media counts shown in
the panel, and the File Browser's bookmark tints. Moved verbatim from
ffs-explorer.py's "Bookmarks" section (step 2e, 2026-12-19); FastZipBrowser
inherits BookmarkPanelMixin."""
import file_browser_presets
import off_window
import selection_state
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QCursor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QColorDialog, QDialog, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QTextEdit, QVBoxLayout, QWidget)
from app_prefs import _format_tool_ts_local
from bg_pools import _BG_POOL
from bookmark_tree import _BM_GROUP_PREFIX, _SELECTED_FILES_SENTINEL, BookmarkItem
from contextlib import closing
from db_utils import (
    _open_results_db, BOOKMARK_COLOR_PALETTE, delete_bookmark_group,
    load_bookmark_colors_multi, load_bookmark_entries, load_bookmark_groups,
    load_seen_media_paths, save_bookmark_entries, save_bookmark_group,
    unmark_media_seen, update_bookmark_group_color)
from dialog_helpers import error_label
from file_table_model import FileTableModel
from functools import partial
from preferences_dialog import PreferencesDialog
from selection_state import _count_selected_files


class BookmarkPanelMixin:
    # ── Bookmarks ─────────────────────────────────────────────────────────────

    def _refresh_bookmark_panel(self):
        """Repopulate the bookmark list panel below the folder tree.

        The results DB is opened on the background pool — the first open of a
        fresh case creates the schema, which took ~600 ms of main-thread hang
        when done synchronously.  The UI update runs back on the main thread
        via a polled future."""
        if not getattr(self, '_case_dir', None):
            return
        case_dir = self._case_dir
        if hasattr(self, '_art_refresh_bookmarks'):
            self._art_refresh_bookmarks()       # a row or file bookmark changed: the open report too
        self._bookmark_refresh_seq = getattr(self, '_bookmark_refresh_seq', 0) + 1
        my_seq = self._bookmark_refresh_seq

        def _load():
            with closing(_open_results_db(case_dir)) as db:
                groups = load_bookmark_groups(db)
                if not groups:
                    save_bookmark_group(db, 'Evidence', 'Files directly relevant to the investigation')
                    save_bookmark_group(db, 'Interesting', 'Files worth reviewing further')
                    groups = load_bookmark_groups(db)
                import bookmark_records
                counts = bookmark_records.counts(db)
            return groups, counts

        fut = _BG_POOL.submit(_load)

        def _poll():
            if my_seq != self._bookmark_refresh_seq:
                return  # superseded by a newer refresh
            if not fut.done():
                QTimer.singleShot(30, _poll)
                return
            try:
                groups, counts = fut.result()
            except Exception:
                return
            self._apply_bookmark_groups(groups, counts)

        QTimer.singleShot(10, _poll)

    def _current_selection_item_count(self) -> int:
        """How many distinct real FILES the current tick-based
        selection resolves to right now — added 2026-10-01 for the
        "Selected Files" panel entry, replacing the removed "Show N
        Selected Items" button's own count. Fixed, not just moved: the
        old button only ever counted _checked_folders, silently
        ignoring a lone ticked file — see
        _get_paths_for_current_selection's own docstring for why a
        plain file needs counting too.

        Originally mirrored _rebuild_file_view_from_checked's own
        direct-children-only aggregation (a folder counted as however
        many direct children it has, subfolders included as a single
        item each) — changed 2026-10-03, direct request/decision after
        the Media Browser's new "Not Relevant" deselection (see
        FastZipBrowser._deselect_path) exposed a real, surprising
        consequence of that shallow convention: excluding one file from
        a fully-checked folder demotes it via _exclude_from_full_ancestor,
        which re-expands every OTHER sibling into its own individual
        _checked_folders/_checked_files entry — and a sibling SUBFOLDER,
        once re-expanded, then contributes ITS OWN full direct-children
        count to this total instead of counting as a single item the
        way it did as part of the parent's one compact entry. Confirmed
        directly against a real archive: deselecting 500 files via "Not
        Relevant" left this count net +77 instead of decreasing, purely
        from that re-expansion, even though every one of those 500
        files individually, correctly, stopped reading as selected.

        Now counts every real FILE at any depth under each checked
        folder (_collect_files_recursive, which already excludes
        folders from its own output) instead — a file is the atomic
        unit this number is named for, so excluding one always reduces
        it by exactly one, regardless of how many subfolders happen to
        sit between it and whichever ancestor used to be the compact
        entry. Deliberately NOT applied to _rebuild_file_view_from_checked
        itself — that method's own shallow, direct-children aggregate
        VIEW (which still shows a subfolder as a single row, matching
        ordinary folder browsing) is unchanged; only this COUNT needed
        fixing, not the listing it's displayed alongside.

        Synchronous; the "Selected Files" label itself is counted on
        _BG_POOL instead (_refresh_selected_files_panel_label)."""
        return _count_selected_files(self._checked_folders, self._checked_files,
                                     self.folder_map, self._is_folder_path)

    def _reset_not_relevant_marks(self) -> None:
        """Preferences ▸ Media Browser ▸ "Reset 'Not Relevant' Marks…"
        (added 2026-10-03 on the User Media bookmark row, moved
        2026-12-12; direct request: "a button[,] like deselect for
        selected files[,] call[ed] reset[,] so that the file[s] that have
        been marked as not relevant are [re-]added"). Un-marks EVERY file this case's media_seen table holds
        as seen (the only way a file gets there is "Not Relevant" — see
        app/media_viewer.py's _on_media_not_relevant) and re-adds them
        all to the tick-based selection — a full, case-wide reversal,
        not scoped to just the last batch (that's "Undo"'s own,
        narrower job)."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                seen_paths = load_seen_media_paths(conn)
                if not seen_paths:
                    self.status_bar.showMessage(
                        "Nothing to reset — no files are currently marked "
                        "\"Not Relevant\".")
                    return
                unmark_media_seen(conn, list(seen_paths))
        except Exception:
            self.status_bar.showMessage(
                "Could not reset — see console for details")
            return

        self._checked_files.update(seen_paths)
        self._media_seen_paths = set()
        if hasattr(self, '_media_delegate'):
            self._media_delegate.set_seen_paths(set())
        # No specific "last batch" survives a full reset — added
        # 2026-10-03, so a stale Undo click afterward can't partially
        # re-mark/re-deselect a subset of what Reset just restored.
        self._media_last_seen_batch = None
        self._media_last_seen_batch_deselected = []
        if hasattr(self, '_media_undo_seen_btn'):
            self._media_undo_seen_btn.setEnabled(False)

        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()
        if getattr(self, '_media_hide_seen', False):
            page = self._media_page_index
            self._recompute_media_all_paths(then=lambda: (self._load_media_page(page),
                                                          self._update_media_status_text()))
        self._refresh_view_counts()       # "to review" counts
        self.status_bar.showMessage(
            f"Reset — {len(seen_paths):,} file(s) no longer marked \"Not "
            "Relevant\" and re-selected.")

    def _apply_bookmark_groups(self, groups, record_counts=None):
        self._bookmark_list.clear()
        # "Selected Files" — a LIVE, synthetic entry, always first, never
        # a real row in bookmark_groups — added 2026-10-01, replacing the
        # removed "Show N Selected Items"/"Deselect All" buttons. Its
        # count tracks the current ticks directly; clicking it just
        # shows the aggregate (see _on_bookmark_item_clicked) — there is
        # nothing to warn about switching TO it, since it can never
        # discard anything (it already IS whatever's currently ticked).
        sel_item = BookmarkItem()
        self._selected_files_item = sel_item
        sel_item.setData(Qt.ItemDataRole.UserRole, _SELECTED_FILES_SENTINEL)
        sel_item.setToolTip(
            "Whatever is currently ticked in the tree or File Browser "
            "table — click to jump back to it from anywhere.")
        self._bookmark_list.addItem(sel_item)
        # A real inline widget (not plain item text) — added 2026-10-01,
        # direct request: a "Deselect" button right next to this row's
        # own count, clearing the live selection without needing the
        # tree/File Browser at all. Two flat QPushButtons rather than a
        # QLabel: a plain label inside setItemWidget() doesn't reliably
        # receive clicks forwarded from the list view (a known Qt
        # itemWidget quirk), so the "Selected Files (N)" half is ALSO a
        # flat button — clicking it calls _rebuild_file_view_from_checked
        # directly, the identical action _on_bookmark_item_clicked's own
        # sentinel branch already provides as a redundant fallback for
        # any click that still reaches the list itself (e.g. a stray
        # margin pixel the widget doesn't cover).
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(4, 1, 4, 1)
        row_layout.setSpacing(4)
        self._selected_files_btn = QPushButton()
        self._selected_files_btn.setFlat(True)
        self._selected_files_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._selected_files_btn.setStyleSheet("text-align: left; font-style: italic;")
        self._selected_files_btn.clicked.connect(self._rebuild_file_view_from_checked)
        row_layout.addWidget(self._selected_files_btn, 1)
        self._selected_files_deselect_btn = QPushButton("Deselect")
        self._selected_files_deselect_btn.setFlat(True)
        self._selected_files_deselect_btn.setToolTip(
            "Untick everything currently selected in the tree or File "
            "Browser table.")
        self._selected_files_deselect_btn.clicked.connect(self._deselect_all_files)
        row_layout.addWidget(self._selected_files_deselect_btn, 0)
        self._bookmark_list.setItemWidget(sel_item, row_widget)
        sel_item.setSizeHint(row_widget.sizeHint())
        self._refresh_selected_files_panel_label()   # counted off the GUI thread
        # The User Media / Web Cache Media counts are the Media Browser's
        # Views dropdown now (_refresh_view_counts); a panel refresh is when
        # they can change (case open, a bookmark, "Not Relevant").
        self._refresh_view_counts()
        for g in groups:
            item = BookmarkItem(f"{g['name']}  ({g['count']:,})")
            item.setData(Qt.ItemDataRole.UserRole, g['id'])
            # A small solid-color swatch icon, added 2026-09-25 — direct
            # request: "make it clear which images are bookmarked... colour
            # for each bookmark[ed group]." Same color this group's own
            # files are outlined with in the Media Browser grid (see
            # MediaGridDelegate.paint's own bookmark-color branch) — one
            # color, shown in both places, never two independently-chosen
            # ones that could drift apart.
            item.setIcon(QIcon(self._bookmark_color_swatch(g.get('color'))))
            if g.get('description'):
                item.setToolTip(g['description'])
            self._bookmark_list.addItem(item)
            self._bm_add_children(item, g, record_counts or {})
        # Fix the list height to exactly fit its rows (up to a cap), then
        # scroll.
        self._bookmark_list.fit_height()        # grows as branches open (BookmarkTree)
        QTimer.singleShot(0, self._fit_bookmark_panel_size)
        # Keep search scope combo in sync with current bookmark groups.
        # Pass the already-loaded groups so it doesn't reopen the results DB.
        if hasattr(self, 'search_scope_combo'):
            self._refresh_search_scope_combo(groups)
        expanded = getattr(self, "_bm_expanded_group_id", None)
        if expanded is not None:
            self._bm_expand_group(expanded)
        # A refresh rebuilds Selected Files visible. Hide it again when
        # the Bookmarks tab is the one on screen.
        if (getattr(self, "center_tabs", None) is not None
                and self.center_tabs.currentIndex() == getattr(self, "_BOOKMARKS_TAB_INDEX", -1)):
            self._bm_file_browser_chrome(False)

    def _show_user_media_folders(self) -> None:
        """The User Media and Web Cache Media views' "Folders…": Preferences ▸
        Media & Views, which says what each view shows, where it looks and
        what it leaves out (the small "User Media Folders" dialog until
        2026-12-12)."""
        self._open_preferences(start_tab=PreferencesDialog.TAB_MEDIA)

    def _refresh_view_counts(self) -> None:
        """Count the built-in views for the Media Browser's Views dropdown,
        off the GUI thread: User Media (N · M to review) and Web Cache Media
        (N · M to review), the same numbers the Bookmarks panel rows showed."""
        if not self._case_dir:
            return
        self._user_media_paths_async(self._apply_user_media_count, 'panel')
        n_wc = len(getattr(self, '_cache_media_children', None) or ())
        if not n_wc:
            self._set_view_count_label(file_browser_presets.WEB_CACHE_VIEW,
                                       "Web Cache Media  (none on this case)")
            return

        def wc_counted(left, n=n_wc):
            self._set_view_count_label(file_browser_presets.WEB_CACHE_VIEW,
                                       f"Web Cache Media  ({n:,} · {left:,} to review)")
        # "to review" reads the seen marks and checks the ignore list for
        # every cache file: off the window (2026-12-05)
        off_window.run('web cache media count',
                       lambda: len(self._web_cache_media_paths()), done=wc_counted,
                       still_valid=lambda c=self._case_dir: self._case_dir == c)

    def _apply_user_media_count(self, user_media: list) -> None:
        """The User Media count once _user_media_paths_async has built the
        list off the GUI thread. Two values while "Hide Duplicates" is on —
        added 2026-10-17, direct request: "make it that user media is
        altered by the hide duplicates... that it show the two values."
        N = files choosing the view selects; M = thumbnails left to review
        once duplicates collapse (the same collapse the grid uses), counted
        off the window: it walks every User Media file (2026-12-05)."""
        n_user_media = len(user_media)
        dup_files = getattr(self, '_duplicate_files', {}) or {}
        if getattr(self, '_media_hide_duplicates', False) and dup_files:
            import media_viewer
            off_window.run('user media count',
                           lambda: len(media_viewer._collapse_duplicates(user_media, dup_files)),
                           done=lambda m: self._show_user_media_count(n_user_media, m),
                           still_valid=lambda c=self._case_dir: self._case_dir == c)
            return
        off_window.cancel('user media count')
        self._show_user_media_count(n_user_media, n_user_media)

    def _show_user_media_count(self, n_user_media: int, n_to_review: int) -> None:
        self._set_view_count_label(
            file_browser_presets.USER_MEDIA_VIEW,
            f"User Media  ({n_user_media:,} · {n_to_review:,} to review)"
            if n_to_review != n_user_media else f"User Media  ({n_user_media:,})")

    def _bookmark_color_swatch(self, color: str | None) -> QPixmap:
        """A small solid-color square QPixmap for a bookmark group's own
        list-panel icon (added 2026-09-25) — falls back to the palette's
        own first color for a group saved before this feature existed
        (color is None/empty in that case, same as load_bookmark_groups'
        own fallback)."""
        pix = QPixmap(12, 12)
        pix.fill(QColor(color or BOOKMARK_COLOR_PALETTE[0]))
        return pix

    def _fit_bookmark_panel_size(self):
        """Shrink the left splitter's bookmark panel to exactly fit its content."""
        total_h = self.left_splitter.height()
        if total_h <= 0 or getattr(self, '_bm_panel_user_sized', False):
            return
        panel_h = self._bookmark_panel.sizeHint().height()
        self.left_splitter.setSizes([max(50, total_h - panel_h), panel_h])

    def _on_bookmark_item_clicked(self, index):
        item = self._bookmark_list.itemFromIndex(index)
        group_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if isinstance(group_id, tuple):          # a branch: Searches / Artifacts / a report / Files
            self._bm_clicked(group_id)
            return
        if group_id == _SELECTED_FILES_SENTINEL:
            # Just show the aggregate — it's already whatever's ticked,
            # so there's nothing to replace/warn about (unlike clicking
            # a real, different group). Clears the tracked "highlighted
            # group" state (not just its visual highlight, which this
            # click already moves via the list's own normal selection
            # behavior) so a LATER tick change doesn't evaluate against
            # a group that isn't even displayed any more.
            self._active_bookmark_group_id = None
            self._active_bookmark_group_paths = set()
            self._bookmark_media_hold = False
            self._bookmark_media_paths = []
            self._rebuild_file_view_from_checked()
            return
        if group_id is not None:
            # a group: the Bookmarks tab, every bookmark in the group
            self._bm_activate_group(int(group_id))

    def _show_bookmark_panel_menu(self, point):
        item = self._bookmark_list.itemAt(point)
        if item is not None and isinstance(item.data(Qt.ItemDataRole.UserRole), tuple):
            branch = QMenu(self)
            self._bm_branch_menu(branch, item.data(Qt.ItemDataRole.UserRole))
            if branch.actions():
                branch.exec(self._bookmark_list.viewport().mapToGlobal(point))
            return
        menu = QMenu(self)
        new_act = QAction("New Group…", self)
        new_act.triggered.connect(partial(self._new_bookmark_group_dialog, []))
        menu.addAction(new_act)
        if item is not None:
            group_id = item.data(Qt.ItemDataRole.UserRole)
            # Neither synthetic row ("Selected Files", "User Media")
            # has a color/deletion concept of its own — only real,
            # saved groups get these.
            if group_id != _SELECTED_FILES_SENTINEL:
                menu.addSeparator()
                tab_act = QAction("Show all bookmarks", self)
                tab_act.triggered.connect(partial(self._bm_show_summary, group_id))
                menu.addAction(tab_act)
                color_act = QAction("Change Color…", self)
                color_act.triggered.connect(partial(self._change_bookmark_group_color, group_id))
                menu.addAction(color_act)
                del_act = QAction(f"Delete '{item.text().split('  (')[0]}'", self)
                del_act.triggered.connect(partial(self._delete_bookmark_group, group_id))
                menu.addAction(del_act)
        menu.exec(self._bookmark_list.viewport().mapToGlobal(point))

    def _run_media_review_action(self, action: str) -> None:
        """Preferences ▸ Media Browser ▸ This case (moved there 2026-12-12
        from the User Media bookmark row's right-click menu, owner: "these
        can go in the case setting dialog"). 'seen': the User Media files
        marked "Not Relevant"; 'ignored': those the ignore list leaves out
        (both a review grid that selects nothing); 'reset': un-mark every
        "Not Relevant" file of the case."""
        if action == 'reset':
            self._reset_not_relevant_marks()
            return
        self.center_tabs.setCurrentIndex(1)
        if action == 'seen':
            self._show_user_media_seen_files()
        elif action == 'ignored':
            self._show_user_media_ignored_files()

    def _selection_at_risk(self) -> bool:
        """True when there's a live, tick-based selection that a
        bookmark-group switch would silently discard — added 2026-10-01,
        replacing the former dedicated "Select Bookmarked Files"
        right-click action and its own one-off "replace?" dialog with a
        single standing rule applied to every bookmark-group click.
        Empty is never "at risk" regardless of the dirty flag (Deselect
        All, or a case that was never touched, has nothing to lose) —
        see _refresh_file_checked_paths' own mark_dirty parameter for
        where the flag gets set/cleared."""
        return self._selection_dirty and bool(self._checked_folders or self._checked_files)

    def _warn_before_losing_selection(self) -> str:
        """Shown right before a bookmark-group click would replace an
        at-risk live selection — three real choices, per direct
        instruction: 'cancel' (stay as-is), 'save' (persist the current
        ticks under a new, permanent, user-named group first, THEN
        proceed), or 'discard' (proceed, losing the current ticks)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Replace Current Selection?")
        box.setText(
            "You have files/folders ticked that haven't been saved as "
            "their own bookmark group.\n\n"
            "Switching to a different bookmark group will replace them.")
        cancel_btn  = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        save_btn    = box.addButton("Save as New Group…", QMessageBox.ButtonRole.ActionRole)
        discard_btn = box.addButton("Continue Without Saving", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_btn:
            return 'save'
        if clicked is discard_btn:
            return 'discard'
        return 'cancel'

    def _get_paths_for_current_selection(self) -> list[tuple[str, str]]:
        """[(ui_path, display_name)] for the current tick-based
        selection (_checked_folders | _checked_files) — same flatten-to-
        files-at-this-moment convention _get_paths_for_bookmark already
        uses for an ordinary right-click bookmark. Deliberately a plain
        snapshot, not a dynamic folder reference: the archive itself is
        static, so nothing about a checked folder's real content can
        ever change from this point on — only CONTENT DISCOVERED LATER
        (a nested archive extracted, the embedded-media sweep run, a
        LevelDB folder decoded) could add more, and that's handled by
        _auto_tick_new_tree_entries keeping _checked_folders/_checked_files
        themselves accurate as it happens, not by this snapshot being
        dynamic."""
        result: list[tuple[str, str]] = []
        seen: set[str] = set()
        for folder in self._checked_folders:
            for child in self._collect_files_recursive(folder):
                if child not in seen:
                    seen.add(child)
                    result.append((child, child.rsplit('/', 1)[-1]))
        for path in self._checked_files:
            if path not in seen:
                seen.add(path)
                result.append((path, path.rsplit('/', 1)[-1]))
        return result

    def _save_current_selection_as_new_group(self) -> bool:
        """The 'Save as New Group…' branch of _warn_before_losing_selection
        — names and persists the CURRENT tick-based selection as a
        brand-new, permanent bookmark group (never overwriting anything),
        reusing the exact same dialog shape _new_bookmark_group_dialog
        already has, but blocking and returning whether it actually
        saved (so the caller knows whether to proceed with the switch or
        not — _new_bookmark_group_dialog itself is fire-and-forget, built
        for a QAction callback, not for this)."""
        paths = self._get_paths_for_current_selection()
        if not paths:
            self.status_bar.showMessage("Nothing selected to save.")
            return False
        dlg = QDialog(self)
        dlg.setWindowTitle("Save Selection as New Bookmark Group")
        dlg.setModal(True)
        dlg.setMinimumWidth(400)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel(f"Saving the current selection ({len(paths):,} "
                                f"file{'s' if len(paths) != 1 else ''}) as a new group."))
        layout.addWidget(QLabel("Group name (required):"))
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("e.g. Suspect documents")
        layout.addWidget(name_edit)
        layout.addWidget(QLabel("Description (optional):"))
        desc_edit = QTextEdit()
        desc_edit.setFixedHeight(60)
        desc_edit.setPlaceholderText("Purpose or notes about this group…")
        layout.addWidget(desc_edit)
        err_label = error_label()
        layout.addWidget(err_label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        ok_btn = QPushButton("Save")
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        def _try_save():
            name = name_edit.text().strip()
            if not name:
                err_label.setText("Name cannot be blank.")
                return
            desc = desc_edit.toPlainText().strip()
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    group_id = save_bookmark_group(db, name, desc)
                    save_bookmark_entries(db, group_id, paths)
            except Exception as e:
                err_label.setText(str(e))
                return
            dlg.accept()
            self.status_bar.showMessage(
                f"Saved '{name}' with {len(paths):,} "
                f"file{'s' if len(paths) != 1 else ''}", 4000)
            self._refresh_bookmark_panel()
            self._refresh_media_bookmark_badges()
            self._refresh_file_bookmark_colors()

        ok_btn.clicked.connect(_try_save)
        return dlg.exec() == QDialog.DialogCode.Accepted

    def _replace_selection_from_bookmark_entries(self, entries: list) -> None:
        """Replaces the WHOLE tick-based selection (_checked_folders /
        _checked_files) with a bookmark group's own entries — the
        selection-side half of every bookmark-group click, added
        2026-10-01 (folded in from the former dedicated "Select
        Bookmarked Files" right-click action, now just part of an
        ordinary click). Leaves 'Selected only' mode/the current center
        tab untouched — only _show_bookmark_group's own caller decides
        what to show; this method is purely about what ends up ticked.
        Marks the result as freshly loaded from a saved source
        (_selection_dirty = False) — _selection_at_risk() only fires once
        something changes AFTER this point.

        A real race was found and fixed here before this shipped:
        _tick_single_path's own per-path setCheckState(...) fires
        the tree's ordinary itemChanged signal, whose handler
        (on_tree_item_changed) schedules an ASYNC QTimer.singleShot(0,
        self._deferred_rebuild) exactly as a genuine user click would —
        and _deferred_rebuild's own call to _refresh_file_checked_paths()
        defaults mark_dirty=True. That queued callback fires moments
        AFTER this method returns and has already set
        self._selection_dirty = False, silently flipping it back to
        True — making a freshly-loaded group look "dirty" for no reason
        a moment later. blockSignals suppresses only the SIGNAL, never
        the underlying checkbox state itself (still set correctly by
        setCheckState regardless), so the tree renders identically
        either way — it just stops this one bulk-replace from being
        mistaken for an ordinary interactive tick.

        FIXED 2026-10-03, direct report comparing "User Media" against
        a real bookmark group and expecting the same "Selected Files"
        value: this used to call _tick_items_by_path(scope), where
        scope (_bookmark_scope_folders) is every entry's own
        CONTAINING folder — meaning a group bookmarking, say, 3 of a
        folder's 10 files marked that WHOLE folder fully checked
        (_checked_folders), so "Selected Files" silently counted all
        10, not just the 3 actually bookmarked. _bookmark_scope_folders
        was built for "Selected Only" tree-branch NAVIGATION only (per
        its own docstring — "show exactly where those files are"),
        never meant as "mark these folders as part of the selection,"
        but _tick_items_by_path is a dual-purpose function (tree-sync
        AND selection-membership at once) and this caller conflated
        the two. Fixed by only marking LITERAL folder entries as fully
        checked (a real, if now rare, case — old bookmark groups saved
        before "you cannot bookmark a folder per se" shipped can still
        have one) — a plain FILE entry's own containing folder is
        never marked fully checked just to materialize/sync the tree;
        _compute_selected_only_scope (below) already derives the
        correct "Selected Only" branch structure directly from
        _checked_files, with no separate over-inclusive folder-marking
        step needed to make that work."""
        folder_paths = {e['ui_path'] for e in entries if e['ui_path'] in self.folder_map}
        file_paths = {e['ui_path'] for e in entries
                      if e['ui_path'] not in self.folder_map}
        self._deselect_all_files()
        self.tree_model.blockSignals(True)
        try:
            self._checked_folders.update(folder_paths)
            for p in folder_paths:
                self._tick_single_path(p)
        finally:
            self.tree_model.blockSignals(False)
        self._checked_files.update(file_paths)
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths(mark_dirty=False)
        self._selection_dirty = False

    def _auto_tick_new_tree_entries(self, parent_path: str, new_children: list) -> None:
        """If parent_path is already part of the live tick-based
        selection, tick every one of its newly-discovered children too
        — added 2026-10-01. Called right after folder_map[parent_path]
        is first populated/replaced by nested-archive extraction, the
        embedded-media sweep, or a LevelDB/IndexedDB folder decode — the
        only places real content can appear under an already-ticked
        folder mid-session, since the archive itself never changes (see
        _get_paths_for_current_selection's own docstring on why a plain
        snapshot is otherwise sufficient for persistence).

        A folder ticked via _checked_folders already shows its new
        children for free at RENDER time — _rebuild_file_view_from_checked
        reads folder_map live, so nothing here is needed for the
        aggregate view to pick them up. This exists for the two things
        that DON'T fall out of that automatically: the new child's own
        checkbox reading correctly once browsed into directly, and a
        later "Save as New Group" snapshot (_get_paths_for_current_selection)
        actually including it. A cheap no-op the vast majority of the
        time — called at ordinary case-load injection time too, when
        nothing is ticked yet at all.

        Recurses into a newly-added child that's itself a folder (a
        nested archive's own subfolder structure) rather than assuming
        every new child is a leaf file — _is_folder_path is the same
        check this project's own folder/file classification already
        uses everywhere else."""
        if parent_path not in self._checked_folders:
            return
        changed = False
        for child in new_children:
            if self._is_folder_path(child):
                if child not in self._checked_folders:
                    self._checked_folders.add(child)
                    changed = True
                item = self._find_tree_item(child)
                if item is not None and item.isCheckable():
                    item.setCheckState(Qt.CheckState.Checked)
            elif child not in self._checked_files:
                self._checked_files.add(child)
                changed = True
        if changed:
            self._selected_only_scope = self._compute_selected_only_scope()
            self._sync_selected_only_after_scope_change()
            self._refresh_file_checked_paths()

    def _select_user_media_files_and_folders(self, files: set) -> None:
        """Ticks each individual "User Media" file — added 2026-09-27,
        direct follow-up: "the folder[s] that are selected should all
        be ticked and if there are individual file[s] excluded it
        should not be selected[;] this mean[s] in the file browser all
        the same files will be selected and the selected folder tree
        will show the selected folders."

        FIXED 2026-10-03, direct report comparing this against a real
        bookmark group's own behaviour: "I want the user media group
        to behave like other bookmark group[,] that it is the files
        that are recorded in the group... my expectation is that they
        will be the same value [as Selected Files]." The original
        version (see git history) ALSO marked every matched file's own
        CONTAINING FOLDER as fully checked (_checked_folders) — the
        exact same root-cause bug just fixed in
        _replace_selection_from_bookmark_entries (see that method's
        own docstring): marking a folder fully checked means EVERY
        file in it counts as selected, not just the ones this filter
        actually matched, so "Selected Files (N)" included every
        OTHER (non-media) file sharing a folder with a matched one —
        confirmed as the real source of the reported value mismatch,
        not a separate bug.

        Now ticks ONLY the literal matched files — no folder is ever
        marked fully checked here, matching a real bookmark group's
        own corrected behaviour exactly, so the two now agree. Needs
        no explicit tree walk/materialization step at all (unlike a
        folder, a file is never itself a tree node to sync) —
        _refresh_file_checked_paths' own _recompute_partial_folders +
        _refresh_tree_check_states already correctly half-tick
        whichever ancestor folders happen to be materialized, and
        _compute_selected_only_scope already derives the right
        "Selected Only" branch structure straight from _checked_files,
        with no separate folder-marking step needed to make either of
        those work. Cheaper than the original version too — no tree
        walk of any kind, where before there was at least an
        opportunistic _find_tree_item pass per folder."""
        if not self._checked_files and isinstance(files, selection_state.FileSelection):
            self._checked_files = files       # made off the window, folders counted
        else:
            self._checked_files.update(files)
        self.tree_view.viewport().update()
        self._rebuild_file_view_from_checked()
        self._refresh_file_checked_paths()
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()

    def _change_bookmark_group_color(self, group_id: int) -> None:
        """"Change Color…" — added 2026-09-25, the examiner-triggered
        override for a group's own auto-assigned palette color (see
        save_bookmark_group's own docstring). Refreshes both the
        bookmark panel's own swatch icons AND, if a bookmarked file from
        this group happens to be showing right now, the Media Browser's
        own outline color for it — one color, two displays, kept in sync
        rather than needing the examiner to reload anything by hand."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                groups = load_bookmark_groups(db)
        except Exception:
            groups = []
        group = next((g for g in groups if g['id'] == group_id), None)
        initial = QColor(group['color']) if group and group.get('color') else QColor(BOOKMARK_COLOR_PALETTE[0])
        color = QColorDialog.getColor(initial, self, "Bookmark Group Color")
        if not color.isValid():
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                update_bookmark_group_color(db, group_id, color.name())
        except Exception as e:
            QMessageBox.warning(self, "Bookmark Error", str(e))
            return
        self._refresh_bookmark_panel()
        self._refresh_media_bookmark_badges()
        self._refresh_file_bookmark_colors()

    def _delete_bookmark_group(self, group_id: int):
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                delete_bookmark_group(db, group_id)
        except Exception as e:
            QMessageBox.warning(self, "Bookmark Error", str(e))
            return
        self._refresh_bookmark_panel()
        self._refresh_media_bookmark_badges()
        self._refresh_file_bookmark_colors()

    def _show_bookmark_group(self, group_id: int):
        """Populate the file browser with entries from a bookmark group,
        AND adopt them as the live tick-based selection — redesigned
        2026-10-01, unifying what used to be two separate gestures (this
        plain click, view-only; and the now-removed right-click "Select
        Bookmarked Files", selection-only) into one: every bookmark-
        group click is now always "this is what I'm looking at AND
        what's ticked," per direct instruction ("i want to change it
        that you do not right click to select file[s;] that this is
        always the behaviour"). Guarded by _selection_at_risk() —
        clicking a DIFFERENT group while there's a live, unsaved
        selection offers Cancel / Save as New Group / Continue Without
        Saving before replacing anything, so a working selection is
        never silently discarded (see _warn_before_losing_selection's
        own docstring for exactly when this fires).

        An EMPTY group (no entries — e.g. just created via "New
        Group…", or every entry since removed) is a complete no-op —
        added 2026-10-01, direct instruction: "if the bookmark groups
        have no content then nothing should happen[,] i.e. do not
        uncheck the selected file[s] or open the dialog." Checked
        BEFORE the at-risk warning (never shown for an empty group —
        there's nothing to replace the current selection WITH) and
        before touching _checked_folders/_checked_files or the File
        Browser view at all — a status-bar message is the only visible
        effect, so a stray click doesn't silently wipe a real working
        selection down to nothing for no reason."""
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                entries = load_bookmark_entries(db, group_id)
                groups  = load_bookmark_groups(db)
        except Exception:
            return
        if not entries:
            group = next((g for g in groups if g['id'] == group_id), None)
            name = group['name'] if group else 'This group'
            self.status_bar.showMessage(f"'{name}' has no bookmarked files.", 4000)
            return

        if self._selection_at_risk():
            choice = self._warn_before_losing_selection()
            if choice == 'cancel':
                return
            if choice == 'save' and not self._save_current_selection_as_new_group():
                return  # the save dialog itself was cancelled
        # Set AFTER replacing the selection, not before — confirmed by a
        # real failure while this shipped: _replace_selection_from_
        # bookmark_entries calls _deselect_all_files() FIRST internally
        # (to clear whatever was ticked before), which itself calls
        # _refresh_file_checked_paths() while _checked_folders/_checked_
        # files are still empty — setting these two attributes any
        # earlier made that intermediate empty-selection moment look
        # like "the group's own files are no longer present," clearing
        # the highlight this exact click was trying to set, before the
        # entries even got ticked. See this attribute's own docstring
        # (__init__) for the full feature.
        self._replace_selection_from_bookmark_entries(entries)
        self._leave_view()                     # a group's files replace the view's
        self._active_bookmark_group_id = group_id
        self._active_bookmark_group_paths = {e['ui_path'] for e in entries}
        # "Only Show Selected" defaults OFF for an ordinary group (see
        # that checkbox's own docstring) — reset on every real group
        # click so it doesn't silently carry over a forced-on state left
        # by a PREVIOUS "User Media" view.
        if getattr(self, '_selected_only_filter_chk', None) is not None:
            self._selected_only_filter_chk.setChecked(False)

        group = next((g for g in groups if g['id'] == group_id), None)
        group_name = group['name'] if group else 'Bookmarks'

        headers = self.file_headers + ['Bookmarked']
        new_model = FileTableModel(headers)
        self._update_filter_columns(headers)
        self.filter_input.clear()
        self.proxy_model.set_filter("", -1)

        batch = []
        for entry in entries:
            ui_path = entry['ui_path']
            meta = self.full_metadata.get(ui_path, {})
            name = (meta.get('_display_name')
                    or entry.get('display_name')
                    or ui_path.rsplit('/', 1)[-1])
            is_folder = ui_path in self.folder_map
            file_type, grey_row, skip = self._classify_entry(ui_path, name, is_folder)
            if skip:
                continue
            fc = self._count_files_recursive(ui_path) if is_folder else -1
            cols = self._build_entry_cols(ui_path, name, meta, is_folder, file_type, fc)
            # Bookmarked timestamp — tool provenance (when the examiner
            # bookmarked this), shown local per _format_tool_ts_local.
            cols.append(_format_tool_ts_local(entry.get('bookmarked_at', '')))
            batch.append((cols, ui_path, fc, is_folder and not grey_row,
                          grey_row, ui_path in self._nested_archive_map
                          or ui_path in self._leveldb_folder_map))

        new_model.append_rows_batch(batch)
        self._view_path = f"{_BM_GROUP_PREFIX}{group_id}"
        self._view_is_recursive = False
        self._view_folder_recursive = False
        self._set_file_model(new_model)
        # the tick rebuild this click started (and that the model swap just
        # cancelled) left "0 items  (listing…)" above the table
        self.table_status_label.setText(f"{len(batch):,} items")
        n = len(entries)
        self.status_bar.showMessage(
            f"Bookmarks: {group_name}  —  {n:,} entr{'y' if n == 1 else 'ies'}")

        # Refresh the Media tab if it's currently visible — added
        # 2026-09-25, direct request: "when the bookmark is selected and
        # you are in media browser if any of the bookmark file[s] they
        # should show here." Same "refresh media tab if it's currently
        # visible" convention on_folder_selected already uses for an
        # ordinary folder click.
        if self.center_tabs.currentIndex() == 1:
            self._load_media_from_file_model()

        # NOTE: a bookmark click still deliberately does NOT touch
        # "Selected only" mode — added 2026-09-26, then REMOVED the same
        # day per direct follow-up: "when the bookmarks are left click it
        # should not check to selected only." That part of the design is
        # UNCHANGED by the 2026-10-01 unification above: this method now
        # also ticks the group's own folders/files (see
        # _replace_selection_from_bookmark_entries), but switching the
        # tree to "Selected only" is still left to the examiner's own
        # manual checkbox, never a side effect of a click.

    def _is_folder_path(self, ui_path: str) -> bool:
        """True if ui_path is a folder (real or empty directory entry)."""
        return ui_path in self.folder_map or self._is_empty_folder_entry(ui_path)

    def _collect_files_recursive(self, folder_path: str) -> list[str]:
        """Return all file paths under folder_path, depth-first, excluding folders."""
        files: list[str] = []
        seen: set[str] = {folder_path}   # also prevents folder_path itself appearing in output
        stack = [folder_path]
        while stack:
            current = stack.pop()
            for child in self.folder_map.get(current, []):
                if child in seen:
                    continue
                seen.add(child)
                if self._is_folder_path(child):
                    stack.append(child)
                else:
                    files.append(child)
        return files

    def _get_paths_for_bookmark(self) -> list[tuple[str, str]]:
        """Return [(ui_path, display_name)] for the current file-browser
        selection. A folder row is never bookmarked AS a folder — its
        own content is, resolved via _resolve_bookmark_file_paths (one
        shared "just this folder" vs. "include subfolders too" choice
        for every selected folder at once, not one dialog per folder;
        see that method's own docstring). Cancelling that choice aborts
        the WHOLE selection, not just the folder rows within it — a
        partial result (the plain files from this selection, silently
        missing whatever the folders would have contributed) could
        easily be mistaken for everything that was asked for.
        """
        result: list[tuple[str, str]] = []
        seen: set[str] = set()
        plain_files: list[str] = []
        folder_paths: set[str] = set()
        for idx in self.file_view.selectionModel().selectedRows():
            src = self.proxy_model.mapToSource(idx)
            ui_path = self.file_model.index(src.row(), 0).data(Qt.ItemDataRole.UserRole)
            if not ui_path or ui_path in seen:
                continue
            seen.add(ui_path)
            if ui_path in self.folder_map:
                folder_paths.add(ui_path)
            else:
                plain_files.append(ui_path)
        if folder_paths:
            resolved = self._resolve_bookmark_file_paths(folder_paths)
            if resolved is None:
                return []
        else:
            resolved = []
        seen2: set[str] = set()
        for ui_path in plain_files + resolved:
            if ui_path not in seen2:
                seen2.add(ui_path)
                result.append((ui_path, ui_path.rsplit('/', 1)[-1]))
        return result

    def _bookmark_submenu(self, menu: 'QMenu', paths, as_submenu: bool = True) -> None:
        """Append bookmark actions (existing groups + "New Group…") to
        *menu*.

        *paths* is either a list of (ui_path, display_name) pairs or a
        zero-arg callable returning one — the callable form defers an
        expensive recursive collection until an action is actually clicked.

        *as_submenu* (default True) nests the items under a "Bookmarks"
        submenu, the shape every right-click context menu here already
        uses. Pass False to add the SAME items directly onto *menu*
        instead — added 2026-09-24 for `_show_bookmark_menu_for_paths`'s
        own standalone popup (the Ctrl+B keyboard-shortcut path, and the
        Media Browser's own right-click menu), where the whole popup IS
        already about bookmarking and a nested "Bookmarks ▶" label on it
        would just be a redundant extra click — reusing this one method
        either way, so there's exactly one implementation of "what
        happens when you pick a bookmark target."
        """
        if not self._case_dir or (not callable(paths) and not paths):
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                groups = load_bookmark_groups(db)
        except Exception:
            groups = []
        target = menu.addMenu("Bookmarks") if as_submenu else menu
        for g in groups:
            act = QAction(f"{g['name']}  ({g['count']:,})", self)
            act.triggered.connect(partial(self._add_to_bookmark_group, paths, g['id']))
            target.addAction(act)
        if groups:
            target.addSeparator()
        new_act = QAction("New Group…", self)
        new_act.triggered.connect(partial(self._new_bookmark_group_dialog, paths))
        target.addAction(new_act)

    def _show_bookmark_menu_for_paths(self, paths) -> None:
        """Pops a small standalone menu (existing groups + "New Group…")
        at the current cursor position for *paths* — the Ctrl+B keyboard-
        shortcut's own equivalent of the right-click "Bookmarks"
        submenu, added 2026-09-24, direct request: "keyboard shortcuts
        that can be used to bookmark a selection of files." Resolves a
        lazy callable itself (rather than passing it straight through to
        `_bookmark_submenu`) purely so an empty selection can show an
        honest status-bar message instead of silently popping an empty
        menu."""
        if not self._case_dir:
            return
        resolved = paths() if callable(paths) else paths
        if not resolved:
            self.status_bar.showMessage("No files selected to bookmark.", 3000)
            return
        menu = QMenu(self)
        self._bookmark_submenu(menu, resolved, as_submenu=False)
        menu.exec(QCursor.pos())

    def _on_bookmark_shortcut(self) -> None:
        """Ctrl+B — bookmark the current selection in whichever of File
        Browser / Media Browser is currently the active center tab.
        Added 2026-09-24, direct request: "this should work in file
        browser and media browser." Quietly does nothing on any other
        tab (Keyword Search/Artifact Viewer results aren't "a file
        selection" in the same sense, and were never part of this
        request)."""
        idx = self.center_tabs.currentIndex()
        if idx == 0:
            paths = self._get_paths_for_bookmark()
        elif idx == 1:
            paths = self._get_media_paths_for_bookmark()
        else:
            return
        self._show_bookmark_menu_for_paths(paths)

    def _add_to_bookmark_group(self, paths, group_id: int):
        """Save *paths* (list or lazy callable) into an existing bookmark group.

        A callable can resolve to [] after the examiner cancels the
        "just this folder / include subfolders" dialog
        (_resolve_bookmark_file_paths) — reported as a plain
        cancellation, not "added 0 files to the group.\""""
        if not self._case_dir:
            return
        if callable(paths):
            paths = paths()
            if not paths:
                self.status_bar.showMessage("Bookmarking cancelled.", 3000)
                return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                save_bookmark_entries(db, group_id, paths)
                groups = load_bookmark_groups(db)
        except Exception as e:
            QMessageBox.warning(self, "Bookmark Error", str(e))
            return
        group = next((g for g in groups if g['id'] == group_id), None)
        name = group['name'] if group else ''
        n = len(paths)
        self.status_bar.showMessage(
            f"Added {n:,} file{'s' if n != 1 else ''} to '{name}'", 4000)
        self._refresh_bookmark_panel()
        self._refresh_media_bookmark_badges()
        self._refresh_file_bookmark_colors()

    def _new_bookmark_group_dialog(self, paths):
        """Show a dialog to name and describe a new bookmark group, then
        save. Same cancellation handling as _add_to_bookmark_group — a
        callable resolving to [] (the folder-choice dialog was
        cancelled) skips straight to a plain status message instead of
        showing a confusing "0 files" naming dialog."""
        if callable(paths):
            paths = paths()
            if not paths:
                self.status_bar.showMessage("Bookmarking cancelled.", 3000)
                return
        dlg = QDialog(self)
        dlg.setWindowTitle("New Bookmark Group")
        dlg.setModal(True)
        dlg.setMinimumWidth(400)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel(f"Creating bookmark group for {len(paths):,} "
                                f"file{'s' if len(paths) != 1 else ''}."))
        layout.addWidget(QLabel("Group name (required):"))
        name_edit = QLineEdit()
        name_edit.setPlaceholderText("e.g. Suspect documents")
        layout.addWidget(name_edit)
        layout.addWidget(QLabel("Description (optional):"))
        desc_edit = QTextEdit()
        desc_edit.setFixedHeight(60)
        desc_edit.setPlaceholderText("Purpose or notes about this group…")
        layout.addWidget(desc_edit)
        err_label = error_label()
        layout.addWidget(err_label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        ok_btn = QPushButton("Create && Add")
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        def _try_create():
            name = name_edit.text().strip()
            if not name:
                err_label.setText("Name cannot be blank.")
                return
            desc = desc_edit.toPlainText().strip()
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    group_id = save_bookmark_group(db, name, desc)
                    save_bookmark_entries(db, group_id, paths)
            except Exception as e:
                err_label.setText(str(e))
                return
            dlg.accept()
            n = len(paths)
            self.status_bar.showMessage(
                f"Created '{name}' with {n:,} file{'s' if n != 1 else ''}", 4000)
            self._refresh_bookmark_panel()
            self._refresh_media_bookmark_badges()
            self._refresh_file_bookmark_colors()

        ok_btn.clicked.connect(_try_create)
        dlg.exec()

    # ── End bookmarks ──────────────────────────────────────────────────────────

    def _load_file_bookmark_colors(self) -> dict:
        if not self._case_dir:
            return {}
        try:
            with closing(_open_results_db(self._case_dir)) as conn:
                return load_bookmark_colors_multi(conn)
        except Exception:
            return {}

    def _refresh_file_bookmark_colors(self) -> None:
        """Re-reads bookmark state and updates the CURRENTLY-displayed
        file table's own Name-column background tints — added 2026-09-26,
        called from every bookmark add/delete/color-change alongside the
        Media Browser's own _refresh_media_bookmark_badges, so the File
        Browser reflects it immediately without needing to leave and
        re-enter the folder (which would also needlessly reset scroll
        position / any active filter)."""
        if hasattr(self, '_art_refresh_bookmarks'):
            self._art_refresh_bookmarks()       # the open report's tint and Bookmarks column
        if not hasattr(self, 'file_model'):
            return
        self.file_model._bookmark_colors = self._load_file_bookmark_colors()
        self.file_view.viewport().update()

    def _collect_bookmark_paths(self, folder_path: str) -> list:
        """Return [(ui_path, display_name)] for folder_path's own
        content — never the folder itself. See
        _resolve_bookmark_file_paths' own docstring for the "just this
        folder" vs. "include subfolders too" choice this asks about
        when folder_path has a subfolder of its own."""
        files = self._resolve_bookmark_file_paths({folder_path})
        if files is None:
            return []
        return [(p, p.rsplit('/', 1)[-1]) for p in files]

    def _resolve_bookmark_file_paths(self, folder_paths: set) -> list[str] | None:
        """Resolves which real FILES a set of about-to-be-bookmarked
        FOLDERS actually means — added 2026-10-03, direct request: "we
        [should not] bookmark a folder per[]se[.] if you bookmark a
        folder you are in fact bookmarking its content[;] so if the
        folder has sub-folder[s] a dialog should appear ask[ing] the
        user do they want to only bookmark the files in the current
        folder or do they want to bookmark [files] in sub folders[.]"
        This is the ONE place every real "bookmark a folder" pathway in
        the codebase now routes through (the tree's right-click
        "Bookmarks" submenu via _collect_bookmark_paths, and the File
        Browser table's own multi-row selection via
        _get_paths_for_bookmark) — a bookmark_entries row is NEVER a
        literal folder ui_path either way, only ever real files, same
        as this project's pre-existing convention; what changed is
        only whether "this folder's content" means its own direct
        files or everything recursively, which used to be silently
        always-recursive with no choice offered.

        A LEAF folder (no subfolder of its own — _folder_has_subfolders
        is False) has nothing genuinely ambiguous to ask about: "just
        this folder" and "include subfolders" resolve to the exact
        same real file set, so no dialog is shown for a batch where
        every folder is a leaf — identical to this feature's own
        pre-existing always-recursive behavior for that case. The
        dialog, when shown, asks ONCE for the WHOLE batch (never once
        per folder) and applies that single answer uniformly — picking
        "Bookmarks" on a multi-row selection with several folders at
        once is one real action, not several independent ones.

        Returns None on Cancel — callers must treat that as "abort the
        whole bookmark action," never as "bookmark zero files," since
        silently bookmarking a PARTIAL subset the examiner didn't
        actually confirm would misrepresent what they asked for."""
        needs_choice = any(self._folder_has_subfolders(p) for p in folder_paths)
        recursive = True
        if needs_choice:
            box = QMessageBox(self)
            box.setWindowTitle("Bookmark Folder Contents")
            box.setText(
                "Bookmarking a folder bookmarks its FILES, not the "
                "folder itself. At least one of the selected folder(s) "
                "has its own subfolder(s) — include files in those "
                "subfolders too, or just the files directly in the "
                "selected folder(s)?")
            recurse_btn = box.addButton("Include Subfolders", QMessageBox.ButtonRole.YesRole)
            direct_btn = box.addButton("Just This Folder", QMessageBox.ButtonRole.NoRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(recurse_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is recurse_btn:
                recursive = True
            elif clicked is direct_btn:
                recursive = False
            else:
                return None
        result: list[str] = []
        seen: set[str] = set()
        for folder in folder_paths:
            files = (self._collect_files_recursive(folder) if recursive
                     else self._collect_direct_files(folder))
            for f in files:
                if f not in seen:
                    seen.add(f)
                    result.append(f)
        return result

    def _refresh_active_bookmark_group_highlight(self) -> None:
        """Un-highlights the bookmark panel's currently-selected GROUP
        row the moment none of that group's own files are part of the
        live tick-based selection any more — direct report, 2026-10-08:
        clicking a group, then changing the selection some OTHER way
        (clicking "User Media", the "Deselect" button, or unticking via
        the folder tree) left the group still looking selected even
        though the displayed/ticked files no longer had anything to do
        with it. Runs on every _refresh_file_checked_paths call (the
        shared choke point every one of those mechanisms already funnels
        through), so it's checked regardless of which one changed the
        selection.

        Retains the highlight as long as AT LEAST ONE of the group's own
        files/folders is still part of the selection (directly ticked,
        or covered by a fully-ticked ancestor folder) — a partial
        overlap still counts as "this group, modified," not "a
        different selection entirely." Only clears when the overlap
        drops to zero. Deliberately does not ever RE-highlight a group
        once cleared, even if the examiner later re-ticks back to an
        identical selection — this only ever counts down, never back up,
        matching the direct request ("if they are then retain hilight
        otherwise deselect") exactly as asked, not a stronger two-way
        sync."""
        if self._active_bookmark_group_id is None:
            return
        still_present = any(self._path_currently_selected(p)
                            for p in self._active_bookmark_group_paths)
        if still_present:
            return
        self._active_bookmark_group_id = None
        self._active_bookmark_group_paths = set()
        self._bookmark_list.clearSelection()
        self._bookmark_list.setCurrentItem(None)
