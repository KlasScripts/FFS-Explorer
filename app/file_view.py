"""file_view.py — the File Browser's table: the model for the current folder
or selection (_set_file_model, _refresh_folder_view[_recursive],
_rebuild_file_view_from_checked, _new_lazy_model, rows built by
_build_entry_row), columns and per-folder layouts, the text / date / type
filters and filter+sort presets, file selection and double-click, the
table's right-click menu, and the "Jump to" menu. Moved verbatim from
ffs-explorer.py (step 2i, 2026-12-19); FastZipBrowser inherits
FileViewMixin. The table model itself is file_table_model.py and
lazy_selection_model.py."""
import embedded_media_skip_list
import evidence_shortcuts
import file_browser_presets
import json
import media_metadata_scan
import time
import user_media_ignore_list
from PySide6.QtCore import (
    QDate, QItemSelectionModel, QModelIndex, QSettings as _QSettings, Qt, QTimer)
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QPushButton, QVBoxLayout, QWidgetAction)
from app_prefs import _load_prefs, _SETTINGS_APP, _SETTINGS_ORG
from bg_pools import _CASE_OPEN_POOL
from dialog_helpers import ERROR_COLOR, show_item_checkboxes
from duplicate_scan import _format_duplicate_cols
from evidence_shortcuts import IOS_SHORTCUTS as FORENSIC_SHORTCUTS
from file_table_model import (
    _APPLE_COCOA_EPOCH_OFFSET, _DUPLICATE_COUNT_HEADER, _EXIF_HEADERS,
    _format_attachment_links, _format_inode, _format_link_count, _INODE_HEADER,
    _LINK_COUNT_HEADER, _LINKED_REPORT_HEADER, _MD5_HEADER, _META_COL_HEADERS,
    FileTableModel)
from file_types import _EXT_TO_TYPE, _get_file_type
from filter_sort_preset_dialog import FilterSortPresetDialog
from functools import partial
from itertools import islice
from lazy_selection_model import _run_in_slices, _SLICE, LazySelectionModel
from operator import itemgetter
from photo_assets import _PHOTO_HEADERS
from process_stages import _copy_metadata, _is_extractable


