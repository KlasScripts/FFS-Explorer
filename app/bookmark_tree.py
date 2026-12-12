"""The bookmark panel as a tree (2026-12-10, owner design):

    ▼ Evidence (16)                 click: summary of every bookmark in it
        Searches (3)                click: its Unified Log records
      ▼ Artifacts (5)               click: its report rows
          SMS Messages (2)          click: that report's rows
        Files (8)                   click: its files ticked, tree on "Selected"

The panel sits in the window's left column, so the same tree serves the
File Browser, the Artifact Viewer and every other tab. The summary is a
table that takes the File Browser's place until a file listing is shown
again. Right-click a branch or a summary row to go to the files, the report
row or the record. Report rows and log records are bookmark_records (each
with its own copy of the values); files are bookmark_entries.
"""

from contextlib import closing
from datetime import datetime, timezone

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMenu,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

ROLE = Qt.ItemDataRole.UserRole
ROW_ROLE = Qt.ItemDataRole.UserRole + 1
PART_LABELS = {"searches": "Searches", "artifacts": "Artifacts", "files": "Files"}


class BookmarkItem(QTreeWidgetItem):
    """A tree item that also takes the QListWidgetItem calls the panel code
    makes (one column)."""

    def __init__(self, text=""):
        super().__init__([text])

    def setData(self, *args):
        if len(args) == 2:
            return super().setData(0, *args)
        return super().setData(*args)

    def data(self, *args):
        return super().data(0, *args) if len(args) == 1 else super().data(*args)

    def setText(self, *args):
        return super().setText(0, *args) if len(args) == 1 else super().setText(*args)

    def text(self, column=0):
        return super().text(column)

    def toolTip(self, column=0):
        return super().toolTip(column)

    def icon(self, column=0):
        return super().icon(column)

    def sizeHint(self, column=0):
        return super().sizeHint(column)

    def setToolTip(self, *args):
        return super().setToolTip(0, *args) if len(args) == 1 else super().setToolTip(*args)

    def setIcon(self, *args):
        return super().setIcon(0, *args) if len(args) == 1 else super().setIcon(*args)

    def setSizeHint(self, *args):
        return super().setSizeHint(0, *args) if len(args) == 1 else super().setSizeHint(*args)


