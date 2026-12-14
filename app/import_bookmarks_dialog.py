"""Import Bookmarks (ImportBookmarksWorker, ImportBookmarksDialog): a spreadsheet's paths or hashes matched to archive files and bookmarked; reading and normalising is spreadsheet_import.py. Moved from ffs-explorer.py."""
import json
import off_window
import os
import spreadsheet_import
from contextlib import closing
from db_utils import _open_results_db, get_or_create_bookmark_group, save_bookmark_entries
from dialog_helpers import button_row, note_label, show_item_checkboxes
from process_stages import _build_cached_zip_view
from PySide6.QtCore import QSettings as _QSettings, QThread, Qt, Signal
from PySide6.QtWidgets import QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem, QVBoxLayout

_SETTINGS_ORG = "KlasScripts"
_SETTINGS_APP = "FFS Explorer"


class ImportBookmarksWorker(QThread):
    """Runs one "Import Bookmarks…" pass in the background: for every
    spreadsheet row, normalizes the path/hash columns, looks the path up
    in the FFS, re-hashes the FILE'S OWN BYTES from the archive, and only
    bookmarks it when that hash matches the spreadsheet's — the row's own
    hash column is evidence to VERIFY against, never trusted as a label.
    Added 2026-10-07, direct request to import a spreadsheet of known
    hashes+paths (e.g. a ProjectVic CAID differences/export report) and
    bookmark whichever rows genuinely verify against this archive.

    Owns its own independent CachedZipView (never the GUI's shared
    self._zip_handle) — same standing convention every other background
    worker in this file already follows (EmbeddedMediaScanWorker,
    KeywordSearchWorker, ...).

    Group-per-bookmark-value, not a single imported group — direct
    choice when this was scoped: each distinct value from the chosen
    bookmark-value column (or the one fixed value, if that mode was
    picked instead) becomes/reuses its own bookmark group (via
    get_or_create_bookmark_group), so results land organized the same
    way the source spreadsheet already organized them (e.g. a ProjectVic
    STATUS column's distinct values). A row whose value column is blank
    falls back to *default_group_name* rather than being silently
    dropped — a verified hash match is real evidence; a missing label
    shouldn't be the reason it never gets bookmarked.

    REAL BUG fixed 2026-10-10, direct report ("worked great" with a
    combined path+filename column, "did not work" with them separate —
    confirmed against a real Griffeye case-analysis export, whose own
    "File Path" column holds only the containing directory): the
    matching ui_path used to come from filepath_col ALONE — filename_col
    was only ever read for display_name. With filename_col set, the two
    are now joined (spreadsheet_import.combine_filepath_and_filename)
    BEFORE normalization, so the path actually points at the file being
    verified, not its containing folder."""
    progress      = Signal(int, int, str)   # (index, total, current ui_path or '')
    finished_import = Signal(dict)          # summary — see run()'s own tail

    def __init__(self, zip_path: str, case_dir: str, ffs_adapter, rows: list,
                archive_basename: str, hash_col: int, hash_algo: str,
                filepath_col: int, filename_col: int | None,
                bookmark_col: int | None, fixed_bookmark_value: str,
                default_group_name: str, allowed_values: set | None = None,
                strip_parent_folder: bool = False, parent=None):
        super().__init__(parent)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._adapter = ffs_adapter
        self._rows = rows
        self._archive_basename = archive_basename
        self._hash_col = hash_col
        self._hash_algo = hash_algo
        self._filepath_col = filepath_col
        self._filename_col = filename_col
        self._bookmark_col = bookmark_col
        self._fixed_bookmark_value = fixed_bookmark_value.strip()
        self._default_group_name = default_group_name
        self._strip_parent_folder = strip_parent_folder
        # Restricts which bookmark-column VALUES get imported at all —
        # e.g. only "Evidence - Videos" out of several distinct values
        # present in the column — direct request, 2026-10-07. None (the
        # common case) means no filtering, every verified match gets
        # bookmarked. Only ever set in "From a column" mode — a fixed
        # value has nothing to filter between.
        self._allowed_values = allowed_values

    def run(self):
        import spreadsheet_import as si

        z = _build_cached_zip_view(self._zip_path, self._case_dir)
        if z is None:
            self.finished_import.emit({'error': 'Local .zcd cache not available'})
            return

        total = len(self._rows)
        groups: dict[str, list[tuple[str, str]]] = {}
        n_matched = n_hash_mismatch = n_not_found = n_missing_data = n_group_excluded = 0
        pace = off_window.Pace()

        for i, row in enumerate(self._rows):
            if self.isInterruptionRequested():
                break
            raw_hash = row[self._hash_col] if self._hash_col < len(row) else ''
            raw_path = row[self._filepath_col] if self._filepath_col < len(row) else ''
            expected_hash = si.normalize_hash(raw_hash)
            if not expected_hash or not raw_path.strip():
                n_missing_data += 1
                if pace.due():
                    self.progress.emit(i, total, '')
                continue
            if self._filename_col is not None and self._filename_col < len(row):
                raw_path = si.combine_filepath_and_filename(raw_path, row[self._filename_col])
            ui_path = si.normalize_ffs_path(raw_path, self._archive_basename,
                                            strip_parent_folder=self._strip_parent_folder)
            if pace.due():
                self.progress.emit(i, total, ui_path)
            if not ui_path:
                n_missing_data += 1
                continue
            if self._bookmark_col is not None and self._bookmark_col < len(row) and row[self._bookmark_col].strip():
                bookmark_value = row[self._bookmark_col].strip()
            else:
                bookmark_value = self._fixed_bookmark_value or self._default_group_name
            # Checked BEFORE the archive read/hash below — skipping an
            # excluded row early avoids hashing a (possibly large) file
            # the examiner has already said they don't want bookmarked.
            if self._allowed_values is not None and bookmark_value not in self._allowed_values:
                n_group_excluded += 1
                continue
            # Try the straightforward normalized path first, then any
            # iOS-specific fallback shape (see ios_path_candidates' own
            # docstring — a real tool's raw path can spell out
            # "private/var/mobile/..." literally, which this app's own
            # ui_path convention already collapses to "mobile/...").
            # Whichever candidate actually resolves is what gets
            # bookmarked — ui_path is updated to match, so the saved
            # entry points at the path this app itself recognizes, not
            # whichever guess happened to be tried first.
            data = None
            for candidate in si.ios_path_candidates(ui_path):
                try:
                    physical = self._adapter.resolve(candidate)
                    data = z.open(physical).read()
                except Exception:
                    data = None
                if data is not None:
                    ui_path = candidate
                    break
            if data is None:
                n_not_found += 1
                continue
            actual_hash = si.compute_hash(data, self._hash_algo)
            if actual_hash != expected_hash:
                n_hash_mismatch += 1
                continue
            n_matched += 1
            if self._filename_col is not None and self._filename_col < len(row) and row[self._filename_col].strip():
                display_name = row[self._filename_col].strip()
            else:
                display_name = os.path.basename(ui_path)
            groups.setdefault(bookmark_value, []).append((ui_path, display_name))

        self.progress.emit(total, total, '')

        group_summaries = []
        if groups and self._case_dir:
            try:
                with closing(_open_results_db(self._case_dir)) as db:
                    for name, entries in groups.items():
                        group_id = get_or_create_bookmark_group(db, name)
                        save_bookmark_entries(db, group_id, entries)
                        group_summaries.append({'name': name, 'count': len(entries)})
            except Exception as e:
                self.finished_import.emit({'error': f'Could not save bookmarks: {e}'})
                return

        self.finished_import.emit({
            'total': total, 'matched': n_matched,
            'hash_mismatch': n_hash_mismatch, 'not_found': n_not_found,
            'missing_data': n_missing_data, 'group_excluded': n_group_excluded,
            'groups': group_summaries,
        })