class FileViewMixin:
    def _on_file_sort_busy(self, busy: bool) -> None:
        if busy:
            self.status_bar.showMessage("Sorting…")
        elif self.status_bar.currentMessage() == "Sorting…":
            self.status_bar.clearMessage()

    def _set_file_model(self, model):
        """Set the file model, connect its filter signals, and update the proxy.

        Bumps _load_gen unconditionally — added 2026-10-03, a real bug
        found by direct report: bookmarking both a FOLDER and (directly
        or via its containing folder) a FILE inside it in the same
        group made the bookmarked file appear TWICE after clicking that
        group. Root cause: _replace_selection_from_bookmark_entries
        (called by _show_bookmark_group BEFORE it builds its own
        per-entry table) ticks the relevant folder(s) via
        _tick_items_by_path, which calls _rebuild_file_view_from_checked
        as a side effect — that method swaps in an empty model
        immediately but populates it ASYNCHRONOUSLY via
        QTimer.singleShot(0, ...) frame-budgeted batches, guarded only
        against being superseded by ANOTHER call to itself
        (_load_gen). _set_file_model itself never used to bump that
        guard, so when _show_bookmark_group swapped in ITS OWN,
        different model moments later (still within the same
        synchronous call, well before that queued timer could fire),
        the stale aggregate-rebuild's batch never noticed — it fired on
        the NEXT event-loop tick and appended the checked folder's own
        direct children (including the very file just bookmarked)
        straight onto the bookmark group's already-correct table.
        Bumping it here, in the ONE chokepoint every model swap already
        goes through, invalidates ANY pending batch from an earlier
        rebuild regardless of which code path caused the newer swap —
        _rebuild_file_view_from_checked's own `my_gen` capture was
        moved to right after its OWN call to this method for exactly
        this reason (see that method's own comment)."""
        self._load_gen = getattr(self, '_load_gen', 0) + 1
        if hasattr(self, 'file_model'):
            model._show_files   = self.file_model._show_files
            model._show_folders = self.file_model._show_folders
            if isinstance(self.file_model, LazySelectionModel):
                self.file_model.cancel_pending_work()
        # setSourceModel first: Qt's proxy releases its C++ pointer to the old
        # model before Python drops the last reference to it.  Reversing this
        # order lets a paint event fire between the Python decref and the C++
        # detach, calling headerData on a freed Python wrapper → SIGSEGV.
        self.proxy_model.setSourceModel(model)
        self.file_model = model
        # A big sort runs in the background (FileTableModel._start_sort):
        # say so while it does.
        model.sort_busy.connect(self._on_file_sort_busy)
        # A fill of the previous model may have paused redrawing
        # (_rebuild_file_view_from_checked): a new model always draws.
        # (The first model is set in __init__, before the view exists.)
        if hasattr(self, 'file_view'):
            self.file_view.setUpdatesEnabled(True)
        # Media flag per row as rows are added, so switching to the Media
        # Browser only reads it (MediaViewerMixin._install_media_flagger).
        self._install_media_flagger(model)
        model._research_fg  = self._research_fg_for_row
        model._research_tip = self._research_tip_for_row
        model._local_time_tip = self._local_time_tip_for_row
        # Loaded fresh on every model swap (folder navigation, aggregate
        # rebuild, bookmark view) — same "read straight from
        # caseresults.db every time, never cached across folders" cost
        # tradeoff the Media Browser's own load_bookmark_colors call
        # already makes (one small SELECT), so a bookmark added/removed/
        # recolored elsewhere in the same session is always reflected
        # without a stale cache.
        model._bookmark_colors = self._load_file_bookmark_colors()
        # Far-left tickbox column's own display state — added 2026-09-26,
        # see FileTableModel._checked_paths' own docstring. Pushed fresh on
        # every model swap so a newly-navigated folder's rows immediately
        # reflect whatever is already ticked via the tree/bookmarks/this
        # same column elsewhere. _partial_folders included since
        # 2026-10-02 (the folder-checkbox 2/3-click cycle) — a real,
        # confirmed gap found during that feature's own verification: a
        # half-ticked folder rendered correctly as PartiallyChecked right
        # after being clicked, but reverted to looking fully Unchecked
        # the moment the examiner navigated to a DIFFERENT folder and
        # back, since this call site was the one place still only ever
        # passing the first (full-checked) argument.
        model.set_checked_paths(self._checked_folders | self._checked_files, self._partial_folders,
                                self._ancestor_checked_state)
        model.check_toggled.connect(self._on_file_row_check_toggled)
        model.filter_progress.connect(self._on_filter_progress)
        model.filter_done.connect(self._on_filter_done)
        self._file_keep_path = None     # B-85: a new list, a new place
        # a new model ends any listing of the one before (B-80); the
        # recursive view sets it again itself
        if getattr(self, '_file_listing', False):
            self._set_file_listing(False)
        self._file_busy_hide()
        if isinstance(model, LazySelectionModel):
            model.work_progress.connect(self._on_file_work_progress)
            model.work_finished.connect(self._on_file_work_finished)
            model.flags_done.connect(self._apply_column_visibility)
            model.flags_done.connect(self._media_follow_file_browser)
        self._apply_column_visibility()
        self._apply_column_order()

    def _apply_column_visibility(self):
        """Apply per-view column hiding.  A single folder with a saved layout
        uses its hidden set; the selected-files (aggregate) view re-applies the
        session hidden set; a plain folder view shows every column."""
        if not hasattr(self, 'file_view'):
            return   # first _set_file_model call during __init__
        headers = self.file_model._headers
        cfg = self._current_folder_config()
        if cfg is not None:
            hidden = set(cfg.get('hidden', []))
        elif getattr(self, '_view_is_recursive', False):
            hidden = getattr(self, '_agg_hidden_columns', set())
        else:
            hidden = set()
        self._auto_empty_columns = self._empty_columns() - self._empty_columns_shown
        # Column 0 is the synthetic far-left tickbox column (see
        # FileTableModel._checked_paths) — permanently visible, real
        # headers shifted +1 in the view/model's own column space.
        self.file_view.setColumnHidden(0, False)
        for i, h in enumerate(headers):
            self.file_view.setColumnHidden(
                i + 1, h in hidden or h in self._auto_empty_columns)
        self._update_columns_indicator()

    def _empty_columns(self) -> set[str]:
        """Headers with no value for ANY row the current view loaded (all
        rows, not just those a text filter shows, so filtering never changes
        which columns exist). Name is never included; an empty view hides
        nothing. Each column stops at its first real value, so only truly
        empty columns are scanned in full."""
        model = getattr(self, 'file_model', None)
        rows = getattr(model, '_all_rows', None) if model is not None else None
        if not rows:
            return set()
        # Tracked per batch as rows arrive (FileTableModel.append_rows_batch):
        # rescanning all 830k rows here took 0.6-0.9 s of frozen window at
        # the end of a root tick.
        no_data_cols = getattr(model, '_no_data_cols', None)
        if no_data_cols is not None:
            return {model._headers[i] for i in no_data_cols}
        no_data = self._NO_DATA_VALUES
        cells = [r[0] for r in rows]
        return {h for i, h in enumerate(model._headers)
                if h != 'Name'
                and no_data.issuperset(map(str, map(itemgetter(i), cells)))}

    def _current_folder_config(self):
        """Return the saved layout dict for the current single-folder view, or
        None (aggregate views and unsaved folders have no per-folder layout)."""
        if (not getattr(self, '_view_is_recursive', False)
                and getattr(self, '_view_path', '')):
            return getattr(self, '_folder_column_configs', {}).get(self._view_path)
        return None

    def _save_column_order(self):
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        s.setValue('file_column_order', self._column_order)

    def _save_folder_configs(self):
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        s.setValue('folder_column_configs', json.dumps(self._folder_column_configs))

    def _record_column_order(self, visual_order: list):
        """Merge the current view's visual order into the persisted global
        order, keeping known-but-absent columns in their old relative spot."""
        seen = set(visual_order)
        self._column_order = list(visual_order) + [
            h for h in self._column_order if h not in seen]
        self._save_column_order()

    def _commit_order(self, visual_order: list):
        """Persist a new visual order — into the folder's saved layout if it
        has one, otherwise into the global default order."""
        cfg = self._current_folder_config()
        if cfg is not None:
            cfg['order'] = list(visual_order)
            self._save_folder_configs()
        else:
            self._record_column_order(visual_order)

    def _apply_column_order(self):
        """Rearrange header sections to match the saved order (the folder's
        layout if present, otherwise the global default). Column 0 (the
        tickbox column) is always pinned at visual position 0 — real
        headers occupy visual_pos + 1 / logical index + 1."""
        if not hasattr(self, 'file_view'):
            return
        cfg = self._current_folder_config()
        order_src = (cfg.get('order') if cfg and cfg.get('order')
                     else self._column_order)
        header  = self.file_view.horizontalHeader()
        headers = self.file_model._headers
        # An empty order_src falls through to identity order, which resets any
        # custom arrangement left over from a previously-viewed folder layout.
        order = [h for h in (order_src or []) if h in headers]
        order += [h for h in headers if h not in order]
        self._applying_column_order = True
        try:
            if header.visualIndex(0) != 0:
                header.moveSection(header.visualIndex(0), 0)
            for visual_pos, name in enumerate(order):
                logical = headers.index(name) + 1
                cur = header.visualIndex(logical)
                target = visual_pos + 1
                if cur != target:
                    header.moveSection(cur, target)
        finally:
            self._applying_column_order = False

    def _on_section_moved(self, *_):
        """User dragged a column header — record the new order. Also
        self-corrects the tickbox column (logical 0) back to visual
        position 0 if a drag moved it away — Qt has no per-section
        "immovable" flag, so this is done after the fact rather than
        prevented outright."""
        if self._applying_column_order:
            return
        header  = self.file_view.horizontalHeader()
        headers = self.file_model._headers
        if header.visualIndex(0) != 0:
            self._applying_column_order = True
            try:
                header.moveSection(header.visualIndex(0), 0)
            finally:
                self._applying_column_order = False
        order = []
        for v in range(header.count()):
            logical = header.logicalIndex(v)
            if logical == 0:
                continue
            order.append(headers[logical - 1])
        self._commit_order(order)

    def _update_columns_indicator(self):
        """Reflect hidden-column count and any saved-folder layout on the
        Columns button so the state is visible at a glance."""
        if not hasattr(self, 'columns_btn') or not hasattr(self, 'file_view'):
            return
        headers = self.file_model._headers
        empty = getattr(self, '_auto_empty_columns', set())
        hidden_names = [headers[i] for i in range(len(headers))
                        if self.file_view.isColumnHidden(i + 1) and headers[i] not in empty]
        empty_names = [h for h in headers if h in empty]
        saved = self._current_folder_config() is not None
        parts = []
        if hidden_names:
            parts.append(f"⊘{len(hidden_names)}")
        if empty_names:
            parts.append(f"{len(empty_names)} empty hidden")
        self.columns_btn.setText("Columns " + " · ".join(parts) if parts else "Columns…")
        tips = []
        if hidden_names:
            tips.append("Hidden by you: " + ", ".join(hidden_names))
        if empty_names:
            tips.append("Hidden because no file here has a value: " + ", ".join(empty_names))
        tip = "\n".join(tips) or "Show, hide or reorder columns in the current view."
        if saved:
            tip += "\nLayout saved for this folder."
        self.columns_btn.setToolTip(tip)

    def _show_columns_dialog(self):
        headers = self.file_model._headers
        header_view = self.file_view.horizontalHeader()
        # A real single folder is selected (not the aggregate or no-selection state)
        single_folder = not self._view_is_recursive and bool(self._view_path)
        dlg = QDialog(self)
        dlg.setWindowTitle("Columns")
        dlg.setMinimumSize(300, 400)
        lay = QVBoxLayout(dlg)
        note = QLabel(
            "Tick to show, untick to hide. Drag rows — or use the arrows — "
            "to reorder. " +
            ("Use “Save for this folder” to keep this layout for this folder."
             if single_folder else
             "Order is saved permanently; hiding lasts for this view."))
        note.setWordWrap(True)
        lay.addWidget(note)
        lst = QListWidget()
        show_item_checkboxes(lst)
        lst.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        lst.setDefaultDropAction(Qt.DropAction.MoveAction)
        # List in the on-screen (visual) order — the tickbox column
        # (logical 0) is never listed here: it's permanently
        # shown/pinned, not one of the dialog's own manageable columns.
        for v in range(header_view.count()):
            logical = header_view.logicalIndex(v)
            if logical == 0:
                continue
            name = headers[logical - 1]
            empty_here = name in self._auto_empty_columns
            item = QListWidgetItem(f"{name}  (empty here)" if empty_here else name)
            item.setData(Qt.ItemDataRole.UserRole, name)   # the real column name
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Unchecked
                if self.file_view.isColumnHidden(logical)
                else Qt.CheckState.Checked)
            lst.addItem(item)

        def _col(i):
            return lst.item(i).data(Qt.ItemDataRole.UserRole)

        def _on_item_changed(item):
            name = item.data(Qt.ItemDataRole.UserRole)
            if name not in headers:
                return
            logical = headers.index(name) + 1
            hide = item.checkState() != Qt.CheckState.Checked
            if name in self._auto_empty_columns or name in self._empty_columns_shown:
                # An empty column: showing/hiding it is a session choice,
                # never written into a saved folder layout.
                if hide:
                    self._empty_columns_shown.discard(name)
                    self._auto_empty_columns.add(name)
                else:
                    self._empty_columns_shown.add(name)
                    self._auto_empty_columns.discard(name)
                self.file_view.setColumnHidden(logical, hide)
                self._update_columns_indicator()
                return
            self.file_view.setColumnHidden(logical, hide)
            cfg = self._current_folder_config()
            if cfg is not None:
                hidden = set(cfg.get('hidden', []))
                hidden.add(name) if hide else hidden.discard(name)
                cfg['hidden'] = sorted(hidden)
                self._save_folder_configs()
            elif self._view_is_recursive:
                self._agg_hidden_columns.add(name) if hide \
                    else self._agg_hidden_columns.discard(name)
            self._update_columns_indicator()

        def _on_reordered(*_):
            self._commit_order([_col(i) for i in range(lst.count())])
            self._apply_column_order()

        def _move_current(delta: int):
            row = lst.currentRow()
            if row < 0 or not (0 <= row + delta < lst.count()):
                return
            item = lst.takeItem(row)
            lst.insertItem(row + delta, item)
            lst.setCurrentRow(row + delta)
            _on_reordered()

        lst.itemChanged.connect(_on_item_changed)
        lst.model().rowsMoved.connect(_on_reordered)
        lay.addWidget(lst)

        # Per-folder save / remove (single-folder views only)
        if single_folder:
            has_cfg = self._current_folder_config() is not None

            def _save_for_folder():
                order  = [_col(i) for i in range(lst.count())]
                hidden = [_col(i) for i in range(lst.count())
                          if lst.item(i).checkState() != Qt.CheckState.Checked
                          and _col(i) not in self._auto_empty_columns]
                self._folder_column_configs[self._view_path] = {
                    'order': order, 'hidden': hidden}
                self._save_folder_configs()
                self.status_bar.showMessage(
                    "Column layout saved for this folder", 4000)
                self._update_columns_indicator()
                dlg.accept()

            def _remove_for_folder():
                self._folder_column_configs.pop(self._view_path, None)
                self._save_folder_configs()
                dlg.accept()
                self._apply_column_order()
                self._apply_column_visibility()

            save_row = QHBoxLayout()
            if has_cfg:
                remove_btn = QPushButton("Remove saved layout")
                remove_btn.clicked.connect(_remove_for_folder)
                save_row.addWidget(remove_btn)
            save_btn = QPushButton("Save for this folder")
            save_btn.clicked.connect(_save_for_folder)
            save_row.addWidget(save_btn)
            save_row.addStretch()
            lay.addLayout(save_row)

        btn_row = QHBoxLayout()
        up_btn = QPushButton("↑")
        up_btn.setFixedWidth(36)
        up_btn.clicked.connect(partial(_move_current, -1))
        btn_row.addWidget(up_btn)
        down_btn = QPushButton("↓")
        down_btn.setFixedWidth(36)
        down_btn.clicked.connect(partial(_move_current, 1))
        btn_row.addWidget(down_btn)
        show_all = QPushButton("Show All")

        def _show_all():
            for i in range(lst.count()):
                lst.item(i).setCheckState(Qt.CheckState.Checked)

        show_all.clicked.connect(_show_all)
        btn_row.addWidget(show_all)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)
        dlg.exec()

    def _on_filter_progress(self, visible, total):
        self.table_status_label.setText(f"{visible:,} of {total:,} items (filtering…)")

    def _note_current_file(self) -> None:
        """The rows are about to be rebuilt: note the current file (B-85).
        A rebuild with no current row (the filter's second, final one)
        keeps what the first noted."""
        view = getattr(self, 'file_view', None)
        idx = view.currentIndex() if view is not None else None
        if idx is not None and idx.isValid():
            src = self.proxy_model.mapToSource(idx)
            path = self.file_model.index(src.row(), 0).data(Qt.ItemDataRole.UserRole)
            if path:
                self._file_keep_path = path

    def _scroll_to_current_file(self) -> None:
        """After a sort the current file is at its new row (B-85): show it."""
        idx = self.file_view.currentIndex()
        if idx.isValid():
            QTimer.singleShot(0, lambda: self.file_view.currentIndex().isValid() and self.file_view.scrollTo(
                self.file_view.currentIndex(), QAbstractItemView.ScrollHint.PositionAtCenter))

    def _reselect_file_after_filter(self) -> None:
        """B-85: a filter rebuilds the rows and Qt drops the selection;
        the file that was current is selected again, and scrolled to, when
        it is still listed. Nothing is done if a row is selected already."""
        path = self._file_keep_path or getattr(self, '_selected_file_path', None)
        if not path or self.file_view.selectionModel().hasSelection():
            return
        row = self.file_model.row_of_path(path)
        if row < 0:
            return
        idx = self.proxy_model.mapFromSource(self.file_model.index(row, 0))
        if idx.isValid():
            # current + selected without a click: the preview already shows it
            self.file_view.selectionModel().setCurrentIndex(
                idx, QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows)
            self.file_view.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)

    def _on_filter_done(self, visible, total):
        self._reselect_file_after_filter()
        if visible == total:
            self.table_status_label.setText(f"{total:,} items")
        else:
            self.table_status_label.setText(f"{visible:,} of {total:,} items (filtered)")
        args = self._current_filter_args()
        if self._filter_is_active(args):
            parts = []
            if args.get('text'):
                parts.append(f"text \"{args['text']}\"")
            if 'date_col' in args:
                parts.append(f"{self.filter_date_combo.currentText()} "
                             f"{args['date_from']}–{args['date_to']}")
            if 'types' in args:
                parts.append(f"types {sorted(args['types'])}")
            self._log(f"Filter applied: {', '.join(parts)} — "
                      f"{visible:,} of {total:,} rows visible")

    def _file_total(self) -> int:
        """Every row of the current view, filtered out or not (rowCount
        is only the shown ones)."""
        return len(self.file_model._all_rows)

    def _apply_filter(self):
        if getattr(self, '_file_listing', False):
            return      # applied to the whole list when listing ends (B-80)
        total = self._file_total()
        self.table_status_label.setText(f"0 of {total:,} items (filtering…)")
        self.proxy_model.set_filter(**self._current_filter_args())

    def _clear_filter(self):
        self.filter_input.clear()
        self.filter_date_enable.setChecked(False)
        self._type_filter_selected = None
        self.filter_type_btn.setText("Type: All")
        self.proxy_model.set_filter("", -1)
        self._log(f"Filter cleared in: {self._view_path}")

    def _file_busy_show(self, text: str, done: int | None = None, total: int | None = None) -> None:
        """A File Browser job in the status bar's job slot (B-80); a case
        still opening keeps the slot."""
        if not self._case_opening:
            self._job_slot_show(text, done, total)

    def _file_busy_hide(self) -> None:
        if hasattr(self, '_job_slot') and not self._case_opening:
            self._job_slot_idle()

    def _set_file_listing(self, listing: bool) -> None:
        """While a selection is still being listed, filter, sort and
        presets are off (B-80, owner: "block filtering until the data has
        finished loading"): on the first page alone they looked like a
        result for every file. Whatever filter or preset is set is applied
        to the whole list when listing ends."""
        self._file_listing = listing
        if not hasattr(self, 'preset_combo'):
            return
        tip = self._LISTING_TIP if listing else ""
        if listing:
            self._set_plain_filter_enabled(False)
        else:
            self._set_plain_filter_enabled(self._active_preset_name is None)
        for w in (self.preset_combo, self.preset_edit_btn, self.preset_new_btn):
            w.setEnabled(not listing)
        if not listing:
            self.preset_edit_btn.setEnabled(self.preset_combo.currentText() != self._NO_PRESET_LABEL)
        self.filter_bar_widget.setToolTip(tip)
        self.file_view.horizontalHeader().setSectionsClickable(not listing)
        self.file_view.horizontalHeader().setToolTip(tip)

    def _file_browser_settling(self) -> bool:
        """The File Browser's rows are not final yet: a big selection
        still being listed, or a sort/filter of it still running (its
        shown rows are cleared until the result is in)."""
        m = self.file_model
        if getattr(self, '_file_listing', False) or getattr(m, 'working', False):
            return True
        if not isinstance(m, LazySelectionModel):
            return False
        if m.complete:
            # new Header Scan types start the media flags again: wait for
            # them rather than check every file on this switch (B-95)
            self._install_media_flagger(m)
        return not m.complete or m.flags_pending()

    def _on_file_work_progress(self, what: str, done: int, total: int) -> None:
        if self._file_listing:
            return      # the listing's own progress is on show
        if what == 'Sorting':
            self._file_busy_show(f"Sorting {total:,} rows…", done, total)
            self.table_status_label.setText(f"{total:,} items  (sorting…)")
        else:
            self._file_busy_show(f"Filtering {total:,} rows…", done, total)

    def _on_file_work_finished(self) -> None:
        if self._file_listing:
            return
        self._file_busy_hide()
        self._media_follow_file_browser()
        if self.table_status_label.text().endswith("(sorting…)"):
            self._refresh_table_status()   # a sort alone: no filter_done to set the count

    def _set_plain_filter_enabled(self, enabled: bool) -> None:
        """Grey out the plain text/date/type filter row while a preset is
        active, and re-enable it when control is handed back to "(No
        Preset)" — the two mechanisms are deliberately never composed
        (see the preset-dropdown comment in _setup_file_tab's own
        toolbar construction for why)."""
        for w in (self.filter_col_combo, self.filter_input,
                 self.filter_date_enable, self.filter_date_combo,
                 self.filter_date_from, self.filter_date_to,
                 self.filter_type_btn, self.filter_go_btn, self.filter_clear_btn):
            w.setEnabled(enabled)

    def _refresh_preset_combo(self, select: str | None = None) -> None:
        """"(No Preset)", then the Filters, then the Views, each under a
        heading that can't be chosen (owner 2026-12-12)."""
        combo = self.preset_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(self._NO_PRESET_LABEL)
        for heading, group in (("Filters", file_browser_presets.filters()),
                               ("Views", file_browser_presets.views())):
            if not group:
                continue
            combo.insertSeparator(combo.count())
            combo.addItem(heading)
            combo.model().item(combo.count() - 1).setEnabled(False)
            for p in group:
                combo.addItem(p['name'])
                combo.setItemData(combo.count() - 1,
                                  "Selects the files it finds, then filters them"
                                  if file_browser_presets.is_view(p)
                                  else "Filters the files listed now",
                                  Qt.ItemDataRole.ToolTipRole)
        target = select if select is not None else self._NO_PRESET_LABEL
        idx = combo.findText(target)
        if idx >= 0 and not combo.model().item(idx).isEnabled():
            idx = -1                          # a heading's text, not a preset
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)
        self.preset_edit_btn.setEnabled(combo.currentText() != self._NO_PRESET_LABEL)

    def _on_preset_selected(self, name: str) -> None:
        self.preset_edit_btn.setEnabled(name != self._NO_PRESET_LABEL)
        if name == self._NO_PRESET_LABEL:
            self._active_preset_name = None
            self._set_plain_filter_enabled(True)
            self._apply_filter()
            return
        preset = file_browser_presets.find(name)
        if file_browser_presets.is_view(preset):
            # a view selects its files first (asks before replacing the
            # selection, and to process when it needs it); the dropdown
            # shows it once it is open, else goes back to what it showed
            self._open_view(preset, 'files')
            QTimer.singleShot(0, lambda: self._refresh_preset_combo(
                select=self._active_preset_name))
            return
        self._active_preset_name = name
        self._set_plain_filter_enabled(False)
        if preset is not None:
            self._apply_preset(preset)

    def _apply_view_to_file_browser(self, view: dict | None) -> None:
        """A view opened from the File Browser's dropdown: its filter and
        sort become the active preset (kept on every folder rebuild, as a
        filter's is: _apply_active_filter)."""
        if not view:
            return
        self._active_preset_name = view['name']
        self._set_plain_filter_enabled(False)
        self._refresh_preset_combo(select=view['name'])
        self._apply_preset(view)

    def _apply_preset(self, preset: dict) -> None:
        """Translate *preset* (app/file_browser_presets.py's own dict
        shape) into FileTableModel.set_filter/sort_multi calls against
        the CURRENT file model's real column indexes — called both when
        the dropdown picks a preset and, via _apply_active_filter, every
        time a folder is (re)loaded while one stays active."""
        if self.file_model is None:
            return
        headers = self.file_model._headers

        def _col(name):
            return headers.index(name) if name in headers else -1

        extra_date_filters = []
        for df in preset.get('date_filters', []):
            c = _col(df['column'])
            if c >= 0:
                extra_date_filters.append({'col': c, 'from': df['from'], 'to': df['to']})

        extra_text_filters = []
        for tf in preset.get('text_filters', []):
            cols = [c for c in (_col(h) for h in tf['columns']) if c >= 0]
            if cols:
                extra_text_filters.append(
                    {'cols': cols, 'mode': tf['mode'], 'values': tf['values']})

        type_col, types = -1, None
        tfl = preset.get('type_filter')
        if tfl and 'Type' in headers:
            type_col = headers.index('Type')
            types = set(tfl['types'])

        total = self._file_total()
        self.table_status_label.setText(f"0 of {total:,} items (filtering…)")
        self.proxy_model.set_filter(
            text='', col=-1, type_col=type_col, types=types,
            extra_date_filters=extra_date_filters,
            extra_text_filters=extra_text_filters)

        levels = []
        for sl in preset.get('sort', []):
            c = _col(sl['column'])
            if c >= 0:
                levels.append((c, bool(sl['descending'])))
        if levels:
            self.proxy_model.sort_multi(levels)

    def _apply_active_filter(self, fallback_args: dict | None) -> bool:
        """Single chokepoint called by every folder-view rebuild (plain
        navigation, recursive, checked-folders aggregate) once its rows
        are fully populated: re-applies the active preset if one is set
        (so it survives navigating to a new folder, not just the folder
        it was picked on), else falls back to *fallback_args* (the plain
        toolbar's own current filter, only when preserve_filter asked
        for it to survive — unchanged pre-existing behavior). Returns
        True if either path actually applied some real filter, so the
        caller knows whether to fall through to its own "nothing was
        filtered" branch (scroll-position/select_path restore)."""
        if self._active_preset_name:
            preset = file_browser_presets.find(self._active_preset_name)
            if preset is not None:
                self._apply_preset(preset)
                return True
        if fallback_args is not None and self._filter_is_active(fallback_args):
            self.proxy_model.set_filter(**fallback_args)
            return True
        return False

    def _current_type_values_for_preset_dialog(self) -> list:
        return self._known_type_values()   # never the rows (B-88)

    def _edit_current_preset(self) -> None:
        name = self.preset_combo.currentText()
        if name == self._NO_PRESET_LABEL:
            return
        preset = file_browser_presets.find(name)
        if preset is None:
            return
        dlg = self._preset_dialog(preset)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.was_deleted():
            file_browser_presets.delete(name)
            was_active = (self._active_preset_name == name)
            if (getattr(self, '_active_view', None) or {}).get('name') == name:
                self._leave_view()
            self._refresh_views_everywhere()
            if was_active:
                self._on_preset_selected(self._NO_PRESET_LABEL)
            return
        new_preset = dlg.result_preset()
        file_browser_presets.upsert(new_preset)
        was_active = (self._active_preset_name == name)
        if dlg.open_requested():
            self._refresh_views_everywhere()
            self._open_view(new_preset, 'files')
            return
        if file_browser_presets.is_view(new_preset):
            # an edited view is used the next time it is opened (or now:
            # Save & Open); the dropdown keeps what it showed
            if was_active:
                self._active_preset_name = new_preset['name']
            self._refresh_views_everywhere()
            return
        self._refresh_preset_combo(select=new_preset['name'])
        self._refresh_media_view_combo()
        if was_active or new_preset['name'] == name:
            self._on_preset_selected(new_preset['name'])

    def _preset_dialog(self, preset: dict | None) -> 'FilterSortPresetDialog':
        """The Filter / View dialog, with the folder open now and the
        ticked folders on offer for a view's folders."""
        headers = self.file_model._headers if self.file_model else self.file_headers
        fm, md = self.folder_map, self.full_metadata
        return FilterSortPresetDialog(
            headers, self._current_type_values_for_preset_dialog(), preset, self,
            current_folder=getattr(self, '_view_path', None) or None,
            ticked_folders=self._checked_folders,
            folder_exists=lambda f: f in fm or (md is not None and f in md))

    def _new_preset(self) -> None:
        dlg = self._preset_dialog(None)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.was_deleted():
            return
        new_preset = dlg.result_preset()
        if file_browser_presets.find(new_preset['name']) is not None:
            if QMessageBox.question(
                    self, "Replace Preset",
                    f"A preset named \"{new_preset['name']}\" already exists — replace it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        file_browser_presets.upsert(new_preset)
        self._refresh_views_everywhere()
        if file_browser_presets.is_view(new_preset):
            if dlg.open_requested():
                self._open_view(new_preset, 'files')
            return
        self._refresh_preset_combo(select=new_preset['name'])
        self._on_preset_selected(new_preset['name'])

    def _should_hide_folder(self, path: str) -> bool:
        """Return True when this folder should be suppressed from both tree and browser.

        Single source of truth — used by _populate_tree_children_batched and _classify_entry
        so the two views can never show different sets of folders.

        """
        if not self._hide_empty_folders:
            return False
        if path in self._nested_archive_map:
            return False  # extracted archives are always browseable
        if path in self._leveldb_folder_map:
            return False  # decoded LevelDB folders are always browseable
        if path in self._missing_plist_paths:
            return False
        if path not in self._folder_sizes:
            return False
        return self._folder_total_size(path) == 0 or path in self._metadata_only_folders

    def _is_empty_folder_entry(self, ui_path) -> bool:
        """True when the ZIP contains a bare directory entry for this path
        (trailing slash). A set lookup once _start_empty_folder_scan has
        listed them for the case; until then, the per-path check."""
        empty = self._empty_folder_entries
        if empty is not None:
            return ui_path in empty
        return (self._adapter.resolve(ui_path) + "/") in self.zip_names

    def _start_empty_folder_scan(self) -> None:
        """List the case's empty-folder entries once, on the background pool.
        Needed because metadata size can't tell them from files: Cellebrite
        gives a folder its directory size (IOS17: 17,210 of 17,217 empty
        folders have 64, 96, 128...), so _classify_entry's old "size > 0 is a
        file" shortcut showed almost all of them as blank "Other" files.
        Also makes _is_folder_path a set lookup: 0.55 s of the 1 s a
        recursive "Selected Only" click on IOS17's mobile/ took."""
        self._empty_folder_entries = None
        self._empty_folder_seq = getattr(self, '_empty_folder_seq', 0) + 1
        my_seq = self._empty_folder_seq
        known = (getattr(getattr(self, 'worker', None), '_ui_extras', None) or {}).get('empty_folders')
        if known is not None:
            # from the load snapshot (ffs_metadata._empty_folder_entries),
            # made a set on the loading thread: no scan, no copy here
            self._empty_folder_entries = known
            return
        adapter, names = self._adapter, self.zip_names
        # Copies taken here, before the GUI changes them; cheap for the file
        # table (it shares the mapped file), read in full on the worker only.
        keys = _copy_metadata(self.full_metadata)
        folder_map = self.folder_map.copy()

        def _scan():
            resolve = adapter.resolve
            folders = set(folder_map)         # one set: a C lookup per path below
            out = []
            for n, p in enumerate(keys):
                if n % 5000 == 0:
                    time.sleep(0)             # let the GUI thread have the GIL
                if p not in folders and (resolve(p) + '/') in names:
                    out.append(p)
            return frozenset(out)
        fut = _CASE_OPEN_POOL.submit(_scan)
        self._track_load_job('empty folders', fut)

        def _poll():
            if my_seq != self._empty_folder_seq:
                return                        # a newer archive load superseded this one
            if not fut.done():
                QTimer.singleShot(50, _poll)
                return
            try:
                self._empty_folder_entries = fut.result()
            except Exception:
                return                        # stays on the per-path check
            self._refresh_current_file_view(preserve_filter=True)
        QTimer.singleShot(50, _poll)

    def _folder_total_size(self, folder_path: str) -> int:
        return self._folder_sizes.get(folder_path, 0)

    def _refresh_table_status(self):
        if getattr(self.file_model, 'working', False):
            return      # its sort/filter progress is on show; filter_done sets the count (B-80)
        total = self._file_total()
        visible = self.proxy_model.rowCount()
        is_filtered = bool(self.filter_input.text())
        parts = []
        if self._view_path:
            parts.append(self._view_path)
        bundle = self._bundle_for_path(self._view_path) if self._view_path else None
        if bundle:
            parts.append(bundle)
        if is_filtered:
            parts.append(f"{visible:,} of {total:,} items (filtered)")
        else:
            parts.append(f"{total:,} items")
        self.table_status_label.setText("  |  ".join(parts))

    def _update_filter_columns(self, headers):
        """Reconfigure the text/date column combos and type filter for new headers."""
        string_headers = [h for h in headers
                          if h not in self._TIME_HEADERS and h != 'Type']
        prev_text_col = self.filter_col_combo.currentText()
        self.filter_col_combo.blockSignals(True)
        self.filter_col_combo.clear()
        self.filter_col_combo.addItem("All")
        for h in string_headers:
            self.filter_col_combo.addItem(h)
        if prev_text_col in string_headers or prev_text_col == "All":
            self.filter_col_combo.setCurrentText(prev_text_col)
        elif 'Name' in string_headers:
            self.filter_col_combo.setCurrentText('Name')
        self.filter_col_combo.blockSignals(False)

        prev = self.filter_date_combo.currentText()
        self.filter_date_combo.blockSignals(True)
        self.filter_date_combo.clear()
        date_headers = [h for h in headers if h in self._TIME_HEADERS]
        for h in date_headers:
            self.filter_date_combo.addItem(h)
        if prev in date_headers:
            self.filter_date_combo.setCurrentText(prev)
        elif 'Modified' in date_headers:
            self.filter_date_combo.setCurrentText('Modified')
        self.filter_date_combo.blockSignals(False)
        has_dates = bool(date_headers)
        self.filter_date_enable.setVisible(has_dates)
        self.filter_date_combo.setVisible(has_dates)
        self.filter_date_from.setVisible(has_dates)
        self.filter_date_to.setVisible(has_dates)
        if not has_dates:
            self.filter_date_enable.setChecked(False)
        self.filter_type_btn.setVisible('Type' in headers)
        # Headers changed → previously selected types may not exist any more
        self._type_filter_selected = None
        self.filter_type_btn.setText("Type: All")

    def _set_date_filter_enabled(self, on: bool):
        self.filter_date_combo.setEnabled(on)
        self.filter_date_from.setEnabled(on)
        self.filter_date_to.setEnabled(on)

    def _on_date_filter_toggled(self, on: bool):
        self._set_date_filter_enabled(on)
        self._date_autofill_gen = getattr(self, '_date_autofill_gen', 0) + 1
        if on and isinstance(self.file_model, LazySelectionModel):
            # a big selection: the range is found in slices (no rows
            # built), then the filter applied with it (B-98)
            self._autofill_date_range_then_filter()
            return
        if on:
            self._autofill_date_range()
        self._apply_filter()

    def _autofill_date_range_then_filter(self) -> None:
        model = self.file_model
        header = self.filter_date_combo.currentText()
        if header not in model._headers or getattr(self, '_file_listing', False):
            self._apply_filter()
            return
        gen = self._date_autofill_gen
        n = len(model._vis or model._ids)
        if n > 10 * _SLICE:
            self.table_status_label.setText(f"Finding the dates of {n:,} items…")

        def alive():
            return (gen == self._date_autofill_gen and model is self.file_model
                    and self.filter_date_enable.isChecked())

        def done(rng):
            if rng:
                self._set_date_range(*rng)
            self._apply_filter()
        _run_in_slices(model.date_range_steps(model._headers.index(header)), alive, done)

    def _apply_filter_if_date_enabled(self):
        if self.filter_date_enable.isChecked():
            self._apply_filter()

    def _autofill_date_range(self):
        """Initialise from/to with the oldest and newest dates of the rows
        currently shown in the file window."""
        if not self.file_model:
            return
        headers = self.file_model._headers
        header = self.filter_date_combo.currentText()
        if header not in headers:
            return
        col  = headers.index(header)
        rows = self.file_model._rows or self.file_model._all_rows
        dates = [r[0][col][:10] for r in rows
                 if col < len(r[0]) and r[0][col]]
        if not dates:
            return
        self._set_date_range(min(dates), max(dates))

    def _set_date_range(self, lo: str, hi: str):
        """Set both date editors ('YYYY-MM-DD' strings) without re-filtering."""
        for de, val in ((self.filter_date_from, lo), (self.filter_date_to, hi)):
            d = QDate.fromString(val, 'yyyy-MM-dd')
            if d.isValid():
                de.blockSignals(True)
                de.setDate(d)
                de.blockSignals(False)

    def _filter_by_date(self, header: str, date_str: str, week: bool):
        """Activate the date filter for *header*, same day or a week window
        centred on *date_str* (right-click 'Filter by Date' actions)."""
        d = QDate.fromString(date_str[:10], 'yyyy-MM-dd')
        if not d.isValid():
            return
        self.filter_date_combo.blockSignals(True)
        self.filter_date_combo.setCurrentText(header)
        self.filter_date_combo.blockSignals(False)
        if week:
            lo, hi = d.addDays(-3), d.addDays(3)
        else:
            lo, hi = d, d
        self._set_date_range(lo.toString('yyyy-MM-dd'), hi.toString('yyyy-MM-dd'))
        self.filter_date_enable.blockSignals(True)
        self.filter_date_enable.setChecked(True)
        self.filter_date_enable.blockSignals(False)
        self._set_date_filter_enabled(True)
        self._apply_filter()

    def _known_type_values(self) -> list:
        """Every Type the File Browser can show in this case, without
        looking at the rows: the extension table's types, the Header Scan
        types, "<type> (EM)" for files with embedded media, the special
        ones _classify_entry gives, and the folder types. B-88: the Type
        menu asked the view which types it held (distinct_values), which
        built every row of a big lazy selection on the window thread, 11.5
        and 15.5 s on Windows (2026-12-02), and ticking a type asked again;
        owner: "Show all type options always (empty filter result is
        fine)"."""
        types = set(_EXT_TO_TYPE.values()) | set(self._EXTRA_TYPE_NAMES)
        overrides = getattr(self, '_header_type_overrides', None) or {}
        types.update(overrides.values())
        for c in getattr(self, '_embedded_media_containers', None) or ():
            ft = _get_file_type(c.rsplit('/', 1)[-1])
            if ft == 'Other':
                ft = overrides.get(c, 'Other')
            types.add(f'{ft} (EM)')
        types.update(self._FOLDER_TYPE_NAMES)
        types.discard(None)
        types.discard('')
        return sorted(types)

    def _populate_type_menu(self):
        self._type_menu.clear()
        all_act = self._type_menu.addAction("All Types")
        all_act.triggered.connect(partial(self._set_type_filter, None))
        self._type_menu.addSeparator()
        values = self._known_type_values()
        folder_vals = [v for v in values if v in self._FOLDER_TYPE_NAMES]
        file_vals   = [v for v in values if v not in self._FOLDER_TYPE_NAMES]
        selected = self._type_filter_selected

        def _checked(v):
            return selected is None or v in selected

        files_act = self._type_menu.addAction("Files")
        files_act.setCheckable(True)
        files_act.setChecked(all(map(_checked, file_vals)) if file_vals else True)
        files_act.toggled.connect(partial(self._toggle_type_group, file_vals))
        folders_act = self._type_menu.addAction("Folders")
        folders_act.setCheckable(True)
        folders_act.setChecked(all(map(_checked, folder_vals)) if folder_vals else True)
        folders_act.toggled.connect(partial(self._toggle_type_group, folder_vals))
        self._type_menu.addSeparator()
        for v in file_vals:
            act = self._type_menu.addAction(v)
            act.setCheckable(True)
            act.setChecked(_checked(v))
            act.toggled.connect(partial(self._on_type_menu_toggled, v))

    def _all_type_values(self) -> set:
        return set(self._known_type_values())

    def _toggle_type_group(self, values: list, checked: bool):
        all_values = self._all_type_values()
        cur = (set(all_values) if self._type_filter_selected is None
               else set(self._type_filter_selected))
        cur = cur | set(values) if checked else cur - set(values)
        self._set_type_filter(None if cur >= all_values else cur)

    def _on_type_menu_toggled(self, value: str, checked: bool):
        self._toggle_type_group([value], checked)

    def _set_type_filter(self, selected: set | None):
        self._type_filter_selected = selected
        self.filter_type_btn.setText(
            "Type: All" if selected is None else "Type: Filtered")
        self._apply_filter()

    def _current_filter_args(self) -> dict:
        """Collect the filter bar's state into kwargs for FileTableModel.set_filter."""
        headers = self.file_model._headers if self.file_model else self.file_headers
        args: dict = {'text': self.filter_input.text()}
        sel = self.filter_col_combo.currentText()
        if sel != "All" and sel in headers:
            args['text_cols'] = [headers.index(sel)]
        else:
            args['text_cols'] = [i for i, h in enumerate(headers)
                                 if h not in self._TIME_HEADERS and h != 'Type']
        if (self.filter_date_enable.isChecked()
                and self.filter_date_combo.currentText() in headers):
            args['date_col']  = headers.index(self.filter_date_combo.currentText())
            args['date_from'] = self.filter_date_from.date().toString('yyyy-MM-dd')
            args['date_to']   = self.filter_date_to.date().toString('yyyy-MM-dd')
        if self._type_filter_selected is not None and 'Type' in headers:
            args['type_col'] = headers.index('Type')
            args['types']    = set(self._type_filter_selected)
        return args

    @staticmethod
    def _filter_is_active(args: dict) -> bool:
        return bool(args.get('text')) or 'date_col' in args or 'types' in args

    def handle_table_double_click(self, index):
        source = self.proxy_model.mapToSource(index)
        ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)
        if ui_path in self.folder_map:
            self.navigate_tree_to_path(ui_path)
            if ui_path in self._embedded_media_containers:
                # A database, plist or web cache record with embedded media:
                # go inside it (the media) AND show the container itself in
                # the preview below — Database tab for SQLite, Text tab for a
                # plist or cache record (owner request, 2026-10-22/23).
                if self._view_path != ui_path:
                    # The tree jump didn't land (e.g. the container isn't
                    # in the current tree scope): open it in the list anyway.
                    self._view_path = ui_path
                    self._view_folder_recursive = False
                    self._view_is_recursive = False
                    self._refresh_folder_view(preserve_filter=False)
                def _show_container(p=ui_path):
                    self._load_file_preview(p)
                    if self.preview_tabs.currentIndex() not in (
                            self._sql_tab_index, self._segb_tab_index):
                        self.preview_tabs.setCurrentIndex(1)   # Text
                # After the navigation settles, so the folder change can't
                # clear the preview again.
                QTimer.singleShot(0, _show_container)
        elif ui_path in self._nested_virtual_paths:
            self._load_virtual_entry_preview(ui_path)
        elif ui_path and self._in_zip(ui_path):
            self._load_file_preview(ui_path)

    def on_file_selected(self, index):
        source = self.proxy_model.mapToSource(index)
        ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)
        if not ui_path:
            return
        self._selected_file_path = ui_path
        # Display only — self._display_path substitutes an iOS container
        # GUID segment with its resolved bundle ID (e.g. "net.whatsapp.
        # WhatsApp" instead of "00369DA2-..."), added 2026-09-25, direct
        # request: "so a user can easily see which app it is from." The
        # real ui_path (GUID intact) is what actually gets stored/logged/
        # looked up everywhere else — this only changes what's SHOWN.
        self.status_bar.showMessage(self._display_path(ui_path))
        is_folder = ui_path in self.folder_map
        self._log(f"{'Folder' if is_folder else 'File'} selected: {ui_path}")

    def _select_file_in_table(self, ui_path):
        """Find ui_path in the current file model and select that row.
        One search of the visible paths (FileTableModel.row_of_path): a
        Python loop through data() for every row paused the switch back
        from the Media Browser on a large view."""
        row = self.file_model.row_of_path(ui_path)
        if row >= 0:
            proxy_idx = self.proxy_model.mapFromSource(self.file_model.index(row, 0))
            if proxy_idx.isValid():
                self.file_view.setCurrentIndex(proxy_idx)
                self.file_view.scrollTo(proxy_idx)

    def on_folder_selected(self, index):
        item = self.tree_model.itemFromIndex(index)
        if not item: return
        folder_path = item.data(Qt.ItemDataRole.UserRole)
        # A real folder pick leaves the bookmark media hold, except the
        # navigation a bookmark-group click does to open those files.
        if not getattr(self, "_bm_opening_folder", False):
            self._bookmark_media_hold = False

        # Display only -- see on_file_selected's own comment on
        # _display_path; folder_path itself (GUID intact) is what's
        # actually used below and logged.
        self.status_bar.showMessage(
            f"{self._display_path(folder_path)}    |    Tip: Right-click to export")
        self._log(f"Folder viewed: {folder_path}")

        # Single interception point for every real navigation path into a
        # folder (tree click here, and double-click-in-table via
        # navigate_tree_to_path, which ends by calling this same method)
        # — decodes an undecoded LevelDB-shaped folder's records in place
        # of its raw files, the FIRST time it's navigated into, per direct
        # user request ("double click a leveldb and you go inside... see
        # the records as if they are files"). A no-op for every other
        # folder (checked internally) and for a folder already decoded
        # this session or a prior one (see leveldb_viewer.py).
        self._maybe_decode_leveldb_on_navigate(folder_path)

        self._view_path = folder_path
        self._update_nested_time_note()
        # A view's folders are its Selected Only tree; a folder of the full
        # filesystem is outside it, so the view is left, and says so
        # (owner 2026-12-12). The selection and the filter stay.
        if (getattr(self, '_active_view', None) is not None
                and not self._tree_item_root_is_selected_only(item)):
            self._leave_view(f"Left the view \"{self._active_view['name']}\": "
                             f"this folder isn't part of it.")
        # Recursive-by-default view for the "Selected Only" tree — added
        # 2026-10-03, direct request. Only applies when *item* actually
        # belongs to that branch (never "/ [Full Filesystem]", regardless
        # of the checkbox) and the "Recursive" checkbox is checked. Each
        # of these two methods stamps self._view_is_recursive/
        # self._view_folder_recursive itself on entry — deliberately not
        # set here, so this stays the one place that decision is made,
        # not duplicated into every caller.
        #
        # The Media tab's own refresh (below) is only triggered from
        # HERE for the direct-listing branch, which builds the whole
        # model synchronously — by the time this method returns, it's
        # fully populated. _refresh_folder_view_recursive is async
        # (frame-budgeted, like the checked-folders aggregate), so it
        # triggers the Media tab refresh ITSELF, once its own batches
        # actually finish — see that method's own completion branch;
        # calling it here too would just read an empty/partial model.
        if (self._selected_only_recursive_chk is not None
                and self._selected_only_recursive_chk.isChecked()
                and self._tree_item_root_is_selected_only(item)):
            self._refresh_folder_view_recursive()
        else:
            self._refresh_folder_view()
            if self.center_tabs.currentIndex() == 1:
                self._load_media_from_file_model()

        # Offer to process Photos.sqlite the first time a Media folder is opened
        QTimer.singleShot(
            0, partial(self._maybe_offer_photos_processing, folder_path))

    def _inode_col_available(self) -> bool:
        """Whether the "Inode" column can be shown reliably for the current
        archive — delegates to FfsAdapter.inode_trusted (promoted there
        2026-10-16 so ProcessDialog's duplicate-detection shortcut can use
        the exact same, already-proven gate instead of a second copy of
        this logic — see that property's own docstring for the real-
        archive evidence)."""
        return self._adapter.inode_trusted

    def _build_entry_row(self, path: str, has_bundles: bool = False,
                         display_parent: str | None = None,
                         photo_cols: bool = False, exif_cols: bool = False,
                         link_cols: bool = False, inode_cols: bool = False,
                         link_count_cols: bool = False, dup_cols: bool = False,
                         hash_keys: tuple = ()):
        """Return one file-model row tuple for *path*, or None if hidden.

        Single source of truth for building file-browser rows — used by the
        folder view, the refresh path, and the checked-folders aggregate view.

        display_parent — the parent folder's display path, precomputed once
        per folder by callers iterating folder children.  Avoids re-resolving
        GUID segments of the same folder prefix for every row.
        """
        seg = path.rsplit('/', 1)[-1]
        is_folder = path in self.folder_map
        meta = self.full_metadata.get(path, {})
        file_type, grey_row, skip = self._classify_entry(
            path, seg, is_folder, size_hint=meta.get('size', 0))
        if skip:
            return None
        name = seg
        if path in self._nested_virtual_paths:
            name = meta.get('_display_name') or seg
        fc = self._count_files_recursive(path) if is_folder else -1
        cols = self._build_entry_cols(path, name, meta, is_folder, file_type, fc,
                                      display_parent=display_parent, seg=seg)
        if has_bundles:
            cols.append(name if name in self.guid_to_bundle else "")
        if photo_cols:
            info = self._photo_index.get(self._photo_key(path) or '')
            if info:
                # info[1]/info[2] = Taken/Added, raw Cocoa-epoch seconds
                # from photos_metadata.py's own timestamp_fields (never a
                # pre-formatted string) — converted to Unix seconds and
                # formatted per the case's UTC/handset/acquisition setting,
                # same as every other timestamp in this view. Only touched
                # when there's an actual photo record: format_ts('') would
                # otherwise turn a genuinely-blank (non-photo) cell into "---".
                info = list(info)
                info[1] = self.format_ts(float(info[1]) + _APPLE_COCOA_EPOCH_OFFSET) if info[1] else ''
                info[2] = self.format_ts(float(info[2]) + _APPLE_COCOA_EPOCH_OFFSET) if info[2] else ''
                cols.extend(info)
            else:
                cols.extend([''] * len(_PHOTO_HEADERS))
        if exif_cols:
            fields = self._media_exif.get(path)
            if fields:
                dur = fields.get('duration_s')
                w, h = fields.get('width'), fields.get('height')
                orientation = fields.get('orientation')
                cols.extend([
                    media_metadata_scan.taken_display(fields),
                    fields.get('camera', ''),
                    fields.get('gps', ''),
                    media_metadata_scan.format_duration(dur) if dur else '',
                    f"{w}x{h}" if w and h else '',
                    fields.get('software', ''),
                    str(orientation) if orientation else '',
                    self._exif_other_cell(path, fields),
                ])
            else:
                cols.extend([''] * len(_EXIF_HEADERS))
        if link_cols:
            cols.append(_format_attachment_links(self._attachment_links.get(path)))
        if inode_cols:
            cols.append(_format_inode(meta))
        if link_count_cols:
            cols.append(_format_link_count(meta))
        for k in hash_keys:
            cols.append(meta.get(k, ''))
        if dup_cols:
            cols.extend(_format_duplicate_cols(self._duplicate_files.get(path)
                                               or getattr(self, '_possible_duplicates', {}).get(path)))
        return (cols, path, fc, is_folder and not grey_row, grey_row,
                path in self._nested_archive_map or path in self._leveldb_folder_map
                or path in self._embedded_media_containers)

    def _display_name(self, segment: str) -> str:
        """Return the bundle ID for a GUID segment, otherwise the segment itself."""
        return self.guid_to_bundle.get(segment, segment)

    def _display_path(self, path: str) -> str:
        """Replace GUID segments in a full path with bundle IDs for display."""
        # GUID segments always contain '-'; most paths have none to replace.
        if not self.guid_to_bundle or '-' not in path:
            return path
        return '/'.join(self._display_name(seg) for seg in path.split('/'))

    def _strip_archive_prefix(self, path: str) -> str:
        """Strip the archive-format prefix so display paths start from the
        user-partition root (e.g. 'mobile/Containers/...' not
        'filesystem2/mobile/Containers/...')."""
        return self._adapter.strip_display_prefix(path)

    def _classify_entry(self, path: str, name: str, is_folder: bool,
                        size_hint: int | None = None):
        """Return (file_type, grey_row, skip) for one file/folder entry.
        skip=True means the caller should exclude this entry from the view.

        size_hint — the entry's metadata size when the caller already has it.
        Bare directory entries always have size 0, so a non-zero size skips
        the (resolve-heavy) directory-entry probe entirely."""
        if is_folder:
            if path in self._nested_archive_map:
                return 'Archive', False, False  # extracted archive browseable as folder
            if path in self._leveldb_folder_map:
                return 'LevelDB', False, False  # decoded LevelDB, records browseable as folder
            if path in self._embedded_media_containers:
                # A database/plist/web cache record with media found inside:
                # its own type plus "(EM)" (owner request, 2026-10-23), so it
                # stays filterable as a database etc. and is distinguishable
                # from one without embedded media. Browseable as a folder.
                ft = _get_file_type(name)
                if ft == 'Other':
                    ft = self._header_type_overrides.get(path, 'Other')
                return f'{ft} (EM)', False, False
            if self._should_hide_folder(path):
                return None, None, True
            if path in self._metadata_only_folders:
                return "Folder - Metadata Only", True, False
            if self._folder_total_size(path) == 0:
                return "Empty Folder", True, False
            return 'Folder', False, False
        if path in self._nested_virtual_paths:
            ft = _get_file_type(name)
            if ft == 'Other':
                ft = self._header_type_overrides.get(path, 'Other')
            return ft, False, False
        if self._in_zip(path):
            # Directory entries in FORMAT_ZIP_EXTRAS land in zip_ui_paths with
            # their trailing slash stripped — detect them before calling
            # _get_file_type so they never appear as "Other".
            # The size shortcut only until the empty-folder set is ready
            # (_start_empty_folder_scan): a Cellebrite folder has a size.
            if ((self._empty_folder_entries is not None or not size_hint)
                    and self._is_empty_folder_entry(path)):
                if self._hide_empty_folders:
                    return None, None, True
                return "Empty Folder", True, False
            ft = _get_file_type(name)
            if ft == 'Other' and path in self._header_type_overrides:
                ft = self._header_type_overrides[path]
            return ft, False, False
        if self._is_empty_folder_entry(path):
            if self._hide_empty_folders:
                return None, None, True
            return "Empty Folder", True, False
        return "Not in Zip", True, False

    def _build_entry_cols(self, path: str, name: str, meta: dict,
                          is_folder: bool, file_type: str | None, fc: int,
                          display_parent: str | None = None,
                          seg: str | None = None) -> list:
        cols: list = [self._display_name(name)]
        for _, key in self._time_cols:
            if key == 'mtime' and not meta.get('mtime') and meta.get('mtime_local'):
                cols.append(meta['mtime_local'])     # nested DOS time, local
            else:
                cols.append(self.format_ts(meta.get(key)))
        size_val = self._entry_display_size(path, is_folder, meta)
        if display_parent is None:
            disp_path = self._display_path(path)
        else:
            tail = self._display_name(seg if seg is not None else name)
            disp_path = f"{display_parent}/{tail}" if display_parent else tail
        cols += [
            file_type,
            f"{size_val:,}",
            f"{fc:,}" if is_folder else "",
            self._app_for_path(path),
            disp_path,
        ]
        return cols

    def _entry_display_size(self, path: str, is_folder: bool, meta: dict):
        if is_folder and (path not in self._nested_archive_map
                          and path not in self._leveldb_folder_map
                          and path not in self._embedded_media_containers):
            return self._folder_total_size(path)
        return meta.get('size', 0)

    def _app_for_path(self, path: str) -> str:
        """The owning app's bundle id / package name for the new "App"
        column — added 2026-09-27, direct request ("sorted in apps" ->
        confirmed as "add an 'App' column... resolved bundle id/package
        name"). Reuses FfsAdapter.bundle_id_for_path — the SAME
        resolution _display_path's own GUID-substitution already relies
        on — rather than a second, possibly-drifting lookup. Blank for a
        path outside any app container (an OS/system file), never a
        guess."""
        if not self._adapter:
            return ''
        # container_parents once per adapter and folder map, not per row
        key = (id(self._adapter), id(self.folder_map), self.zip_path)
        kept = getattr(self, '_app_parents_kept', None)
        if kept is None or kept[0] != key:
            kept = self._app_parents_kept = (key, self._adapter.container_parents(self.folder_map))
        return self._adapter.bundle_id_for_path(
            path, self.guid_to_bundle, self.folder_map, parents=kept[1]) or ''

    def _new_lazy_model(self, headers: list, build) -> LazySelectionModel:
        """An empty LazySelectionModel for *headers*; build(path) makes a row."""
        is_folder = self.folder_map.__contains__
        metadata = self.full_metadata
        file_size = getattr(metadata, 'get_size', lambda path: metadata.get(path, {}).get('size', 0))

        def path_type(path, folder):
            size = file_size(path) if self._empty_folder_entries is None else 1
            return self._classify_entry(path, path.rsplit('/', 1)[-1], folder, size_hint=size)[0] or ''

        def path_size(path):
            if not is_folder(path):
                return file_size(path)
            return self._entry_display_size(path, True, metadata.get(path, {}))

        def name_cell(path):
            seg = path.rsplit('/', 1)[-1]
            if path in self._nested_virtual_paths:
                seg = metadata.get(path, {}).get('_display_name') or seg
            return self._display_name(seg)

        # F-177: each core column's cell from the path alone, the same text
        # _build_entry_cols writes (the headers start with file_headers:
        # Name, the time columns, Type, Size, Files, App, Path), so a filter,
        # sort or date range over a big selection reads these, not built rows
        path_cols = {0: name_cell}
        format_ts = self.format_ts
        get_value = getattr(metadata, 'get_value',
                            lambda p, k, d=None: (metadata.get(p) or {}).get(k, d))
        for n, (_h, key) in enumerate(self._time_cols, start=1):
            def time_cell(path, key=key):
                v = get_value(path, key)
                if key == 'mtime' and not v:
                    local = get_value(path, 'mtime_local')
                    if local:
                        return local
                return format_ts(v)
            path_cols[n] = time_cell
        base = 1 + len(self._time_cols)
        path_cols[base] = lambda p: path_type(p, is_folder(p))
        path_cols[base + 1] = lambda p: f"{path_size(p):,}"
        path_cols[base + 2] = lambda p: (f"{self._count_files_recursive(p):,}"
                                         if is_folder(p) else "")
        path_cols[base + 3] = self._app_for_path
        path_cols[base + 4] = self._display_path
        if headers[:base + 5] != self.file_headers[:base + 5] or len(self.file_headers) != base + 5:
            path_cols = {}      # not the layout above: build rows, never a wrong cell

        def path_count(path):
            return self._count_files_recursive(path) if is_folder(path) else -1

        return LazySelectionModel(
            headers, build, is_folder, path_type=path_type, path_size=path_size,
            path_text={'Name': name_cell, 'Path': self._display_path},
            path_cols=path_cols, path_count=path_count)

    def _rebuild_file_view_from_checked(self, preserve_filter: bool = False, select_path: str | None = None):
        """The File Browser's view of every ticked folder's files plus the
        files ticked on their own. The selected paths are listed in slices
        on the window thread (_selection_paths), a first page shown at
        once, and rows built as drawn (LazySelectionModel); a sort, filter
        or preset covers every selected path, not the rows loaded so far.

        Replaced the batch loader that built a row for every file before
        sort, filter or export could see it all (2026-11-29, owner): on a
        1.25 million file tick, every file in 13.8 -> 3.8 s, results
        identical. A file ticked on its own whose folder is not ticked is
        listed after the folders (a folder's half tick puts its own files
        in _checked_files); one whose folder is ticked is not listed twice."""
        self._bm_hide_summary()
        checked = set(self._checked_folders)
        files = self._checked_files
        # by folder (FileSelection.parents): no ticked file's folder ticked
        # (the usual case, e.g. User Media) means every one is extra
        if checked.isdisjoint(files.parents):
            extra_files = list(files)
        else:
            extra_files = [f for f in files
                           if (f.rsplit('/', 1)[0] if '/' in f else '') not in checked]
        self._view_path = ""
        self._view_is_recursive = bool(checked or extra_files)
        self._view_folder_recursive = False
        if checked or extra_files:
            self.tree_view.clearSelection()
            self.tree_view.setCurrentIndex(QModelIndex())
        _filter_args = self._current_filter_args() if preserve_filter else None
        previous_model = self.file_model
        sort_column = None
        if preserve_filter and previous_model._sort_col > 0:
            sort_column = previous_model._headers[previous_model._sort_col - 1]
        sort_order = previous_model._sort_order
        has_photos = bool(self._photo_index) and (
            any(self._photo_key(f) for f in checked)
            or any(self._photo_key(f.rsplit('/', 1)[0] if '/' in f else '')
                   for f in extra_files))
        has_exif = bool(self._media_exif)
        has_links = self._has_attachment_links()
        has_inode = self._inode_col_available()
        has_link_count = self._has_link_count_data
        has_dup = bool(self._duplicate_files or getattr(self, '_possible_duplicates', None))
        headers = (self.file_headers + (_PHOTO_HEADERS if has_photos else [])
                  + (_EXIF_HEADERS if has_exif else [])
                  + ([_LINKED_REPORT_HEADER] if has_links else [])
                  + ([_INODE_HEADER] if has_inode else [])
                  + ([_LINK_COUNT_HEADER] if has_link_count else [])
                  + [_META_COL_HEADERS[k] for k in self._meta_col_keys]
                  + ([_DUPLICATE_COUNT_HEADER, _MD5_HEADER] if has_dup else []))
        build = partial(self._build_entry_row, photo_cols=has_photos, exif_cols=has_exif,
                        link_cols=has_links, inode_cols=has_inode,
                        link_count_cols=has_link_count, dup_cols=has_dup,
                        hash_keys=tuple(self._meta_col_keys))
        model = self._new_lazy_model(headers, build)
        self._set_file_model(model)
        my_gen = self._load_gen
        _type_sel   = self._type_filter_selected
        _type_label = self.filter_type_btn.text()
        self._update_filter_columns(headers)
        if preserve_filter:
            self._type_filter_selected = _type_sel
            self.filter_type_btn.setText(_type_label)
        if not checked and not extra_files:
            idx = self.tree_view.currentIndex()
            if idx.isValid():
                self.on_folder_selected(idx)
            else:
                self.table_status_label.setText("0 items")
                self.status_bar.showMessage("No folders selected")
            return
        total_folders, total_extra = len(checked), len(extra_files)
        self.table_status_label.setText("0 items  (listing…)")
        self.status_bar.showMessage(f"Listing the files of {total_folders:,} selected folder(s)…")
        alive = lambda: my_gen == self._load_gen
        # B-80: filter, sort and presets wait for the whole list, and the
        # strip above the table says it is still coming
        self._set_file_listing(True)
        listing_text = f"Loading the files of {total_folders:,} selected folder(s)…"
        self._file_busy_show(listing_text)

        def first_page(paths, dirs, flags):
            model.set_paths(paths, complete=False, dirs=dirs, flags=flags, flag_key=flag_key)
            self.table_status_label.setText(f"{len(paths):,}+ items  (listing…)")

        def listing_progress(done_folders, n_folders, n_paths):
            self._file_busy_show(f"{listing_text}  {n_paths:,} files so far — "
                                 f"filter and sort wait for the full list",
                                 done_folders, n_folders)
            self.table_status_label.setText(f"{n_paths:,}+ items  (listing…)")

        def finish(listed):
            ids, dirs, flags = listed
            self._set_file_listing(False)
            self._file_busy_hide()
            extra_note = f" + {total_extra:,} individually-ticked file(s)" if total_extra else ""
            # before the sort/filter below start: their "Sorting…" stays up
            self.status_bar.showMessage(
                f"{len(ids):,} files from {total_folders:,} selected folder(s){extra_note}")
            if sort_column in headers and model._sort_steps is None:
                model.sort(headers.index(sort_column) + 1, sort_order)
            model.set_paths(ids, complete=True, dirs=dirs, flags=flags, flag_key=flag_key)
            self._set_file_column_widths()
            # whatever the filter bar shows is what the list gets (B-80):
            # text left in it from before the tick was shown, said
            # "(filtered)", and was not applied
            args_now = _filter_args if _filter_args is not None else self._current_filter_args()
            if select_path and (self._active_preset_name or self._filter_is_active(args_now)):
                def _on_filter_done_select(*_):
                    model.filter_done.disconnect(_on_filter_done_select)
                    self._select_file_by_path(select_path)
                model.filter_done.connect(_on_filter_done_select)
            if not self._apply_active_filter(args_now) and select_path:
                self._select_file_by_path(select_path)
            self._apply_column_visibility()
            self._refresh_table_status()
            self._media_follow_file_browser()

        flag_key = getattr(model, '_path_flag_key', None)
        _run_in_slices(self._selection_paths(checked, extra_files, first_page, model._path_flag,
                                             listing_progress),
                       alive, finish)

    def show_table_context_menu(self, point):
        index = self.file_view.indexAt(point)
        if not index.isValid(): return
        if not self.file_view.selectionModel().isSelected(index):
            self.file_view.selectRow(index.row())
        menu = QMenu(self)
        count = len(self.file_view.selectionModel().selectedRows())
        export_act = QAction(f"💾 Export Selected ({count} items)", self)
        export_act.triggered.connect(partial(self.handle_export_request, is_tree=False))
        menu.addAction(export_act)

        source = self.proxy_model.mapToSource(index)
        ui_path = self.file_model.index(source.row(), 0).data(Qt.ItemDataRole.UserRole)

        if ui_path and ui_path not in self.folder_map and self._in_zip(ui_path):
            hex_act = QAction("🔍 Preview in Hex Viewer", self)
            hex_act.triggered.connect(partial(self._load_hex_preview, ui_path))
            menu.addAction(hex_act)

        # Jump to the message/record that references this file as an
        # attachment — added 2026-10-12, direct request: "if a[n]
        # messaging report ha[s] a[n] attachment... right[-]click to
        # see the message." Reuses the pre-existing
        # _art_jump_to_report_row (built for "Interpret as SQL Record"
        # and bookmark row-citation) rather than a new navigation
        # mechanism — see app/db_utils.py's artifact_attachment_links
        # table and app/artifact_db.py's build_attachment_links for
        # where these links come from. A single link jumps directly; 2+
        # (the common real case for a group-MMS attachment shared
        # across several message rows) opens a submenu naming each by
        # its own row_id, since the File Browser cell itself only shows
        # a count, not which specific rows.
        self._add_report_link_actions(menu, [ui_path] if ui_path else [])

        if ui_path and '/' in ui_path:
            parent_path = ui_path.rsplit('/', 1)[0]
            parent_act = QAction("📂 Open Parent Folder in Tree", self)
            parent_act.triggered.connect(partial(self.navigate_tree_to_path, parent_path))
            menu.addAction(parent_act)

        # Filter by this row's dates — same day, or a week centred on it
        row_cols = self.file_model._rows[source.row()][0]
        headers  = self.file_model._headers
        date_opts = [(h, row_cols[headers.index(h)])
                     for h in self._TIME_HEADERS
                     if h in headers and headers.index(h) < len(row_cols)
                     and row_cols[headers.index(h)]]
        if date_opts:
            date_menu = menu.addMenu("📅 Filter by This Date")
            for header, val in date_opts:
                act = date_menu.addAction(f"{header} — same day ({val[:10]})")
                act.triggered.connect(
                    partial(self._filter_by_date, header, val, False))
            date_menu.addSeparator()
            for header, val in date_opts:
                act = date_menu.addAction(f"{header} — same week (±3 days)")
                act.triggered.connect(
                    partial(self._filter_by_date, header, val, True))

        # Go to this file's times on the Timeline, or ±1 day around them
        # (raw metadata times, not the displayed text).
        if ui_path and ui_path not in self.folder_map:
            self._timeline_add_time_menu(menu, self._timeline_file_times(ui_path))

        # Collect file paths from all selected rows for header scan
        _scan_paths = []
        for _idx in self.file_view.selectionModel().selectedRows():
            _src = self.proxy_model.mapToSource(_idx)
            _p = self.file_model.index(_src.row(), 0).data(Qt.ItemDataRole.UserRole)
            if _p and _p not in self.folder_map and self._in_zip(_p):
                _scan_paths.append(_p)
        if _scan_paths and self.zip_path:
            _n = len(_scan_paths)
            menu.addSeparator()
            scan_hdr_act = QAction(
                f"🔬 Scan File Header{'s' if _n > 1 else ''} ({_n})", self)
            scan_hdr_act.triggered.connect(
                partial(self._scan_selected_headers, _scan_paths, primary_path=ui_path))
            menu.addAction(scan_hdr_act)

        # Extract nested archive option — shown for unextracted Archive/Compressed files
        if ui_path and ui_path not in self.folder_map and self._in_zip(ui_path) \
                and ui_path not in self._nested_archive_map and self._case_dir:
            _name = ui_path.rsplit('/', 1)[-1]
            _ft   = _get_file_type(_name)
            if _ft == 'Other':
                _ft = self._header_type_overrides.get(ui_path, 'Other')
            if _is_extractable(_name, _ft):
                menu.addSeparator()
                extract_act = QAction("📦 Extract as Nested Archive", self)
                extract_act.triggered.connect(
                    partial(self._extract_from_context_menu, ui_path))
                menu.addAction(extract_act)

        # Manual, single-file "Search for Embedded Media" — added
        # 2026-09-23, direct request. Shown for ANY real file, regardless
        # of its current Type label — the whole point is a manual re-check
        # of the real header ("just in case wrong ext"), so gating this on
        # the current (possibly wrong) Type would defeat it. Not shown for
        # an already-decoded embedded-media container itself (re-scanning
        # a synthetic child of one makes no sense) or a folder.
        if (ui_path and ui_path not in self.folder_map and self._in_zip(ui_path)
                and ui_path not in self._embedded_media_containers and self._case_dir):
            menu.addSeparator()
            search_media_act = QAction("🔎 Search for Embedded Media", self)
            search_media_act.triggered.connect(
                partial(self._search_embedded_media_for_file, ui_path))
            menu.addAction(search_media_act)

            # Known-noise skip list — added 2026-09-24, direct request.
            # Gated on the SAME cheap (no I/O) candidate check the bulk
            # sweep's own enumeration uses, unlike the action above —
            # adding a plain image/text file to a list that only the
            # embedded-media sweep ever consults would just be noise in
            # the menu, not a real choice.
            import embedded_media_scan as _ems
            if _ems.classify_scan_candidate(ui_path, self._header_type_overrides):
                on_list = embedded_media_skip_list.matches(
                    self._adapter.canonical_app_path(
                        ui_path, self.guid_to_bundle, self.folder_map),
                    platform=self._skip_list_platform())
                skip_act = QAction(
                    "🗑️ Remove from Embedded-Media Skip List" if on_list
                    else "🗑️ Add to Embedded-Media Skip List", self)
                skip_act.triggered.connect(
                    partial(self._toggle_embedded_media_skip_list, ui_path, on_list))
                menu.addAction(skip_act)

        # Bookmarks submenu — paths resolved only when a bookmark action is
        # actually clicked (the callable form), same as the folder tree's own
        # menu. Resolving them here asked the "include subfolders?" question
        # the moment the menu opened whenever the selection held a folder
        # with subfolders (owner report, 2026-10-21: "it does not make sense").
        if self.file_view.selectionModel().selectedRows():
            menu.addSeparator()
            self._bookmark_submenu(menu, self._get_paths_for_bookmark)
        if ui_path:
            self._bm_add_insitu_jumps(menu, ui_path)

        # User Media ignore list — added 2026-09-27, direct request:
        # "i also wa[n]t to be able to select a folder and file [and] be
        # able to remove via [a] right click." Works on the CURRENT
        # multi-row selection (folders and files both — unlike bm_paths
        # above, this deliberately does NOT recurse a folder into its own
        # children first: excluding the folder itself already excludes
        # its whole real subtree via user_media_ignore_list.is_ignored's
        # own prefix match, see that module's docstring).
        ignore_sel_paths = [
            self.file_model.index(
                self.proxy_model.mapToSource(idx).row(), 0
            ).data(Qt.ItemDataRole.UserRole)
            for idx in self.file_view.selectionModel().selectedRows()
        ]
        ignore_sel_paths = [p for p in ignore_sel_paths if p]
        if ignore_sel_paths:
            ignore_entries = user_media_ignore_list.load()
            already_on_list = [
                p for p in ignore_sel_paths
                if user_media_ignore_list.is_ignored(
                    self._canonical_user_media_entry(p), ignore_entries)
            ]
            menu.addSeparator()
            if _load_prefs().get('user_media_ignore_editable', False):
                n = len(ignore_sel_paths)
                add_ignore_act = QAction(
                    f"🚫 Add to User Media Ignore List ({n})", self)
                add_ignore_act.triggered.connect(
                    partial(self._add_to_user_media_ignore_list, ignore_sel_paths))
                menu.addAction(add_ignore_act)
            if already_on_list:
                n = len(already_on_list)
                remove_ignore_act = QAction(
                    f"✅ Remove from User Media Ignore List ({n})", self)
                remove_ignore_act.triggered.connect(
                    partial(self._remove_from_user_media_ignore_list, already_on_list))
                menu.addAction(remove_ignore_act)

        # Research status — single-target only (a mark applies to one artifact)
        if count == 1 and ui_path:
            self._research_menu_action(menu, ui_path)

        menu.exec(self.file_view.viewport().mapToGlobal(point))

    def _on_folder_view_toggled(self, checked: bool):
        self._hide_empty_folders = not checked
        self.folder_view_btn.setText(
            "Hide Empty Folders" if checked else "Show Empty Folders"
        )
        self.reload_tree_entirely()

    def _detect_time_columns(self, ui_metadata: dict) -> list[tuple[str, str]]:
        """Return [(header, meta_key)] for the time columns to show for this archive.

        iOS archives always carry btime (APFS birth time), ctime, and mtime.
        Android archives vary: many only have mtime; show ctime/btime columns
        only when at least one non-zero value is found in the metadata sample.

        Accessed (atime) is sampled the same way for BOTH platforms — added
        2026-10-16, direct request ("i only want the column present if the
        data is present"). Its presence doesn't track platform at all:
        Cellebrite's Android zip-extras format never has it (its UT block's
        atime flag bit claims presence but the stored value is always 0 in
        every real entry checked), while GrayKey Android and both iOS
        formats carry real values."""
        has_atime = any(v.get('atime')
                        for v in islice((v for v in ui_metadata.values() if v), 500))
        if not self._is_android_archive():
            cols = [('Created', 'btime'), ('Changed', 'ctime'), ('Modified', 'mtime')]
            if has_atime:
                cols.append(('Accessed', 'atime'))
            return cols
        # Sample up to 500 metadata dicts to detect which timestamps are present.
        has_ctime = has_btime = False
        for v in islice((v for v in ui_metadata.values() if v), 500):
            has_ctime = has_ctime or bool(v.get('ctime'))
            has_btime = has_btime or bool(v.get('btime'))
            if has_ctime and has_btime:
                break
        cols: list[tuple[str, str]] = []
        if has_btime:
            cols.append(('Created', 'btime'))
        if has_ctime:
            cols.append(('Changed', 'ctime'))
        cols.append(('Modified', 'mtime'))
        if has_atime:
            cols.append(('Accessed', 'atime'))
        return cols

    def _android_shortcuts(self) -> list:
        return evidence_shortcuts.android_shortcuts(self._android_user_data_path)

    def _android_user_labels(self, users) -> dict:
        """{user id: type label} from data/system/users/<id>.xml, cached per
        case; a user whose file can't be read has no label."""
        cache = getattr(self, '_android_user_label_cache', None)
        if cache is None or cache[0] != self._case_dir:
            cache = (self._case_dir, {})
            self._android_user_label_cache = cache
        labels = cache[1]
        for u in users:
            if u not in labels:
                raw = self._read_zip_bytes(f"data/system/users/{u}.xml", max_bytes=1 << 20)
                labels[u] = evidence_shortcuts.user_type_label(raw)
        return labels

    def _show_jump_menu(self):
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if not self._is_android_archive():
            self._build_jump_menu(menu, FORENSIC_SHORTCUTS)
        else:
            # One phone can hold several Android users (work profile,
            # Private Space, secondary users, app clones). The main menu is
            # user 0; every other user found in the extraction gets its own
            # submenu with the same per-user entries, so nothing of theirs
            # is hidden behind the owner's.
            users = evidence_shortcuts.android_users(self.folder_map)
            others = [u for u in users if u != 0]
            if others:
                labels = self._android_user_labels(users)
                info = QAction(evidence_shortcuts.users_summary(users, labels), self)
                info.setEnabled(False)
                menu.addAction(info)
                menu.addSeparator()
            self._build_jump_menu(menu, self._android_shortcuts())
            for u in others:
                menu.addSeparator()
                sub = menu.addMenu(evidence_shortcuts.user_menu_title(u, labels.get(u)))
                sub.setToolTipsVisible(True)
                self._build_jump_menu(sub, evidence_shortcuts.android_shortcuts(user=u))
        self._add_coverage_to_jump_menu(menu)
        menu.exec(self.jump_btn.mapToGlobal(self.jump_btn.rect().bottomLeft()))

    def _add_coverage_to_jump_menu(self, menu) -> None:
        """The OS-coverage warning as the menu's last line, short and red,
        so the menu stays narrow; the full text on hover and on a click."""
        warn = getattr(self, '_os_coverage_menu', None)
        if not warn:
            return
        import html
        short, full = warn
        label = QLabel(f'<a href="detail" style="color: {ERROR_COLOR}; '
                       f'text-decoration: none;">{html.escape(short)}</a>')
        label.setStyleSheet("font-weight: bold; padding: 4px 12px;")
        label.setToolTip(full)
        label.linkActivated.connect(
            lambda _l: (menu.close(), QMessageBox.information(self, "Evidence locations", full)))
        action = QWidgetAction(menu)
        action.setDefaultWidget(label)
        menu.addSeparator()
        menu.addAction(action)

    def _adapt_shortcut_path(self, path: str) -> str:
        """Prefix shortcut paths for iOS GrayKey, where every ui_path starts
        with private/var/.  Android GrayKey paths need no prefix."""
        if self._adapter and not self._is_android_archive():
            return self._adapter.prefix_shortcut(path)
        return path

    def _build_jump_menu(self, menu, items):
        for item in items:
            if item is None:
                menu.addSeparator()
            elif isinstance(item[1], list):
                # "&&": a lone & is a shortcut marker in menu text and was
                # not shown ("Browsing & Web" read "Browsing Web")
                submenu = menu.addMenu(item[0].replace("&", "&&"))
                submenu.setToolTipsVisible(True)
                self._build_jump_menu(submenu, item[1])
            else:
                # Open the first location this extraction has (locations
                # move between OS versions, evidence_shortcuts.py). None
                # found: say so, rather than silently opening the nearest
                # folder that does exist.
                name = item[0].replace("&", "&&")
                cands = evidence_shortcuts.candidates_of(item)
                target = evidence_shortcuts.resolve(
                    cands, self.folder_map, getattr(self, 'full_metadata', None) or {},
                    adapt=self._adapt_shortcut_path,
                    groups=evidence_shortcuts.app_groups(getattr(self, 'guid_to_bundle', None)))
                if target is None:
                    act = QAction(f"{name} — not in this extraction", self)
                    act.setEnabled(False)
                    act.setToolTip(
                        "Looked for: " + ", ".join(self._adapt_shortcut_path(c) for c in cands)
                        + ". Locations can move between OS versions: an extraction "
                          "newer than the ones checked may keep this elsewhere.")
                else:
                    act = QAction(name, self)
                    act.setToolTip(target)
                    act.triggered.connect(
                        lambda _=False, p=target: self.navigate_tree_to_path(p))
                menu.addAction(act)

    def _refresh_folder_view(self, preserve_filter: bool = False, select_path: str | None = None):
        """Rebuild the file model for the currently displayed folder.

        Pass preserve_filter=True when refreshing in-place (e.g. after a
        header scan) so the user's active filter and scroll position are kept.
        Pass select_path to scroll to and re-select a specific row after refresh.
        """
        self._bm_hide_summary()
        if not self._view_path and self._view_path != "":
            return
        folder_path = self._view_path
        self._view_folder_recursive = False
        children = self.folder_map.get(folder_path, [])
        if self._should_apply_selected_only_filter():
            # Folders always stay (they're navigation, not content to
            # hide) — only FILES are filtered down to the ones actually
            # part of the current selection.
            children = [p for p in children
                       if p in self.folder_map or self._path_currently_selected(p)]
        has_bundles = any(p.split('/')[-1] in self.guid_to_bundle for p in children)
        has_photos = bool(self._photo_index) and any(
            (k := self._photo_key(p)) and k in self._photo_index
            for p in children)
        has_exif = bool(self._media_exif)
        has_links = self._has_attachment_links()
        has_inode = self._inode_col_available()
        has_link_count = self._has_link_count_data
        has_dup = bool(self._duplicate_files or getattr(self, '_possible_duplicates', None))
        headers = (self.file_headers + (['UUID'] if has_bundles else [])
                   + (_PHOTO_HEADERS if has_photos else [])
                   + (_EXIF_HEADERS if has_exif else [])
                   + ([_LINKED_REPORT_HEADER] if has_links else [])
                   + ([_INODE_HEADER] if has_inode else [])
                   + ([_LINK_COUNT_HEADER] if has_link_count else [])
                   + [_META_COL_HEADERS[k] for k in self._meta_col_keys]
                   + ([_DUPLICATE_COUNT_HEADER, _MD5_HEADER] if has_dup else []))
        new_model = FileTableModel(headers)
        # _update_filter_columns resets the type selection — save the filter
        # bar state around it when the filter must survive the refresh.
        if preserve_filter:
            _type_sel    = self._type_filter_selected
            _type_label  = self.filter_type_btn.text()
            _scroll_val  = self.file_view.verticalScrollBar().value()
        self._update_filter_columns(headers)

        if preserve_filter:
            self._type_filter_selected = _type_sel
            self.filter_type_btn.setText(_type_label)
        else:
            self.filter_input.clear()
            self.proxy_model.set_filter("", -1)

        batch = []
        disp_parent = self._display_path(folder_path)
        for path in sorted(children):
            row = self._build_entry_row(path, has_bundles, display_parent=disp_parent,
                                        photo_cols=has_photos, exif_cols=has_exif, link_cols=has_links,
                                        inode_cols=has_inode, link_count_cols=has_link_count,
                                        dup_cols=has_dup, hash_keys=self._meta_col_keys)
            if row is not None:
                batch.append(row)
        new_model.append_rows_batch(batch)
        self._set_file_model(new_model)

        # Compute against the new model so column indexes line up. A
        # preset (self._active_preset_name) takes priority and is
        # reapplied on EVERY rebuild regardless of preserve_filter — see
        # _apply_active_filter's own docstring — so this folder-navigate
        # path is where a preset survives "pick Graphics, then click
        # through folders" even though preserve_filter defaults False
        # here (plain navigation has never kept the old plain-filter-bar
        # state, by design; a preset deliberately does).
        _filter_args = self._current_filter_args() if preserve_filter else None
        if select_path and (self._active_preset_name or
                            (_filter_args is not None and self._filter_is_active(_filter_args))):
            def _on_filter_done_select(*_):
                new_model.filter_done.disconnect(_on_filter_done_select)
                self._select_file_by_path(select_path)
            new_model.filter_done.connect(_on_filter_done_select)
        if not self._apply_active_filter(_filter_args):
            if preserve_filter:
                self.file_view.verticalScrollBar().setValue(_scroll_val)
            if select_path:
                self._select_file_by_path(select_path)

        # Resize columns but preserve the splitter position
        splitter_sizes = self.splitter.sizes()
        self._set_file_column_widths()
        self.splitter.setSizes(splitter_sizes)
        self._refresh_table_status()

    def _set_file_column_widths(self) -> None:
        """Every column at the width the examiner last dragged it to, else
        its default (owner, 2026-12-03). Sizing to contents read 250 rows
        per column through Qt, each cell waiting for Python's lock beside
        busy threads: 65 ms idle, 4 s beside three, 31 s on Windows during
        Process Case (B-94); it also undid a dragged width on every load.
        Double-clicking a heading's edge still fits that column."""
        view, fm = self.file_view, self.file_view.fontMetrics()
        self._setting_col_widths = True
        try:
            for i, name in enumerate(self.file_model._headers):
                width = (self._dragged_col_widths.get(name) or self._COL_WIDTHS.get(name)
                         or max(self._COL_WIDTH_OTHER, fm.horizontalAdvance(name) + 32))
                view.setColumnWidth(i + 1, width)      # a hidden one keeps it for later
        finally:
            self._setting_col_widths = False

    def _on_file_column_resized(self, col: int, old: int, new: int) -> None:
        # 0 on either side: a column hidden or shown, not dragged
        if old and new and col and not self._setting_col_widths:
            headers = self.file_model._headers
            if col <= len(headers):
                self._dragged_col_widths[headers[col - 1]] = new

    def _refresh_folder_view_recursive(self, preserve_filter: bool = False,
                                       select_path: str | None = None) -> None:
        """Like _refresh_folder_view, but populates the table with every
        FILE recursively under self._view_path (that folder plus every
        subfolder's own files), not just its direct children — used by
        on_folder_selected when navigating within the "Selected Only"
        tree with the "Recursive" checkbox checked (the default; added
        2026-10-03, direct request). The same LazySelectionModel as
        _rebuild_file_view_from_checked: the whole list at once, rows built
        as they are drawn. It used to add rows in batches and redraw the
        table after each: beside busy background threads 10,000 files took
        20 s with 4 s freezes (B-97).

        self._view_path keeps pointing at the one real folder being
        shown (unlike the checked-folders aggregate, which clears it) —
        a per-folder saved column layout and "Save for this folder" both
        still apply normally (see _current_folder_config/
        _show_columns_dialog, neither gated on this method at all, only
        on self._view_is_recursive, which this never touches). Only
        self._view_folder_recursive distinguishes this from a direct
        listing, for the few callers (see _refresh_current_file_view)
        that need to re-render in place after something else changes
        (a header scan, the photo index finishing) without losing the
        recursive scope."""
        self._bm_hide_summary()
        if not self._view_path and self._view_path != "":
            return
        folder_path = self._view_path
        self._view_folder_recursive = True

        files = sorted(self._collect_files_recursive(folder_path))
        if self._should_apply_selected_only_filter():
            # a file's ticked ancestors are its folder's: asked once per
            # folder, not per file (1-4 s on the window thread, B-97)
            chosen, under = self._checked_files, {}
            kept = []
            for p in files:
                folder = p.rsplit('/', 1)[0] if '/' in p else ''
                ok = under.get(folder)
                if ok is None:
                    ok = under[folder] = (self._ancestor_checked_state(p)
                                          == Qt.CheckState.Checked)
                if ok or p in chosen or p in self._checked_folders:
                    kept.append(p)
            files = kept
        has_bundles = any(p.split('/')[-1] in self.guid_to_bundle for p in files)
        has_photos = bool(self._photo_index) and any(
            (k := self._photo_key(p)) and k in self._photo_index
            for p in files)
        has_exif = bool(self._media_exif)
        has_links = self._has_attachment_links()
        has_inode = self._inode_col_available()
        has_link_count = self._has_link_count_data
        has_dup = bool(self._duplicate_files or getattr(self, '_possible_duplicates', None))
        headers = (self.file_headers + (['UUID'] if has_bundles else [])
                   + (_PHOTO_HEADERS if has_photos else [])
                   + (_EXIF_HEADERS if has_exif else [])
                   + ([_LINKED_REPORT_HEADER] if has_links else [])
                   + ([_INODE_HEADER] if has_inode else [])
                   + ([_LINK_COUNT_HEADER] if has_link_count else [])
                   + [_META_COL_HEADERS[k] for k in self._meta_col_keys]
                   + ([_DUPLICATE_COUNT_HEADER, _MD5_HEADER] if has_dup else []))
        new_model = self._new_lazy_model(headers, lambda path: self._build_entry_row(
            path, has_bundles, photo_cols=has_photos, exif_cols=has_exif,
            link_cols=has_links, inode_cols=has_inode, link_count_cols=has_link_count,
            dup_cols=has_dup, hash_keys=self._meta_col_keys))

        if preserve_filter:
            _type_sel   = self._type_filter_selected
            _type_label = self.filter_type_btn.text()
            _scroll_val = self.file_view.verticalScrollBar().value()
        self._update_filter_columns(headers)
        if preserve_filter:
            self._type_filter_selected = _type_sel
            self.filter_type_btn.setText(_type_label)
        else:
            self.filter_input.clear()
            self.proxy_model.set_filter("", -1)

        self._set_file_model(new_model)

        _filter_args = self._current_filter_args() if preserve_filter else None

        # less what _build_entry_row hides (as _selection_paths does)
        empty = self._empty_folder_entries
        if empty is None:
            files = [p for p in files if not self._classify_entry(
                p, p.rsplit('/', 1)[-1], False,
                size_hint=self.full_metadata.get(p, {}).get('size', 0))[2]]
        elif self._hide_empty_folders:
            files = [p for p in files
                     if p not in empty or p in self._nested_virtual_paths]
        new_model.set_paths(files, complete=True)
        splitter_sizes = self.splitter.sizes()
        self._set_file_column_widths()
        self.splitter.setSizes(splitter_sizes)
        if select_path and (self._active_preset_name or
                            (_filter_args is not None and self._filter_is_active(_filter_args))):
            def _on_filter_done_select(*_):
                new_model.filter_done.disconnect(_on_filter_done_select)
                self._select_file_by_path(select_path)
            new_model.filter_done.connect(_on_filter_done_select)
        if not self._apply_active_filter(_filter_args):
            if preserve_filter:
                self.file_view.verticalScrollBar().setValue(_scroll_val)
            if select_path:
                self._select_file_by_path(select_path)
        self._apply_column_visibility()
        self._refresh_table_status()
        self.status_bar.showMessage(f"{len(files):,} files")
        # The Media tab, if it is on screen, shows this folder: always, as
        # this is only reached by opening a folder (or drawing it again),
        # so it leaves the Embedded Media / User Media views.
        if self.center_tabs.currentIndex() == 1:
            self._media_showing_embedded = self._media_showing_user_only = False
            if self._file_browser_settling():
                self._media_show_waiting()
            else:
                self._load_media_from_file_model()

    def _refresh_current_file_view(self, preserve_filter: bool = False,
                                   select_path: str | None = None) -> None:
        """Re-renders whatever the File Browser is currently showing —
        the checked-folders aggregate, a recursively-viewed single
        folder, or an ordinary single-folder direct listing — picking
        the right one of the three refresh methods rather than every
        caller re-deriving which applies. Added 2026-10-03 alongside the
        "Selected Only" tree's own recursive-by-default view; replaces
        several call sites that previously only ever distinguished the
        first and last of these three (a plain `if self._view_is_
        recursive: ... else: _refresh_folder_view(...)`), which would
        have silently shown the checked-folders aggregate's refresh
        method correctly but had no third branch for this one."""
        if self._view_is_recursive:
            self._rebuild_file_view_from_checked(
                preserve_filter=preserve_filter, select_path=select_path)
        elif self._view_folder_recursive and self._view_path:
            self._refresh_folder_view_recursive(
                preserve_filter=preserve_filter, select_path=select_path)
        else:
            self._refresh_folder_view(
                preserve_filter=preserve_filter, select_path=select_path)
