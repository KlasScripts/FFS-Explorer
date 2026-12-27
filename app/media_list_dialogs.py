"""View/Edit windows for the embedded-media skip list (EmbeddedMediaSkipListDialog, with _ask_skip_reason), the files the sweep could not fully scan (NotFullyScannedDialog) and the shared ignore list (UserMediaIgnoreListDialog). Moved from ffs-explorer.py."""
import embedded_media_skip_list
import user_media_ignore_list
from contextlib import closing
from db_utils import _open_cache_db, not_fully_processed
from dialog_helpers import ERROR_COLOR, note_label
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout


def _ask_skip_reason(parent, entry: str):
    """Ask why *entry* goes on the embedded-media skip list (required) and
    what it was checked against; (why, checked), or None when cancelled.
    Since 2026-12-13 every entry carries its reason, shown in View/Edit
    List, so an examiner can always see why a database was not searched."""
    import html
    from PySide6.QtWidgets import QDialogButtonBox, QPlainTextEdit
    dlg = QDialog(parent)
    dlg.setWindowTitle("Why Skip This Database?")
    dlg.setMinimumWidth(560)
    lay = QVBoxLayout(dlg)
    lay.addWidget(note_label(
        f"<b>{html.escape(entry)}</b><br>will be left out of the embedded-media sweep "
        "on every case of this platform. Say why, so whoever reads the case can "
        "see it: what the database holds and why no picture in it matters."))
    lay.addWidget(QLabel("Why it is skipped (required):"))
    why = QPlainTextEdit()
    why.setPlaceholderText("e.g. Google Maps vector map tiles; no pictures of the "
                           "user's own, only map data.")
    why.setFixedHeight(80)
    lay.addWidget(why)
    lay.addWidget(QLabel("What you checked (optional):"))
    checked = QLineEdit()
    checked.setPlaceholderText("e.g. Opened it on this case: 852 tiles, no images found")
    lay.addWidget(checked)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok = buttons.button(QDialogButtonBox.Ok)
    ok.setText("Add to Skip List")
    ok.setEnabled(False)
    why.textChanged.connect(lambda: ok.setEnabled(bool(why.toPlainText().strip())))
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    lay.addWidget(buttons)
    if dlg.exec() != QDialog.Accepted:
        return None
    return why.toPlainText().strip(), checked.text().strip()