class ImportBookmarksDialog(QDialog):
    """"Import Bookmarks…" — pick a CSV/XLSX hash list, map its columns
    (hash + algorithm, filepath, optional separate filename, bookmark
    value), preview the mapping against the file's own first few rows,
    then run ImportBookmarksWorker. See that class's own docstring for
    the matching/bookmarking design."""

    def __init__(self, window, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import Bookmarks…")
        self.setMinimumWidth(640)
        self._window = window
        self._file_path: str | None = None
        self._headers: list[str] = []
        self._rows: list[list[str]] = []
        self._worker: ImportBookmarksWorker | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        file_row = QHBoxLayout()
        self._file_label = QLabel("No file selected.")
        self._file_label.setWordWrap(True)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse)
        file_row.addWidget(self._file_label, 1)
        file_row.addWidget(browse_btn)
        layout.addLayout(file_row)
        layout.addWidget(note_label(
            "Each row is matched by filepath, then CONFIRMED by re-hashing "
            "that file's own bytes from this archive — only a verified "
            "match is bookmarked. CSV or XLSX only."))

        # Saved column-mapping presets, by spreadsheet "type" (e.g.
        # "Griffeye") — added 2026-10-10, direct request: re-selecting
        # the same columns every time for a tool that always exports the
        # same shape is pure repetition. Stored by COLUMN NAME, not
        # index/position, under QSettings key 'import_bookmarks_presets'
        # (same JSON-in-QSettings convention as folder_column_configs) —
        # see _apply_preset/_save_preset for the full read/write/apply
        # logic, and _browse for the auto-apply-on-load behavior.
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Preset:"))
        self._preset_combo = QComboBox()
        self._preset_combo.addItem("(None)")
        self._preset_combo.currentIndexChanged.connect(self._on_preset_combo_changed)
        preset_row.addWidget(self._preset_combo, 1)
        self._preset_save_btn = QPushButton("Save As Preset…")
        self._preset_save_btn.setEnabled(False)
        self._preset_save_btn.clicked.connect(self._save_preset)
        preset_row.addWidget(self._preset_save_btn)
        self._preset_delete_btn = QPushButton("Delete Preset")
        self._preset_delete_btn.setEnabled(False)
        self._preset_delete_btn.clicked.connect(self._delete_preset)
        preset_row.addWidget(self._preset_delete_btn)
        layout.addLayout(preset_row)
        self._refresh_preset_combo()

        self._mapping_box = QGroupBox("Column Mapping")
        self._mapping_box.setEnabled(False)
        form = QFormLayout(self._mapping_box)

        self._hash_combo = QComboBox()
        form.addRow("Hash column:", self._hash_combo)
        self._hash_type_combo = QComboBox()
        self._hash_type_combo.addItems(list(spreadsheet_import.HASH_ALGORITHMS.keys()))
        form.addRow("Hash type:", self._hash_type_combo)
        self._filepath_combo = QComboBox()
        form.addRow("Filepath column:", self._filepath_combo)
        self._strip_parent_folder_check = QCheckBox("Remove parent folder from Filepath")
        self._strip_parent_folder_check.setToolTip(
            "Some tools (e.g. Griffeye) prefix every path with the folder "
            "the FFS zip itself was sitting in on disk, on top of the "
            "zip's own filename — e.g. \"CaseFolder\\EXTRACTION_FFS.zip\\"
            "data\\...\". Check this to strip that extra leading folder "
            "too. The preview below updates live so you can confirm the "
            "result before running.")
        self._strip_parent_folder_check.toggled.connect(self._update_preview)
        form.addRow("", self._strip_parent_folder_check)

        filename_row = QHBoxLayout()
        self._filename_check = QCheckBox("Filename is its own column:")
        self._filename_check.toggled.connect(self._on_filename_toggled)
        self._filename_combo = QComboBox()
        self._filename_combo.setEnabled(False)
        filename_row.addWidget(self._filename_check)
        filename_row.addWidget(self._filename_combo, 1)
        form.addRow(filename_row)
        form.addRow(note_label(
            "Unchecked: the filename is read from the end of the filepath column."))

        self._bookmark_col_radio = QRadioButton("From a column:")
        self._bookmark_fixed_radio = QRadioButton("One fixed value for every row:")
        self._bookmark_fixed_radio.setChecked(True)
        bm_group = QButtonGroup(self)
        bm_group.addButton(self._bookmark_col_radio)
        bm_group.addButton(self._bookmark_fixed_radio)
        self._bookmark_col_combo = QComboBox()
        self._bookmark_col_combo.setEnabled(False)
        self._bookmark_col_radio.toggled.connect(self._bookmark_col_combo.setEnabled)
        self._bookmark_fixed_edit = QLineEdit("Imported")
        self._bookmark_fixed_radio.toggled.connect(self._bookmark_fixed_edit.setEnabled)
        bm_col_row = QHBoxLayout()
        bm_col_row.addWidget(self._bookmark_col_radio)
        bm_col_row.addWidget(self._bookmark_col_combo, 1)
        bm_fixed_row = QHBoxLayout()
        bm_fixed_row.addWidget(self._bookmark_fixed_radio)
        bm_fixed_row.addWidget(self._bookmark_fixed_edit, 1)
        form.addRow("Bookmark group name:", bm_col_row)
        form.addRow("", bm_fixed_row)
        form.addRow(note_label(
            "Each distinct value becomes (or reuses) its own bookmark group."))

        # Which distinct values (from the bookmark column) to actually
        # import — only meaningful in "From a column" mode, since "One
        # fixed value" only ever has the one value. Added 2026-10-07,
        # direct request: import only specific groups (e.g. only
        # "Evidence - Videos" out of several distinct STATUS/CATEGORY
        # values present in the sheet), not an all-or-nothing run.
        self._group_values_box = QGroupBox("Which values to import")
        self._group_values_box.setEnabled(False)
        gv_layout = QVBoxLayout(self._group_values_box)
        gv_btn_row = QHBoxLayout()
        gv_select_all = QPushButton("Select All")
        gv_select_all.clicked.connect(lambda: self._set_all_group_values_checked(True))
        gv_select_none = QPushButton("Select None")
        gv_select_none.clicked.connect(lambda: self._set_all_group_values_checked(False))
        gv_btn_row.addWidget(gv_select_all)
        gv_btn_row.addWidget(gv_select_none)
        gv_btn_row.addStretch()
        gv_layout.addLayout(gv_btn_row)
        self._group_values_list = QListWidget()
        show_item_checkboxes(self._group_values_list)
        self._group_values_list.setMaximumHeight(120)
        gv_layout.addWidget(self._group_values_list)
        form.addRow(self._group_values_box)

        for combo in (self._hash_combo, self._filepath_combo, self._filename_combo,
                     self._bookmark_col_combo):
            combo.currentIndexChanged.connect(self._update_preview)
        self._bookmark_col_combo.currentIndexChanged.connect(self._refresh_group_values_list)
        self._bookmark_col_radio.toggled.connect(self._refresh_group_values_list)

        layout.addWidget(self._mapping_box)

        layout.addWidget(QLabel("Preview (first 5 rows):"))
        self._preview_table = QTableWidget(0, 4)
        self._preview_table.setHorizontalHeaderLabels(
            ["Hash", "Filepath", "Filename", "Bookmark Group"])
        self._preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._preview_table.setMaximumHeight(160)
        layout.addWidget(self._preview_table)

        self._progress_label = QLabel("")
        layout.addWidget(self._progress_label)
        self._progress_bar = QProgressBar()
        self._progress_bar.setVisible(False)
        layout.addWidget(self._progress_bar)

        btn_row, self._cancel_btn, self._run_btn = button_row(
            self, ok_text="Run Import", on_ok=self._run_import)
        self._run_btn.setEnabled(False)
        layout.addLayout(btn_row)

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Spreadsheet", "", "Spreadsheets (*.csv *.xlsx)")
        if not path:
            return
        try:
            headers, rows = spreadsheet_import.read_spreadsheet(path)
        except Exception as e:
            QMessageBox.critical(self, "Import Bookmarks", f"Couldn't read this file:\n{e}")
            return
        if not headers or not rows:
            QMessageBox.critical(self, "Import Bookmarks",
                                 "This file has no header row, or no data rows.")
            return
        self._file_path = path
        self._headers = headers
        self._rows = rows
        self._file_label.setText(f"{os.path.basename(path)} — {len(rows):,} rows")
        self._bookmark_fixed_edit.setText(f"Imported — {os.path.basename(path)}")
        for combo in (self._hash_combo, self._filepath_combo, self._filename_combo,
                     self._bookmark_col_combo):
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(headers)
            combo.blockSignals(False)
        self._mapping_box.setEnabled(True)
        self._run_btn.setEnabled(True)
        self._preset_save_btn.setEnabled(True)
        self._refresh_group_values_list()
        self._update_preview()
        # Auto-apply a saved preset when exactly one of them is a clean
        # fit for this file's own headers — e.g. opening another
        # Griffeye export after having saved a "Griffeye" preset once
        # already. More than one fit, or none, leaves column mapping as
        # freshly reset (every combo defaults to its first item) and the
        # preset combo on "(None)", same as before this feature existed
        # — ambiguous auto-selection would be worse than just asking.
        presets = self._load_presets()
        fitting = [name for name, cfg in presets.items() if self._preset_fits_headers(cfg)]
        if len(fitting) == 1:
            idx = self._preset_combo.findText(fitting[0])
            if idx >= 0:
                self._preset_combo.setCurrentIndex(idx)   # triggers _on_preset_combo_changed

    def _on_filename_toggled(self, checked: bool):
        self._filename_combo.setEnabled(checked)
        self._update_preview()

    def _refresh_group_values_list(self):
        """Repopulate the "Which values to import" checklist with every
        distinct, non-blank value currently in the chosen bookmark
        column — only when "From a column" mode is selected; cleared and
        disabled otherwise, since "One fixed value" has nothing to
        choose between. Previously-checked values are preserved across a
        refresh (e.g. switching to a different column and back) by
        name, not position."""
        previously_checked = {
            self._group_values_list.item(i).text()
            for i in range(self._group_values_list.count())
            if self._group_values_list.item(i).checkState() == Qt.CheckState.Checked
        }
        had_any_items = self._group_values_list.count() > 0
        self._group_values_list.clear()
        if not self._bookmark_col_radio.isChecked() or not self._rows:
            self._group_values_box.setEnabled(False)
            return
        self._group_values_box.setEnabled(True)
        bm_i = self._bookmark_col_combo.currentIndex()
        if bm_i < 0:
            return
        values = sorted({row[bm_i].strip() for row in self._rows
                        if bm_i < len(row) and row[bm_i].strip()})
        for value in values:
            item = QListWidgetItem(value)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = value in previously_checked if had_any_items else True
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self._group_values_list.addItem(item)

    def _set_all_group_values_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._group_values_list.count()):
            self._group_values_list.item(i).setCheckState(state)

    # ── Saved presets ────────────────────────────────────────────────

    def _load_presets(self) -> dict:
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        raw = s.value('import_bookmarks_presets', '', type=str)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_presets(self, presets: dict) -> None:
        s = _QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        s.setValue('import_bookmarks_presets', json.dumps(presets))

    def _refresh_preset_combo(self) -> None:
        presets = self._load_presets()
        self._preset_combo.blockSignals(True)
        self._preset_combo.clear()
        self._preset_combo.addItem("(None)")
        self._preset_combo.addItems(sorted(presets.keys()))
        self._preset_combo.blockSignals(False)

    def _preset_fits_headers(self, cfg: dict) -> bool:
        """True when every column name this preset needs is actually
        present in self._headers — the test used both for auto-applying
        a preset on file load (_browse) and for deciding whether a
        manually-picked preset can actually be applied at all."""
        required = [cfg.get('hash_col', ''), cfg.get('filepath_col', '')]
        if cfg.get('filename_separate'):
            required.append(cfg.get('filename_col', ''))
        if cfg.get('bookmark_mode') == 'column':
            required.append(cfg.get('bookmark_col', ''))
        return all(name and name in self._headers for name in required)

    def _apply_preset(self, cfg: dict) -> None:
        """Applies a saved preset's column mapping to the current combos
        — BY COLUMN NAME, not index/position, since the whole point is
        reusing a mapping across different files of the same "type"
        whose columns may not be in the same order every export. A
        column name the preset expects but this file doesn't have is
        silently left at whatever that combo already showed — best-
        effort, not an error, since _preset_fits_headers already gates
        whether this gets called at all for the auto-apply path; a
        manually-picked preset that doesn't fully fit still applies
        whatever DOES match rather than refusing outright."""
        def _set_combo_by_name(combo: QComboBox, name: str) -> None:
            idx = combo.findText(name)
            if idx >= 0:
                combo.setCurrentIndex(idx)

        _set_combo_by_name(self._hash_combo, cfg.get('hash_col', ''))
        _set_combo_by_name(self._hash_type_combo, cfg.get('hash_type', ''))
        _set_combo_by_name(self._filepath_combo, cfg.get('filepath_col', ''))
        self._filename_check.setChecked(bool(cfg.get('filename_separate')))
        if cfg.get('filename_separate'):
            _set_combo_by_name(self._filename_combo, cfg.get('filename_col', ''))
        self._strip_parent_folder_check.setChecked(bool(cfg.get('strip_parent_folder')))
        if cfg.get('bookmark_mode') == 'column':
            self._bookmark_col_radio.setChecked(True)
            _set_combo_by_name(self._bookmark_col_combo, cfg.get('bookmark_col', ''))
        else:
            self._bookmark_fixed_radio.setChecked(True)
            if cfg.get('bookmark_fixed'):
                self._bookmark_fixed_edit.setText(cfg['bookmark_fixed'])
        self._refresh_group_values_list()
        self._update_preview()

    def _current_mapping_as_preset_dict(self) -> dict:
        return {
            'hash_col': self._hash_combo.currentText(),
            'hash_type': self._hash_type_combo.currentText(),
            'filepath_col': self._filepath_combo.currentText(),
            'filename_separate': self._filename_check.isChecked(),
            'filename_col': (self._filename_combo.currentText()
                            if self._filename_check.isChecked() else ''),
            'strip_parent_folder': self._strip_parent_folder_check.isChecked(),
            'bookmark_mode': 'column' if self._bookmark_col_radio.isChecked() else 'fixed',
            'bookmark_col': (self._bookmark_col_combo.currentText()
                            if self._bookmark_col_radio.isChecked() else ''),
            'bookmark_fixed': (self._bookmark_fixed_edit.text()
                               if self._bookmark_fixed_radio.isChecked() else ''),
        }

    def _on_preset_combo_changed(self, index: int) -> None:
        name = self._preset_combo.currentText()
        self._preset_delete_btn.setEnabled(index > 0)
        if index <= 0 or not self._headers:
            return
        presets = self._load_presets()
        cfg = presets.get(name)
        if cfg is not None:
            self._apply_preset(cfg)

    def _save_preset(self) -> None:
        if not self._headers:
            return
        name, ok = QInputDialog.getText(
            self, "Save As Preset", "Preset name (e.g. the tool that exported this sheet):")
        name = name.strip()
        if not ok or not name:
            return
        presets = self._load_presets()
        presets[name] = self._current_mapping_as_preset_dict()
        self._save_presets(presets)
        self._refresh_preset_combo()
        idx = self._preset_combo.findText(name)
        if idx >= 0:
            self._preset_combo.blockSignals(True)
            self._preset_combo.setCurrentIndex(idx)
            self._preset_combo.blockSignals(False)
            self._preset_delete_btn.setEnabled(True)

    def _delete_preset(self) -> None:
        name = self._preset_combo.currentText()
        if self._preset_combo.currentIndex() <= 0:
            return
        if QMessageBox.question(
                self, "Delete Preset", f'Delete the saved preset "{name}"?'
                ) != QMessageBox.StandardButton.Yes:
            return
        presets = self._load_presets()
        presets.pop(name, None)
        self._save_presets(presets)
        self._refresh_preset_combo()

    def _update_preview(self):
        if not self._rows:
            return
        archive_basename = os.path.basename(self._window.zip_path) if self._window.zip_path else ''
        hash_i = self._hash_combo.currentIndex()
        path_i = self._filepath_combo.currentIndex()
        name_i = self._filename_combo.currentIndex() if self._filename_check.isChecked() else -1
        bm_i = self._bookmark_col_combo.currentIndex() if self._bookmark_col_radio.isChecked() else -1
        strip_parent = self._strip_parent_folder_check.isChecked()
        preview_rows = self._rows[:5]
        self._preview_table.setRowCount(len(preview_rows))
        for r, row in enumerate(preview_rows):
            h = spreadsheet_import.normalize_hash(row[hash_i]) if 0 <= hash_i < len(row) else ''
            raw_path = row[path_i] if 0 <= path_i < len(row) else ''
            if name_i >= 0 and name_i < len(row):
                raw_path = spreadsheet_import.combine_filepath_and_filename(raw_path, row[name_i])
            ui_path = (spreadsheet_import.normalize_ffs_path(
                raw_path, archive_basename, strip_parent_folder=strip_parent)
                if raw_path else '')
            if name_i >= 0 and name_i < len(row) and row[name_i].strip():
                fname = row[name_i].strip()
            else:
                fname = os.path.basename(ui_path) if ui_path else ''
            if bm_i >= 0 and bm_i < len(row) and row[bm_i].strip():
                bm = row[bm_i].strip()
            else:
                bm = self._bookmark_fixed_edit.text().strip()
            for col, text in enumerate((h, ui_path, fname, bm)):
                self._preview_table.setItem(r, col, QTableWidgetItem(text))

    def _run_import(self):
        if not self._window.zip_path:
            QMessageBox.critical(self, "Import Bookmarks", "No archive is loaded.")
            return
        hash_i = self._hash_combo.currentIndex()
        path_i = self._filepath_combo.currentIndex()
        name_i = self._filename_combo.currentIndex() if self._filename_check.isChecked() else None
        bm_i = self._bookmark_col_combo.currentIndex() if self._bookmark_col_radio.isChecked() else None
        hash_algo = spreadsheet_import.HASH_ALGORITHMS[self._hash_type_combo.currentText()]
        archive_basename = os.path.basename(self._window.zip_path)
        default_group_name = self._bookmark_fixed_edit.text().strip() or "Imported"

        # Only filter by the checklist when the examiner has actually
        # narrowed it down (unchecked at least one value) — if every
        # listed value is still checked (the untouched default), import
        # everything unfiltered, same as before this feature existed.
        # Otherwise a row whose bookmark-column cell is BLANK (which
        # falls back to default_group_name, a name that can never appear
        # in this checklist) would start silently getting skipped the
        # moment the sheet has any blank cells at all, even though the
        # examiner never asked to narrow anything down.
        allowed_values = None
        if bm_i is not None and self._group_values_list.count() > 0:
            checked = {self._group_values_list.item(i).text()
                      for i in range(self._group_values_list.count())
                      if self._group_values_list.item(i).checkState() == Qt.CheckState.Checked}
            if len(checked) < self._group_values_list.count():
                allowed_values = checked

        self._mapping_box.setEnabled(False)
        self._run_btn.setEnabled(False)
        self._cancel_btn.setText("Cancel")
        self._progress_bar.setVisible(True)
        self._progress_bar.setRange(0, len(self._rows))

        self._worker = ImportBookmarksWorker(
            self._window.zip_path, self._window._case_dir, self._window._adapter,
            self._rows, archive_basename, hash_i, hash_algo, path_i, name_i,
            bm_i, self._bookmark_fixed_edit.text() if bm_i is None else '',
            default_group_name, allowed_values,
            self._strip_parent_folder_check.isChecked(), parent=self)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_import.connect(self._on_finished)
        self._cancel_btn.clicked.disconnect()
        self._cancel_btn.clicked.connect(self._worker.requestInterruption)
        self._worker.start()

    def _on_progress(self, i: int, total: int, ui_path: str):
        self._progress_bar.setValue(i)
        self._progress_label.setText(f"Checking {i:,} of {total:,} — {ui_path}")

    def _on_finished(self, summary: dict):
        self._progress_bar.setValue(self._progress_bar.maximum())
        if 'error' in summary:
            QMessageBox.critical(self, "Import Bookmarks", summary['error'])
            self.reject()
            return
        lines = [
            f"Bookmarked: {summary['matched']:,}",
            f"Hash didn't match: {summary['hash_mismatch']:,}",
            f"Not found in this archive: {summary['not_found']:,}",
            f"Blank hash/path cell: {summary['missing_data']:,}",
        ]
        if summary.get('group_excluded'):
            lines.append(f"Skipped (group not selected): {summary['group_excluded']:,}")
        if summary['groups']:
            lines.append("")
            lines.append("Groups:")
            for g in summary['groups']:
                lines.append(f"  {g['name']} — {g['count']:,}")
        QMessageBox.information(self, "Import Bookmarks Complete", "\n".join(lines))
        self._window._refresh_bookmark_panel()
        self.accept()

    def reject(self):
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            self._worker.wait()
        super().reject()