class BookmarkTree(QTreeWidget):
    """The bookmark panel: a QTreeWidget that also answers the QListWidget
    calls the panel code makes, and grows to fit its open rows."""

    MAX_VISIBLE = 12

    def __init__(self):
        super().__init__()
        self.setHeaderHidden(True)
        self.setColumnCount(1)
        self.setIndentation(14)
        self.setUniformRowHeights(False)
        self.setExpandsOnDoubleClick(False)
        self.itemExpanded.connect(lambda _item: self.fit_height())
        self.itemCollapsed.connect(lambda _item: self.fit_height())
        self._fit_h = 26
        self.on_fit = None      # the window's: resize the panel to the new fit

    def addItem(self, item):
        self.addTopLevelItem(item)

    def setItemWidget(self, item, *args):
        if len(args) == 1:
            return super().setItemWidget(item, 0, args[0])
        return super().setItemWidget(item, *args)

    def sizeHintForRow(self, _row):
        return max(self.sizeHintForColumn(0) and self.fontMetrics().height() + 8, 22)

    def visible_rows(self):
        count, stack = 0, [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        while stack:
            item = stack.pop()
            count += 1
            if item.isExpanded():
                stack.extend(item.child(i) for i in range(item.childCount()))
        return count

    def fit_height(self):
        """The height that fits its open rows (up to MAX_VISIBLE), as the
        height it asks for, not a fixed one: a fixed height left a dragged
        panel's extra room to its title and kept the panel from being
        dragged down to the title alone (owner 2026-12-12)."""
        rows = min(max(self.visible_rows(), 1), self.MAX_VISIBLE)
        self._fit_h = self.sizeHintForRow(0) * rows + 4
        self.updateGeometry()
        if self.on_fit is not None:
            self.on_fit()

    def sizeHint(self):
        return QSize(super().sizeHint().width(), self._fit_h)

    def minimumSizeHint(self):
        return QSize(super().minimumSizeHint().width(), 0)


def _utc(seconds):
    if seconds is None:
        return ""
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _common_folder(paths, folder_map):
    """The deepest folder holding every one of *paths* ("" when they share
    none). A path that is itself a folder counts as its own folder."""
    parts = None
    for path in paths:
        folder = path if path in folder_map else path.rsplit("/", 1)[0] if "/" in path else ""
        segs = [s for s in folder.split("/") if s]
        if parts is None:
            parts = segs
        else:
            n = 0
            while n < min(len(parts), len(segs)) and parts[n] == segs[n]:
                n += 1
            parts = parts[:n]
        if not parts:
            return ""
    lead = "/" if paths and paths[0].startswith("/") else ""
    return lead + "/".join(parts or [])


def _printable(text):
    """Text for one table cell: a control or unprintable character (a hit
    in binary data) shown as ·, as the hex view's text column does."""
    return "".join(c if c.isprintable() else "·" for c in text)


def load_group(case_dir, group_id):
    """(group name, [summary rows]) for one group: its files and records. Qt-free."""
    import bookmark_records
    from db_utils import _open_results_db, load_bookmark_entries
    with closing(_open_results_db(case_dir)) as db:
        name = (db.execute("SELECT name FROM bookmark_groups WHERE id = ?", (group_id,)).fetchone()
                or ("",))[0]
        files = load_bookmark_entries(db, group_id)
        records = bookmark_records.load(db, group_id)
    rows = []
    for record in records:
        if record["kind"] == bookmark_records.SEARCH_HIT:
            data = record["data"]
            term = record["locator"].get("term")
            rows.append({"part": "searches", "type": "Keyword hit", "name": record["title"] or "",
                         "time": None, "record": record, "path": data.get("path") or "",
                         "detail": (f"“{term}”: " if term else "") + _printable(data.get("context") or "")})
            continue
        part = "artifacts" if record["kind"] == bookmark_records.REPORT_ROW else "searches"
        rows.append({"part": part, "type": "Report row" if part == "artifacts" else "Log record",
                     "name": record["source_label"] or record["source"], "time": record["record_time"],
                     "detail": record["title"] or "", "record": record})
    for entry in files:
        path = entry["ui_path"] if isinstance(entry, dict) else entry[0]
        rows.append({"part": "files", "type": "File", "name": path.rsplit("/", 1)[-1],
                     "time": None, "detail": path, "path": path})
    return name, rows


class BookmarkViewMixin:
    """Branches under each group, the summary page and the go-to actions."""

    # ── branches ─────────────────────────────────────────────────────────────

    def _bm_add_children(self, group_item, group, counts):
        import bookmark_records
        group_id = group["id"]
        mine = counts.get(group_id, {})
        reports = mine.get(bookmark_records.REPORT_ROW, {})
        # Searches: Unified Log records and Keyword Search content hits
        n_logs = mine.get(bookmark_records.LOG_RECORD, 0) + mine.get(bookmark_records.SEARCH_HIT, 0)
        n_rows = sum(n for _label, n in reports.values())
        n_files = group.get("count", 0)
        group_item.setText(f"{group['name']}  ({n_files + n_rows + n_logs:,})")
        for part, n in (("searches", n_logs), ("artifacts", n_rows), ("files", n_files)):
            child = BookmarkItem(f"{PART_LABELS[part]}  ({n:,})")
            child.setData(ROLE, ("bm", group_id, part, None))
            group_item.addChild(child)
            if part == "artifacts":
                for script, (label, count) in sorted(reports.items(), key=lambda kv: kv[1][0].casefold()):
                    report = BookmarkItem(f"{label}  ({count:,})")
                    report.setData(ROLE, ("bm", group_id, "artifacts", script))
                    child.addChild(report)

    def _bm_clicked(self, key):
        _tag, group_id, part, source = key
        if part == "files":
            self._bm_show_files(group_id)
        else:
            self._bm_show_summary(group_id, part, source)

    def _bm_show_files(self, group_id):
        """The Files branch: the group's files become the ticked selection,
        the folder tree switches to "Selected" with "Only Show Selected" on,
        and the File Browser opens their common folder there. The examiner
        then browses them by folder, or unticks "Only Show Selected" / goes
        back to the full tree to see what else is in a folder. (A group
        click in the old flat panel listed the files in the table instead:
        _show_bookmark_group.)"""
        from db_utils import _open_results_db, load_bookmark_entries
        self._bm_hide_summary()
        if not self._case_dir:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                entries = load_bookmark_entries(db, group_id)
        except Exception:
            return
        if not entries:
            self.status_bar.showMessage("This group has no bookmarked files.", 4000)
            return
        if self._selection_at_risk():
            choice = self._warn_before_losing_selection()
            if choice == "cancel":
                return
            if choice == "save" and not self._save_current_selection_as_new_group():
                return
        self._replace_selection_from_bookmark_entries(entries)
        self._active_bookmark_group_id = group_id
        self._active_bookmark_group_paths = {e["ui_path"] for e in entries}
        if self.center_tabs.currentIndex() != 0:
            self.center_tabs.setCurrentIndex(0)
        chk = getattr(self, "_selected_only_filter_chk", None)
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(True)
            chk.blockSignals(False)
        folder = _common_folder([e["ui_path"] for e in entries], self.folder_map)

        def open_folder():
            # in the "Selected" branch only: navigate_tree_to_path would fall
            # back to the full tree, undoing this
            root = self._selected_root_item
            if root is None:
                return
            item = self._expand_walk_to_path(folder, root_item=root) if folder else None
            if item is None or item.data(Qt.ItemDataRole.UserRole) != folder:
                item = root.child(0) if root.rowCount() else None   # no folder in common
            if item is not None:
                self._navigate_tree_select_and_open(item)
        self._apply_selected_only(True)
        if getattr(self, "_sel_plan_pending", False):
            self._sel_plan_then = getattr(self, "_sel_plan_then", []) + [open_folder]
        else:
            open_folder()
        n = len(entries)
        self.status_bar.showMessage(
            f"{n:,} bookmarked file{'' if n == 1 else 's'} ticked; the tree shows the selected files.", 6000)

    def _bm_branch_menu(self, menu, key):
        _tag, group_id, part, source = key
        if part == "files":
            menu.addAction("Show files in the File Browser").triggered.connect(
                lambda: self._bm_show_files(group_id))
        elif part == "searches":
            menu.addAction("Show log records in Keyword Search").triggered.connect(
                lambda: self._bm_open_searches(group_id))
        elif part == "artifacts" and source:
            menu.addAction("Open report").triggered.connect(
                lambda: self._bm_open_report(group_id, source))
        menu.addAction("Show summary").triggered.connect(
            lambda: self._bm_show_summary(group_id, None if part == "files" else part, source))

    # ── summary page ─────────────────────────────────────────────────────────

    def _bm_build_summary(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self._bm_title = QLabel()
        self._bm_title.setStyleSheet("font-weight: bold; padding: 2px 4px;")
        top.addWidget(self._bm_title, 1)
        back = QPushButton("Back to files")
        back.clicked.connect(self._bm_hide_summary)
        top.addWidget(back)
        layout.addLayout(top)
        table = QTableWidget(0, 5)
        table.setHorizontalHeaderLabels(["Type", "Name / Report", "Time (UTC)", "Detail", "Where"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.verticalHeader().setVisible(False)
        for column, width in enumerate((100, 220, 170, 520, 200)):
            table.horizontalHeader().resizeSection(column, width)
        table.horizontalHeader().setStretchLastSection(True)
        table.setSortingEnabled(True)
        table.doubleClicked.connect(lambda index: self._bm_go(self._bm_row_at(index.row())))
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._bm_summary_menu)
        layout.addWidget(table, 1)
        self._bm_table = table
        self._bm_summary_key = None
        return page

    def _bm_hide_summary(self):
        stack = getattr(self, "_file_stack", None)
        if stack is not None and stack.currentIndex() != 0:
            stack.setCurrentIndex(0)

    def _bm_show_summary(self, group_id, part=None, source=None):
        import off_window
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            return
        self._bm_summary_key = (group_id, part, source)

        def show(result, key=(group_id, part, source)):
            if self._bm_summary_key != key or getattr(self, "_case_dir", None) != case_dir:
                return
            name, rows = result
            if part:
                rows = [r for r in rows if r["part"] == part]
            if source:
                rows = [r for r in rows if r.get("record", {}).get("source") == source]
            what = {None: "all bookmarks", "searches": "Searches", "artifacts": "Artifacts",
                    "files": "Files"}[part]
            if source and rows:
                what = rows[0]["name"]
            self._bm_title.setText(f"{name} ▸ {what}: {len(rows):,}")
            self._bm_fill(rows)
        off_window.run("bookmark summary", __import__("bookmark_tree").load_group, case_dir, group_id,
                       done=show, failed=lambda message: self.status_bar.showMessage(
                           f"Could not read the bookmarks: {message}", 6000))
        if hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(0)
        self._file_stack.setCurrentIndex(1)

    def _bm_fill(self, rows):
        table = self._bm_table
        table.setSortingEnabled(False)
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            where = row.get("path") or (row.get("record") or {}).get("locator", {}).get("source_path") or ""
            if row["part"] == "artifacts":
                where = ""          # the report is in Name / Report; its script name means nothing here
            for c, text in enumerate((row["type"], row["name"], _utc(row["time"]), row["detail"], where)):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(ROW_ROLE, row)
                if c == 2 and row["time"] is not None:
                    item.setData(Qt.ItemDataRole.UserRole, row["time"])
                table.setItem(r, c, item)
        table.setSortingEnabled(True)

    def _bm_row_at(self, r):
        item = self._bm_table.item(r, 0)
        return item.data(ROW_ROLE) if item else None

    def _bm_summary_menu(self, pos):
        index = self._bm_table.indexAt(pos)
        row = self._bm_row_at(index.row()) if index.isValid() else None
        if not row:
            return
        menu = QMenu(self._bm_table)
        is_hit = (row.get("record") or {}).get("kind") == "search_hit"
        label = {"files": "Show in File Browser", "artifacts": "Open row in report",
                 "searches": "Open hit in Hex Viewer" if is_hit else "Show record"}[row["part"]]
        menu.addAction(label).triggered.connect(lambda: self._bm_go(row))
        if is_hit:
            menu.addAction("Show file in File Browser").triggered.connect(lambda: self._bm_hit_file(row))
        if row["time"] is not None and hasattr(self, "_timeline_show_around"):
            menu.addAction("Show activity around this time (Timeline)").triggered.connect(
                lambda: self._timeline_show_around(round(row["time"] * 1000), f"Bookmark: {row['name']}"))
        if row.get("record"):
            menu.addAction("Show kept copy…").triggered.connect(lambda: self._bm_show_copy(row))
            menu.addSeparator()
            menu.addAction("Remove bookmark").triggered.connect(lambda: self._bm_remove(row))
        menu.exec(self._bm_table.viewport().mapToGlobal(pos))

    # ── go to ────────────────────────────────────────────────────────────────

    def _bm_go(self, row):
        if not row:
            return
        if row["part"] == "files":
            self._bm_hide_summary()
            self.navigate_tree_to_path(row["path"])
        elif row["part"] == "artifacts":
            self._bm_open_report_row(row["record"])
        elif row["record"]["kind"] == "search_hit":
            self._bm_open_hit(row["record"])
        else:
            self._bm_show_copy(row)

    def _bm_open_hit(self, record):
        """A Keyword Search hit: at its offset in the Hex Viewer (a record
        of a decoded LevelDB/IndexedDB folder: that folder in the File
        Browser)."""
        data, term = record["data"], record["locator"].get("term") or ""
        if data.get("leveldb_folder"):
            self._bm_hide_summary()
            self.center_tabs.setCurrentIndex(0)
            self.navigate_tree_to_path(data["leveldb_folder"])
            self.status_bar.showMessage(
                f"Record {data.get('leveldb_record_index')} of {data['leveldb_folder']} (search “{term}”)", 8000)
            return
        offset, path = data.get("offset"), data.get("path") or ""
        if data.get("stored_path") and data.get("entry_path") and offset is not None:
            self._open_nested_hex_from_search(data["stored_path"], data["entry_path"], path, offset, term)
        elif data.get("physical") and offset is not None:
            self._open_hex_from_search(data["physical"], path, offset, term)
        else:
            self._bm_hit_file({"path": path, "record": record})
            return
        self.status_bar.showMessage(f"{path}  —  offset: {offset:,}  (bookmarked hit, “{term}”)", 8000)

    def _bm_hit_file(self, row):
        data = row["record"]["data"]
        path = data.get("leveldb_folder") or data.get("path") or row.get("path")
        self._bm_hide_summary()
        if path in self.folder_map:
            self.center_tabs.setCurrentIndex(0)
            self.navigate_tree_to_path(path)
        else:
            self._open_parent_folder_from_search(path, path)

    def _bm_open_report_row(self, record):
        import bookmark_records
        from db_utils import _open_results_db
        with closing(_open_results_db(self._case_dir)) as db:
            rowid = bookmark_records.find_report_row(db, record["source"], record["data"])
        if rowid is None:
            self.status_bar.showMessage(
                f"That row is no longer in “{record['source_label']}” (the report was run again "
                "or not at all); showing the bookmark's kept copy.", 8000)
            self._bm_show_copy({"name": record["source_label"], "record": record, "time": record["record_time"]})
            return
        self._art_jump_to_report_row(record["source"], rowid)

    def _bm_open_report(self, group_id, script):
        import bookmark_records
        from db_utils import _open_results_db
        with closing(_open_results_db(self._case_dir)) as db:
            for record in bookmark_records.load(db, group_id, bookmark_records.REPORT_ROW, script):
                rowid = bookmark_records.find_report_row(db, script, record["data"])
                if rowid is not None:
                    break
            else:
                rowid = None
        if rowid is None:
            self._bm_show_summary(group_id, "artifacts", script)
            self.status_bar.showMessage("None of these rows is in the report now; showing the kept copies.", 8000)
            return
        self._art_jump_to_report_row(script, rowid)

    def _bm_open_searches(self, group_id):
        """The group's log records in Keyword Search ▸ Unified Log's table."""
        import bookmark_records
        from db_utils import _open_results_db
        with closing(_open_results_db(self._case_dir)) as db:
            records = [r["data"] for r in bookmark_records.load(db, group_id, bookmark_records.LOG_RECORD)]
            name = (db.execute("SELECT name FROM bookmark_groups WHERE id = ?", (group_id,)).fetchone()
                    or ("",))[0]
        if not records:              # only Keyword Search hits: they are listed in the summary
            self._bm_show_summary(group_id, "searches")
            self.status_bar.showMessage(f"“{name}” has no bookmarked log records; its keyword hits "
                                        "are listed here (right-click one to open it).", 8000)
            return
        if hasattr(self, "_ul_show_records"):
            self._ul_show_records(records, f"Bookmarked log records in “{name}”: {len(records):,}")

    def _bm_show_copy(self, row):
        record = row["record"]
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Bookmark: {row['name']}")
        dialog.resize(760, 480)
        text = QPlainTextEdit(dialog)
        text.setReadOnly(True)
        lines = [f"{record['source_label'] or record['source']}", f"Time: {_utc(record['record_time'])}",
                 f"Bookmarked: {record['bookmarked_at']} UTC", ""]
        lines += [f"{key}: {value}" for key, value in record["data"].items() if value not in (None, "")]
        text.setPlainText("\n".join(lines))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(text)
        layout.addWidget(buttons)
        dialog.exec()

    def _bm_remove(self, row):
        import bookmark_records
        from db_utils import _open_results_db
        with closing(_open_results_db(self._case_dir)) as db:
            bookmark_records.remove(db, [row["record"]["id"]])
        if self._bm_summary_key:
            self._bm_show_summary(*self._bm_summary_key)
        self._refresh_bookmark_panel()