class EmbeddedMediaSkipListDialog(QDialog):
    """View/edit the known-noise skip list (app/embedded_media_skip_list.py)
    — added 2026-09-24, direct request: "make it that the user can [use]
    this feature and be able to view the list. probably via a button."

    A global (cross-case), hand-maintained list — nothing here is ever
    added automatically. Two ways an entry gets added: this dialog's own
    "Add…" button (a free-form entry, for a fragment the examiner already
    knows), or a file's right-click "Add to Embedded-Media Skip List"
    context-menu action (see FastZipBrowser._toggle_embedded_media_skip_list),
    which is the more natural workflow this feature was actually built
    for — an examiner reviewing a big database decides right there that
    it's not worth ever scanning again. Both write to the SAME store, so
    either path is immediately reflected in the other.

    **One list per platform — added 2026-09-24**, direct follow-up: "i
    want to split for the user as when they view the skip list it will
    confuse them if there [are] ios [entries] when looking at android."
    This dialog always shows/edits exactly ONE platform's own store
    (`platform`, 'android' or 'ios') — never both at once — so opening it
    from an Android case never shows an iOS entry and vice versa."""

    def __init__(self, platform: str, ui_metadata: dict | None = None,
                 adapter=None, guid_to_bundle: dict | None = None,
                 folder_map: dict | None = None, parent=None):
        super().__init__(parent)
        self._platform = platform
        self.setWindowTitle(f"Embedded-Media Skip List ({platform.capitalize()})")
        self.setMinimumSize(980, 560)
        # For "Add…"'s own validation, below — the currently open
        # archive's real ui_paths, so a typo or wrong path gets caught
        # immediately rather than silently matching nothing forever.
        # None (no archive open, or this dialog opened from a context
        # with no metadata handy) simply skips that check.
        self._ui_metadata = ui_metadata
        # For canonicalizing each candidate path (GUID → bundle id)
        # before running the SAME validation against a bundle-id-scoped
        # entry — added 2026-10-10, see FfsAdapter.canonical_app_path().
        # None (adapter unavailable) just skips canonicalization, same
        # graceful degradation as _ui_metadata being None above.
        self._adapter = adapter
        self._guid_to_bundle = guid_to_bundle or {}
        self._folder_map = folder_map
        layout = QVBoxLayout(self)
        layout.addWidget(note_label(
            f"Showing the {platform.capitalize()} list only — a separate, "
            f"independent list exists for the other platform, so an "
            f"entry from one never shows or applies while working on a "
            f"case for the other.\n\n"
            "Files matching an entry here are excluded from the "
            "embedded-media sweep (when its own \"Skip databases/property "
            "lists on the known-noise list\" box is checked) — a database "
            "confirmed to hold no embedded media at all, or only ever "
            "app/UI graphics with no evidentiary value.\n\n"
            "A right-click \"Add to Skip List\" on a file inside an app's "
            "own container adds an entry scoped to that ONE app (e.g. "
            "\"com.example.app/cache/icons.db\") — a same-named file in a "
            "different app is never accidentally excluded too. For a "
            "file OUTSIDE any app (a general OS/system path), the full "
            "path is added instead — those paths are consistent across "
            "cases on their own, so no scoping is needed.\n\n"
            "Typing a plain filename here yourself instead (e.g. "
            "\"map_cache.db\", with no '/') matches that name in EVERY "
            "app — only do this once you've confirmed the file is "
            "equally irrelevant everywhere it appears (a bundled "
            "third-party SDK cache, say)."))

        # each entry with why it is skipped and what it was checked
        # against (2026-12-13)
        self._list = QTableWidget(0, 3)
        self._list.setHorizontalHeaderLabels(("Entry", "Why it is skipped", "Checked"))
        self._list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._list.setWordWrap(True)
        self._list.verticalHeader().setVisible(False)
        hdr = self._list.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.Interactive)
        self._list.setColumnWidth(0, 300)
        self._list.setColumnWidth(2, 240)
        hdr.sectionResized.connect(lambda *_: self._list.resizeRowsToContents())
        self._fill()
        layout.addWidget(self._list, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("Add…")
        add_btn.clicked.connect(self._on_add)
        remove_btn = QPushButton("Remove Selected")
        remove_btn.clicked.connect(self._on_remove)
        btn_row.addWidget(add_btn)
        btn_row.addWidget(remove_btn)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

    def _on_add(self):
        text, ok = QInputDialog.getText(
            self, "Add to Skip List",
            "Filename (e.g. map_cache.db) or path fragment "
            "(e.g. com.example.app/cache/icons.db):")
        if not ok or not text.strip():
            return
        text = text.strip()
        candidate_paths = self._ui_metadata
        if candidate_paths is not None and self._adapter is not None:
            # lazily, the container list worked out once: the check stops at
            # the first match (a list of every path's canonical form froze
            # the window 1.4 s on IOS17, v0.50.150 test)
            adapter, guids, fmap = self._adapter, self._guid_to_bundle, self._folder_map
            parents = adapter.container_parents(fmap)
            candidate_paths = (adapter.canonical_app_path(p, guids, fmap, parents)
                               for p in candidate_paths)
        if candidate_paths is not None and not embedded_media_skip_list.entry_matches_any_path(
                text, candidate_paths):
            proceed = QMessageBox.question(
                self, "No Match in Current Archive",
                f"\"{text}\" doesn't match any file in the currently open "
                f"archive — check for a typo, or that it's really meant "
                f"to apply to a different case's own layout.\n\n"
                f"Add it to the skip list anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if proceed != QMessageBox.StandardButton.Yes:
                return
        reason = _ask_skip_reason(self, text)
        if reason is None:
            return
        embedded_media_skip_list.add_entry(text, self._platform, *reason)
        self._refresh_list()

    def _on_remove(self):
        row = self._list.currentRow()
        item = self._list.item(row, 0) if row >= 0 else None
        if item is None:
            return
        embedded_media_skip_list.remove_entry(item.data(Qt.UserRole), self._platform)
        self._refresh_list()

    def _fill(self):
        rules = embedded_media_skip_list.rules(self._platform)
        self._list.setRowCount(len(rules))
        for r, rule in enumerate(rules):
            entry = QTableWidgetItem(rule["entry"])
            entry.setData(Qt.UserRole, rule["entry"])
            why = QTableWidgetItem(rule["why"] or "No reason recorded")
            if not rule["why"]:
                why.setForeground(QColor("gray"))
                f = why.font(); f.setItalic(True); why.setFont(f)
            checked = QTableWidgetItem(rule["checked"])
            checked.setForeground(QColor("gray"))
            for c, it in enumerate((entry, why, checked)):
                it.setToolTip(rule["why"] or "")
                self._list.setItem(r, c, it)
        self._list.resizeRowsToContents()

    def showEvent(self, event):
        super().showEvent(event)
        self._list.resizeRowsToContents()

    def _refresh_list(self):
        self._fill()


class NotFullyScannedDialog(QDialog):
    """The files the embedded-media sweep could not, or not fully, scan and
    why (processing_registry.problems), from Process Case."""

    def __init__(self, case_dir: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Not Fully Scanned for Embedded Media")
        self.setMinimumSize(980, 420)
        files, error = [], ''
        if case_dir:
            try:
                with closing(_open_cache_db(case_dir)) as db:
                    files = not_fully_processed(db, 'embedded_media_scan')
            except Exception as exc:
                error = f"The list could not be read: {exc}"
        layout = QVBoxLayout(self)
        layout.addWidget(note_label(error or (
            f"{len(files):,} file(s). Everything else in them was scanned; what was "
            "found is in the File Browser. Media in the parts named here may be missing."
            if files else "Every file scanned so far was scanned fully.")))
        self.table = QTableWidget(len(files), 2)
        self.table.setHorizontalHeaderLabels(["File", "Not scanned, and why"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for row, (path, reasons) in enumerate(files):
            for col, text in enumerate((path, '; '.join(reasons))):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(row, col, item)
        self.table.setTextElideMode(Qt.ElideMiddle)      # a path's end says which file
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(True)
        self.table.sortItems(0)
        self.table.setColumnWidth(0, 560)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        buttons.addStretch()
        copy = QPushButton("Copy List")
        copy.setEnabled(bool(files))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(
            '\n'.join(f"{p}\t{'; '.join(why)}" for p, why in files)))
        buttons.addWidget(copy)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)


class UserMediaIgnoreListDialog(QDialog):
    """View/edit the shared ignore list (app/user_media_ignore_list.py),
    from Preferences' "Manage Ignore List…" buttons; the File Browser's
    right-click menu adds and removes paths without opening it.

    Since 2026-12-13 (owner: "the app name then the subfolder being
    excluded, if all just /, then a description of why and if not all
    files then info on that. make that a user can add") each row is an app
    rule: app, platform, folder ('/' = the whole app), why, and what is
    still included; paths and '*' patterns are listed after the apps.
    REMOVING is always allowed; adding is gated by the "allow adding"
    preference, since an entry hides pictures from review."""

    _COLS = ("App", "Platform", "Folder skipped", "Why", "Still included")

    def __init__(self, allow_add: bool, parent=None):
        super().__init__(parent)
        self._allow_add = allow_add
        self.setWindowTitle("Ignore List")
        self.setMinimumSize(980, 520)
        layout = QVBoxLayout(self)
        layout.addWidget(note_label(
            "Apps and folders whose pictures are never worth reviewing (a streaming "
            "app's posters, an app's own artwork). They are left out of User Media, "
            "Web Cache Media, zip unpacking, EXIF and the embedded-media sweep; the "
            "header scan and Keyword Search still read them. Folder \"/\" skips the "
            "whole app. Only skip an app the user can't message or send media with; "
            "for any other app skip just the folder of its own artwork and say what "
            "is still included.\n\nRemoving an entry always works. Adding " +
            ("is on." if allow_add else
             "is turned off: tick \"Allow adding to the ignore list\" in "
             "Preferences ▸ Media Browser first.")))
        self._table = QTableWidget(0, len(self._COLS))
        self._table.setHorizontalHeaderLabels(self._COLS)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SingleSelection)
        self._table.setWordWrap(True)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        for i, w in enumerate((150, 80, 230)):
            self._table.setColumnWidth(i, w)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        self._table.setColumnWidth(4, 260)
        # row heights follow the wrapped text at the columns' real widths
        hdr.sectionResized.connect(lambda *_: self._table.resizeRowsToContents())
        layout.addWidget(self._table, 1)
        btn_row = QHBoxLayout()
        self._add_app_btn = QPushButton("Add App…")
        self._add_app_btn.setEnabled(allow_add)
        self._add_app_btn.clicked.connect(self._on_add_app)
        btn_row.addWidget(self._add_app_btn)
        self._add_btn = QPushButton("Add Path or Pattern…")
        self._add_btn.setEnabled(allow_add)
        self._add_btn.clicked.connect(self._on_add)
        btn_row.addWidget(self._add_btn)
        remove_btn = QPushButton("Remove Selected")
        remove_btn.clicked.connect(self._on_remove)
        btn_row.addWidget(remove_btn)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)
        self._refresh_list()

    def _refresh_list(self):
        rules = user_media_ignore_list.rules()
        t = self._table
        t.setRowCount(len(rules))
        for row, r in enumerate(rules):
            plat = {'ios': 'iPhone', 'android': 'Android'}.get(r['platform'], '—')
            folder = ('/ (whole app)' if r['folder'] == '/' else r['folder']) if r['platform'] else r['entry']
            vals = (r['name'] + (f"\n{r['app_id']}" if r['app_id'] else ''), plat, folder,
                    r['why'] or '(no reason recorded)',
                    r['kept'] or ('—' if r['folder'] == '/' or not r['platform'] else ''))
            for col, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setToolTip(v)
                item.setData(Qt.UserRole, r['entry'])
                t.setItem(row, col, item)
        t.resizeRowsToContents()

    def showEvent(self, event):
        super().showEvent(event)
        self._table.resizeRowsToContents()

    def _on_add_app(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Add App to the Ignore List")
        dlg.setMinimumWidth(560)
        form = QFormLayout(dlg)
        name = QLineEdit()
        plat = QComboBox()
        plat.addItem("iPhone", 'ios')
        plat.addItem("Android", 'android')
        app_id = QLineEdit()
        app_id.setPlaceholderText("com.netflix.Netflix (iPhone bundle id) or com.netflix.mediaclient (Android package)")
        folder = QLineEdit("/")
        folder.setToolTip("\"/\" skips the whole app; otherwise a folder inside the app's "
                          "container, e.g. /Library/Caches/skins")
        why = QTextEdit()
        why.setPlaceholderText("Why its pictures are never relevant, and that the user "
                               "can't message or send media with it (whole app)")
        why.setFixedHeight(70)
        kept = QTextEdit()
        kept.setPlaceholderText("Only when a folder is skipped: what is still included "
                                "(databases, messages, downloads…)")
        kept.setFixedHeight(60)
        form.addRow("App name:", name)
        form.addRow("Platform:", plat)
        form.addRow("App id:", app_id)
        form.addRow("Folder skipped:", folder)
        form.addRow("Why:", why)
        form.addRow("Still included:", kept)
        err = QLabel("")
        err.setStyleSheet(f"color: {ERROR_COLOR};")
        err.setWordWrap(True)
        form.addRow(err)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(dlg.reject)
        ok = QPushButton("Add")
        ok.setDefault(True)
        row.addWidget(cancel)
        row.addWidget(ok)
        form.addRow(row)

        def accept():
            try:
                user_media_ignore_list.add_app_rule(
                    name.text(), plat.currentData(), app_id.text(), folder.text(),
                    why.toPlainText(), kept.toPlainText())
            except ValueError as exc:
                err.setText(str(exc))
                return
            dlg.accept()
        ok.clicked.connect(accept)
        if dlg.exec():
            self._refresh_list()

    def _on_add(self):
        text, ok = QInputDialog.getText(
            self, "Add Path or Pattern",
            "Folder or file path (e.g. mobile/Containers/Data/Application/<bundle>/"
            "Library/Caches/icons), or a '*' pattern:")
        if not ok or not text.strip():
            return
        user_media_ignore_list.add_entries([text.strip()])
        self._refresh_list()

    def _on_remove(self):
        item = self._table.currentItem()
        if item is None:
            return
        user_media_ignore_list.remove_entry(item.data(Qt.UserRole))
        self._refresh_list()
