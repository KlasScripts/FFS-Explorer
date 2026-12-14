"""The File Browser's filter + sort preset editor (FilterSortPresetDialog), moved from ffs-explorer.py."""
import file_browser_presets
from dialog_helpers import show_item_checkboxes
from functools import partial
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QDateEdit, QDialog, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QRadioButton, QVBoxLayout


class FilterSortPresetDialog(QDialog):
    """Create/edit one File Browser filter+sort preset (app/
    file_browser_presets.py) — added 2026-10-11, direct request for "a
    dropdown in the filebrowser view that let the user uses, edit and
    creat the filter,sorts... for the edit and new i want to be able to
    filter by multiple column so i select the column and then for most
    column there is a text box where i put the value and then i can
    click add... for time and data and file type i want it to look like
    it does in the gui currently... grouped into the 3 column types t
    and d, filetype and other... then there need to be a sort section...
    sort by one column after another and select[] if it is ascending or
    desending."

    Three independent, ANDed filter groups (Time & Date / File Type /
    Other Columns), each editable one row at a time — the first two
    mirror the plain filter bar's own widgets (QDateEdit range pickers,
    the Type checklist) instead of a generic text box, per that same
    direct request, rather than reinventing them — plus a Sort section
    with its own add-one-level-at-a-time list, the same Excel-style
    multi-sort the request describes (list.sort()'s own stability is
    what makes that work — see FileTableModel.sort_multi's docstring).

    *headers* — the current file model's real column headers (no
    checkbox column). *type_values* — this view's own distinct 'Type'
    values for the File Type checklist (fine if empty — e.g. editing a
    preset before any case is loaded). *existing* — the preset dict
    being edited, or None for a brand-new one (the caller asks for its
    name separately before even showing this dialog for a new preset —
    see FastZipBrowser._new_preset)."""

    _TIME_HEADERS = ('Created', 'Changed', 'Modified')
    _MODE_LABELS = (("contains", "Contains"), ("ends_with", "Ends With"),
                   ("equals", "Equals"))

    def __init__(self, headers: list, type_values: list,
                existing: dict | None, parent=None,
                current_folder: str | None = None, ticked_folders=(),
                folder_exists=None, new_kind: str = file_browser_presets.KIND_FILTER):
        super().__init__(parent)
        self._existing = dict(existing) if existing else None
        self._current_folder = current_folder
        self._ticked_folders = sorted(ticked_folders or ())
        self._folder_exists = folder_exists or (lambda _p: True)
        self._open_requested = False
        self._headers = list(headers)
        self._other_headers = [h for h in headers
                               if h not in self._TIME_HEADERS and h != 'Type']
        self._date_headers = [h for h in headers if h in self._TIME_HEADERS]
        self.setWindowTitle("Edit Preset" if existing else "New Preset")
        self.setMinimumSize(640, 680)
        self._deleted = False

        self._date_filters = [dict(d) for d in (existing or {}).get('date_filters', [])]
        self._text_filters = [dict(t) for t in (existing or {}).get('text_filters', [])]
        self._sort_levels  = [dict(s) for s in (existing or {}).get('sort', [])]
        _tf = (existing or {}).get('type_filter')
        self._initial_types = set(_tf['types']) if _tf else set()

        layout = QVBoxLayout(self)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("Name:"))
        self.name_edit = QLineEdit(existing['name'] if existing else '')
        name_row.addWidget(self.name_edit, 1)
        layout.addLayout(name_row)

        # Filter or View (owner 2026-12-12): a filter narrows what is listed
        # now; a view also says where to look, and selects what it finds.
        builtin = bool(existing and existing.get('builtin'))
        is_view = file_browser_presets.is_view(existing) if existing else (
            new_kind == file_browser_presets.KIND_VIEW)
        kind_row = QHBoxLayout()
        self.kind_filter_radio = QRadioButton("Filter: narrows the files listed now")
        self.kind_view_radio = QRadioButton("View: selects the files in chosen places, then filters them")
        (self.kind_view_radio if is_view else self.kind_filter_radio).setChecked(True)
        kind_row.addWidget(self.kind_filter_radio)
        kind_row.addWidget(self.kind_view_radio)
        kind_row.addStretch()
        layout.addLayout(kind_row)

        self.view_box = QGroupBox("Where the view looks")
        view_v = QVBoxLayout(self.view_box)
        src = file_browser_presets.view_source(existing) if is_view and existing else (
            file_browser_presets.SOURCE_FOLDERS)
        self._view_source = src
        self.view_folder_list = QListWidget()
        self.view_folder_list.setMaximumHeight(90)
        folder_btns = QHBoxLayout()
        if src == file_browser_presets.SOURCE_FOLDERS:
            for f in ((existing or {}).get('source') or {}).get('folders') or []:
                self._add_view_folder(f)
            view_v.addWidget(self.view_folder_list)
            add_open = QPushButton("Add Folder Open Now")
            add_open.setEnabled(bool(current_folder))
            add_open.setToolTip(current_folder or "No folder is open.")
            add_open.clicked.connect(lambda: self._add_view_folder(self._current_folder))
            add_ticked = QPushButton("Add Ticked Folders")
            add_ticked.setEnabled(bool(self._ticked_folders))
            add_ticked.clicked.connect(lambda: [self._add_view_folder(f) for f in self._ticked_folders])
            rm = QPushButton("Remove Selected")
            rm.clicked.connect(lambda: self.view_folder_list.takeItem(self.view_folder_list.currentRow()))
            for b in (add_open, add_ticked, rm):
                folder_btns.addWidget(b)
            folder_btns.addStretch()
            view_v.addLayout(folder_btns)
        else:
            view_v.addWidget(QLabel(
                "Built in: the User Media locations for this case's platform, "
                "less the ignore list." if src == file_browser_presets.SOURCE_USER_MEDIA
                else "Built in: the media found inside web cache records "
                     "(Process Case's embedded media sweep)."))
        hide_row = QHBoxLayout()
        hide_row.addWidget(QLabel("In the Media Browser, hide:"))
        self.view_hide_dup_chk = QCheckBox("Duplicates")
        self.view_hide_dup_chk.setChecked(bool((existing or {}).get('hide_duplicates', True)))
        self.view_hide_seen_chk = QCheckBox("Seen")
        self.view_hide_seen_chk.setChecked(bool((existing or {}).get('hide_seen', True)))
        hide_row.addWidget(self.view_hide_dup_chk)
        hide_row.addWidget(self.view_hide_seen_chk)
        hide_row.addStretch()
        view_v.addLayout(hide_row)
        layout.addWidget(self.view_box)
        self.kind_view_radio.toggled.connect(self.view_box.setVisible)
        self.view_box.setVisible(is_view)
        if builtin:
            self.name_edit.setReadOnly(True)
            self.kind_filter_radio.setEnabled(False)
            self.kind_view_radio.setEnabled(False)

        # ── Time & Date ──────────────────────────────────────────────
        date_box = QGroupBox("Time && Date")
        date_v = QVBoxLayout(date_box)
        self.date_list = QListWidget()
        self.date_list.setMaximumHeight(90)
        date_v.addWidget(self.date_list)
        date_add_row = QHBoxLayout()
        self.date_col_combo = QComboBox()
        self.date_col_combo.addItems(self._date_headers)
        self.date_from = QDateEdit(QDate(2000, 1, 1))
        self.date_to   = QDateEdit(QDate.currentDate())
        for de in (self.date_from, self.date_to):
            de.setDisplayFormat("yyyy-MM-dd")
            de.setCalendarPopup(True)
        date_add_row.addWidget(self.date_col_combo)
        date_add_row.addWidget(self.date_from)
        date_add_row.addWidget(QLabel("–"))
        date_add_row.addWidget(self.date_to)
        date_add_btn = QPushButton("Add")
        date_add_btn.clicked.connect(self._on_add_date)
        date_add_row.addWidget(date_add_btn)
        date_rm_btn = QPushButton("Remove Selected")
        date_rm_btn.clicked.connect(self._on_remove_date)
        date_add_row.addWidget(date_rm_btn)
        date_v.addLayout(date_add_row)
        layout.addWidget(date_box)

        # ── File Type ────────────────────────────────────────────────
        type_box = QGroupBox("File Type")
        type_v = QVBoxLayout(type_box)
        self.type_list = QListWidget()
        show_item_checkboxes(self.type_list)
        self.type_list.setMaximumHeight(110)
        for v in sorted(type_values):
            item = QListWidgetItem(v)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if v in self._initial_types
                               else Qt.CheckState.Unchecked)
            self.type_list.addItem(item)
        type_v.addWidget(self.type_list)
        type_btn_row = QHBoxLayout()
        type_all_btn = QPushButton("Select All")
        type_all_btn.clicked.connect(partial(self._set_all_type_checks, True))
        type_none_btn = QPushButton("Select None")
        type_none_btn.clicked.connect(partial(self._set_all_type_checks, False))
        type_btn_row.addWidget(type_all_btn)
        type_btn_row.addWidget(type_none_btn)
        type_btn_row.addStretch()
        type_v.addLayout(type_btn_row)
        layout.addWidget(type_box)

        # ── Other Columns ────────────────────────────────────────────
        other_box = QGroupBox("Other Columns")
        other_v = QVBoxLayout(other_box)
        self.text_list = QListWidget()
        self.text_list.setMaximumHeight(90)
        other_v.addWidget(self.text_list)
        other_add_row = QHBoxLayout()
        self.text_col_combo = QComboBox()
        self.text_col_combo.addItems(self._other_headers)
        self.text_mode_combo = QComboBox()
        for value, label in self._MODE_LABELS:
            self.text_mode_combo.addItem(label, value)
        self.text_value_edit = QLineEdit()
        self.text_value_edit.setPlaceholderText(
            "Value — comma-separated for \"matches any of\"")
        other_add_row.addWidget(self.text_col_combo)
        other_add_row.addWidget(self.text_mode_combo)
        other_add_row.addWidget(self.text_value_edit, 1)
        text_add_btn = QPushButton("Add")
        text_add_btn.clicked.connect(self._on_add_text)
        other_add_row.addWidget(text_add_btn)
        other_v.addLayout(other_add_row)
        text_rm_btn = QPushButton("Remove Selected")
        text_rm_btn.clicked.connect(self._on_remove_text)
        other_v.addWidget(text_rm_btn)
        layout.addWidget(other_box)

        # ── Sort ─────────────────────────────────────────────────────
        sort_box = QGroupBox("Sort")
        sort_v = QVBoxLayout(sort_box)
        self.sort_list = QListWidget()
        self.sort_list.setMaximumHeight(90)
        sort_v.addWidget(self.sort_list)
        sort_add_row = QHBoxLayout()
        self.sort_col_combo = QComboBox()
        self.sort_col_combo.addItems(self._headers)
        self.sort_dir_combo = QComboBox()
        self.sort_dir_combo.addItem("Ascending", False)
        self.sort_dir_combo.addItem("Descending", True)
        sort_add_row.addWidget(self.sort_col_combo)
        sort_add_row.addWidget(self.sort_dir_combo)
        sort_add_btn = QPushButton("Add Level")
        sort_add_btn.clicked.connect(self._on_add_sort)
        sort_add_row.addWidget(sort_add_btn)
        sort_v.addLayout(sort_add_row)
        sort_btn_row = QHBoxLayout()
        sort_up_btn = QPushButton("Move Up")
        sort_up_btn.clicked.connect(partial(self._move_sort, -1))
        sort_down_btn = QPushButton("Move Down")
        sort_down_btn.clicked.connect(partial(self._move_sort, 1))
        sort_rm_btn = QPushButton("Remove Selected")
        sort_rm_btn.clicked.connect(self._on_remove_sort)
        sort_btn_row.addWidget(sort_up_btn)
        sort_btn_row.addWidget(sort_down_btn)
        sort_btn_row.addWidget(sort_rm_btn)
        sort_btn_row.addStretch()
        sort_v.addLayout(sort_btn_row)
        layout.addWidget(sort_box)

        self._refresh_date_list()
        self._refresh_text_list()
        self._refresh_sort_list()

        # ── Save / Cancel / Delete ───────────────────────────────────
        btn_row = QHBoxLayout()
        self.delete_btn = QPushButton("Delete Preset")
        self.delete_btn.setVisible(existing is not None and not builtin)
        self.delete_btn.clicked.connect(self._on_delete)
        btn_row.addWidget(self.delete_btn)
        btn_row.addStretch()
        self.open_btn = QPushButton("Save && Open View")
        self.open_btn.setToolTip("Save, then open the view: its files are selected.")
        self.open_btn.clicked.connect(self._on_save_and_open)
        self.open_btn.setVisible(is_view)
        self.kind_view_radio.toggled.connect(self.open_btn.setVisible)
        btn_row.addWidget(self.open_btn)
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self._on_save)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

    # ── Time & Date ──────────────────────────────────────────────────

    def _refresh_date_list(self):
        self.date_list.clear()
        for d in self._date_filters:
            self.date_list.addItem(f"{d['column']}: {d['from']} → {d['to']}")

    def _on_add_date(self):
        if not self._date_headers:
            return
        self._date_filters.append({
            'column': self.date_col_combo.currentText(),
            'from': self.date_from.date().toString('yyyy-MM-dd'),
            'to': self.date_to.date().toString('yyyy-MM-dd'),
        })
        self._refresh_date_list()

    def _on_remove_date(self):
        row = self.date_list.currentRow()
        if row >= 0:
            del self._date_filters[row]
            self._refresh_date_list()

    # ── File Type ────────────────────────────────────────────────────

    def _set_all_type_checks(self, checked: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.type_list.count()):
            self.type_list.item(i).setCheckState(state)

    def _checked_types(self) -> list:
        return [self.type_list.item(i).text() for i in range(self.type_list.count())
               if self.type_list.item(i).checkState() == Qt.CheckState.Checked]

    # ── Other Columns ────────────────────────────────────────────────

    def _refresh_text_list(self):
        self.text_list.clear()
        labels = dict(self._MODE_LABELS)
        for t in self._text_filters:
            cols = '/'.join(t['columns'])
            vals = ', '.join(t['values'])
            self.text_list.addItem(
                f"{cols} {labels.get(t['mode'], t['mode']).lower()} \"{vals}\"")

    def _on_add_text(self):
        if not self._other_headers:
            return
        raw = self.text_value_edit.text().strip()
        values = [v.strip() for v in raw.split(',') if v.strip()]
        if not values:
            return
        self._text_filters.append({
            'columns': [self.text_col_combo.currentText()],
            'mode': self.text_mode_combo.currentData(),
            'values': values,
        })
        self.text_value_edit.clear()
        self._refresh_text_list()

    def _on_remove_text(self):
        row = self.text_list.currentRow()
        if row >= 0:
            del self._text_filters[row]
            self._refresh_text_list()

    # ── Sort ─────────────────────────────────────────────────────────

    def _refresh_sort_list(self):
        self.sort_list.clear()
        for s in self._sort_levels:
            arrow = '↓' if s['descending'] else '↑'
            self.sort_list.addItem(f"{s['column']} {arrow}")

    def _on_add_sort(self):
        if not self._headers:
            return
        self._sort_levels.append({
            'column': self.sort_col_combo.currentText(),
            'descending': bool(self.sort_dir_combo.currentData()),
        })
        self._refresh_sort_list()

    def _on_remove_sort(self):
        row = self.sort_list.currentRow()
        if row >= 0:
            del self._sort_levels[row]
            self._refresh_sort_list()

    def _move_sort(self, delta: int):
        row = self.sort_list.currentRow()
        new_row = row + delta
        if row < 0 or not (0 <= new_row < len(self._sort_levels)):
            return
        self._sort_levels[row], self._sort_levels[new_row] = \
            self._sort_levels[new_row], self._sort_levels[row]
        self._refresh_sort_list()
        self.sort_list.setCurrentRow(new_row)

    # ── Save / Delete ────────────────────────────────────────────────

    def _on_delete(self):
        if QMessageBox.question(
                self, "Delete Preset",
                "Delete this preset? This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._deleted = True
        self.accept()

    def _add_view_folder(self, folder: str | None) -> None:
        if not folder:
            return
        folder = folder.rstrip('/')
        have = {self.view_folder_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.view_folder_list.count())}
        if folder in have:
            return
        item = QListWidgetItem(folder if self._folder_exists(folder)
                               else f"{folder}   (not on this case)")
        item.setData(Qt.ItemDataRole.UserRole, folder)
        self.view_folder_list.addItem(item)

    def _view_folders(self) -> list:
        return [self.view_folder_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.view_folder_list.count())]

    def _on_save(self):
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Name Required", "Enter a name for this preset.")
            return
        if (self.kind_view_radio.isChecked()
                and self._view_source == file_browser_presets.SOURCE_FOLDERS
                and not self._view_folders()):
            QMessageBox.warning(self, "Folders Required",
                                "Add at least one folder for the view to look in.")
            return
        self._deleted = False
        self.accept()

    def _on_save_and_open(self):
        self._open_requested = True
        self._on_save()
        if self.result() != QDialog.DialogCode.Accepted:
            self._open_requested = False

    def open_requested(self) -> bool:
        return self._open_requested and self.kind_view_radio.isChecked()

    def was_deleted(self) -> bool:
        return self._deleted

    def result_preset(self) -> dict:
        """Call after exec() returns Accepted and was_deleted() is False."""
        checked = self._checked_types()
        out = {
            'name': self.name_edit.text().strip(),
            'date_filters': list(self._date_filters),
            'type_filter': {'types': checked} if checked else None,
            'text_filters': list(self._text_filters),
            'sort': list(self._sort_levels),
        }
        if self.kind_view_radio.isChecked():
            src = ({"type": file_browser_presets.SOURCE_FOLDERS, "folders": self._view_folders()}
                   if self._view_source == file_browser_presets.SOURCE_FOLDERS
                   else {"type": self._view_source})
            out.update(kind=file_browser_presets.KIND_VIEW, source=src,
                       hide_duplicates=self.view_hide_dup_chk.isChecked(),
                       hide_seen=self.view_hide_seen_chk.isChecked())
            if self._existing and self._existing.get('builtin'):
                out['builtin'] = True
        return out
