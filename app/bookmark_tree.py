"""The bookmark panel as a tree, and the Bookmarks tab (2026-12-10, the
tab 2026-12-15, navigation 2026-12-17, owner design):

    ▼ All bookmarks (16)            click: every bookmark, every group
      ▼ Evidence (16)               click: every bookmark in the group
          Searches (3)              click: only those records, in the table
        ▼ Artifacts (5)             click: only those rows, in the table
            SMS Messages (2)        click: only that report's rows
          Files (8)                 click: only those files, in the table

The panel sits in the window's left column, so the same tree serves every
tab. The Bookmarks tab lists bookmarks in one table. All bookmarks is the
parent of the groups; a click lists every bookmark. A click on a group
that holds anything besides files opens that tab with every bookmark in
the group. A click on a group that holds only files opens those files in
the File Browser, the same as Open in File Browser on its Files branch,
whichever tab is showing. A case with no bookmarks does not
switch to the Bookmarks tab; the view that is open stays. That click
collapses every other group. The clicked group stays collapsed when it holds only files; any
other type opens it fully, reports included. A click on a child shows
only that type. A click on a row previews it with the viewer its type
already uses. There is no double-click. A right-click is how a row goes
back to where it came from.

A file goes to the File Browser: nothing ticked, that file shown in its
folder with the other files there. A picture or video also offers the
Media Browser. An artifact goes to its row in the report; a chat report
also offers the chat thread. A search goes to the File Browser with that
file selected. The Files child still opens those files in the File Browser
or the Media Browser. Open report switches to the Artifact Viewer and
shows that report's rows. No item offers Show in Bookmarks tab.

While a bookmark view is current, the Media Browser shows that view's
media files. It does not keep the previous folder's selection and present
it as the bookmarks. On the Bookmarks tab the folder tree and the
Selected Files row are hidden; the File Browser still shows both.
Report rows and log records are bookmark_records
(each with its own copy of the values); files are bookmark_entries.
"""

from contextlib import closing
from datetime import datetime, timezone

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMenu,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

ROLE = Qt.ItemDataRole.UserRole
ROW_ROLE = Qt.ItemDataRole.UserRole + 1
PART_LABELS = {"searches": "Searches", "artifacts": "Artifacts", "files": "Files"}
# The tree parent of every bookmark group. A click lists every group.
ALL_BOOKMARKS = "__bm_all__"
SHOW_FILE = "Show in File Browser"
OPEN_MEDIA = "Open in Media Browser"
SHOW_REPORT_ROW = "Show row in report"
OPEN_CHAT = "Open chat thread"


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
            if item.isHidden():
                continue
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


def preview_kind(row, is_media) -> str:
    """What a click of this bookmark previews: the file preview, the media
    preview, a keyword hit's hex, or the kept text of a report row or log
    record. *is_media(path)* is the app's own media check."""
    if row.get("part") == "files":
        return "media" if is_media(row.get("path") or "") else "file"
    kind = (row.get("record") or {}).get("kind")
    if kind == "search_hit":
        return "hit"
    if row.get("part") == "artifacts":
        return "report"
    return "log"


def _search_browser_path(row) -> str:
    """The File Browser path of a search bookmark, or "" when it has none.
    A keyword hit uses its file (a LevelDB hit, the folder the record is
    in). A log record uses its trace file."""
    record = row.get("record") or {}
    data = record.get("data") or {}
    kind = record.get("kind")
    if kind == "search_hit":
        return data.get("path") or data.get("leveldb_folder") or row.get("path") or ""
    if kind == "log_record":
        return (data.get("source_path")
                or (record.get("locator") or {}).get("source_path") or "")
    return ""


def row_open_actions(row, is_media, is_chat=None) -> list:
    """Right-click labels for one bookmark row. This is how a row goes
    back to where it came from. A click previews; nothing is on double-click.

    A file opens in the File Browser, and in the Media Browser when it is
    media. An artifact opens on its row in the report; *is_chat(script)*
    true also offers the chat thread. A search with a file opens in the
    File Browser."""
    if not row:
        return []
    part = row.get("part")
    if part == "files":
        actions = [SHOW_FILE]
        if is_media(row.get("path") or ""):
            actions.append(OPEN_MEDIA)
        return actions
    if part == "artifacts":
        actions = [SHOW_REPORT_ROW]
        script = (row.get("record") or {}).get("source")
        if script and is_chat and is_chat(script):
            actions.append(OPEN_CHAT)
        return actions
    if part == "searches" and _search_browser_path(row):
        return [SHOW_FILE]
    return []


def branch_actions(part, source=None) -> list:
    """Right-click labels for a child under a bookmark group. Searches
    and the Artifacts heading have none. A report opens in the Artifact
    Viewer. Files open in the File Browser or the Media Browser. No item
    offers Show in Bookmarks tab."""
    if part == "files":
        return ["Open in File Browser", "Open in Media Browser"]
    if part == "artifacts" and source:
        return ["Open report"]
    return []


def open_bookmarks_tab(total, on_tab) -> bool:
    """Whether a bookmark click may switch to the Bookmarks tab.
    A case whose bookmark count is zero stays on the current view.
    Choosing the Bookmarks tab itself still shows the empty list.
    An unknown count (None, before the panel has loaded) still switches."""
    if on_tab:
        return True
    return total != 0


def show_files_in_browser(n_files, n_records) -> bool:
    """A group click opens the File Browser, the same as Open in File
    Browser on Files, when the group holds files and nothing else.
    Any other bookmark in the group keeps the Bookmarks tab."""
    return bool(n_files and not n_records)


def group_expands_fully(n_other) -> bool:
    """A clicked group stays collapsed only when every bookmark in it is a
    file. Any other type opens the group fully."""
    return bool(n_other)


def media_paths(rows, is_media) -> list:
    """File bookmarks that are media, in list order, each path once."""
    return paths_that_are_media(
        (row.get("path") or "" for row in rows if row.get("part") == "files"), is_media)


def paths_that_are_media(paths, is_media) -> list:
    out = []
    for path in paths:
        if path and is_media(path) and path not in out:
            out.append(path)
    return out


def bookmark_media_selection(paths, pending):
    """Which media item to select after a bookmark click. A path from the
    folder that was open before is not one of these bookmarks, so it is
    not selected and must not stay on screen as if it were."""
    if pending and pending in paths:
        return pending
    return None


def insitu_jumps(path, is_media) -> list:
    """Right-click actions for a file shown in place from a bookmark group:
    (label, target). Always the Bookmarks tab; the Media Browser as well
    when the file is media."""
    actions = [("Show in Bookmarks", "bookmarks")]
    if path and is_media(path):
        actions.append(("Open in Media Browser", "media"))
    return actions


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


def load_all(case_dir):
    """Every bookmark in the case, each row tagged with its group. Qt-free."""
    from db_utils import _open_results_db, load_bookmark_groups
    with closing(_open_results_db(case_dir)) as db:
        groups = load_bookmark_groups(db)
    rows = []
    for group in groups:
        name, group_rows = load_group(case_dir, group["id"])
        for row in group_rows:
            row = dict(row)
            row["group"] = name
            row["group_id"] = group["id"]
            rows.append(row)
    return rows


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
        total = n_files + n_rows + n_logs
        group_item.setText(f"{group['name']}  ({total:,})")
        for part, n in (("searches", n_logs), ("artifacts", n_rows), ("files", n_files)):
            child = BookmarkItem(f"{PART_LABELS[part]}  ({n:,})")
            child.setData(ROLE, ("bm", group_id, part, None))
            group_item.addChild(child)
            if part == "artifacts":
                for script, (label, count) in sorted(reports.items(), key=lambda kv: kv[1][0].casefold()):
                    report = BookmarkItem(f"{label}  ({count:,})")
                    report.setData(ROLE, ("bm", group_id, "artifacts", script))
                    child.addChild(report)
        return total

    def _bm_clicked(self, key):
        """A child: only that type (or that one report) in the Bookmarks table."""
        _tag, group_id, part, source = key
        self._bm_show_summary(group_id, part, source)

    def _bm_show_files(self, group_id):
        """The Files branch, and a group click: the group's files become
        the ticked selection, the folder tree switches to "Selected" with
        "Only Show Selected" on, and the File Browser opens their common
        folder there. The examiner then browses them by folder, or unticks
        "Only Show Selected" / goes back to the full tree to see what else
        is in a folder. Returns whether any files were shown. (A group
        click in the old flat panel listed the files in the table instead:
        _show_bookmark_group.)"""
        from db_utils import _open_results_db, load_bookmark_entries
        self._bm_hide_summary()
        if not self._case_dir:
            return False
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                entries = load_bookmark_entries(db, group_id)
        except Exception:
            return False
        if not entries:
            self.status_bar.showMessage("This group has no bookmarked files.", 4000)
            return False
        if self._selection_at_risk():
            choice = self._warn_before_losing_selection()
            if choice == "cancel":
                return False
            if choice == "save" and not self._save_current_selection_as_new_group():
                return False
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
        media = paths_that_are_media((e["ui_path"] for e in entries), self._is_media_file)

        def open_folder():
            # in the "Selected" branch only: navigate_tree_to_path would fall
            # back to the full tree, undoing this. The flag keeps that
            # navigation from clearing the bookmark media hold this click sets.
            self._bm_opening_folder = True
            try:
                root = self._selected_root_item
                if root is not None:
                    item = self._expand_walk_to_path(folder, root_item=root) if folder else None
                    if item is None or item.data(Qt.ItemDataRole.UserRole) != folder:
                        item = root.child(0) if root.rowCount() else None   # no folder in common
                    if item is not None:
                        self._navigate_tree_select_and_open(item)
            finally:
                self._bm_opening_folder = False
            self._arm_bookmark_media(media)
        self._apply_selected_only(True)
        if getattr(self, "_sel_plan_pending", False):
            self._sel_plan_then = getattr(self, "_sel_plan_then", []) + [open_folder]
        else:
            open_folder()
        n = len(entries)
        self.status_bar.showMessage(
            f"{n:,} bookmarked file{'' if n == 1 else 's'} ticked; the tree shows the selected files.", 6000)
        self._bm_expand_group(group_id)
        return True

    def _bm_group_has_records(self, group_id) -> bool:
        import bookmark_records
        from db_utils import _open_results_db
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                mine = bookmark_records.counts(db).get(group_id, {})
        except Exception:
            return False
        reports = mine.get(bookmark_records.REPORT_ROW, {})
        n_rows = sum(n for _label, n in reports.values()) if isinstance(reports, dict) else 0
        n_logs = mine.get(bookmark_records.LOG_RECORD, 0) + mine.get(bookmark_records.SEARCH_HIT, 0)
        return bool(n_rows or n_logs)

    def _bm_group_counts(self, group_id):
        """(file bookmarks, other bookmarks) for this group."""
        import bookmark_records
        from db_utils import _open_results_db, load_bookmark_entries
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                return (len(load_bookmark_entries(db, group_id)),
                        len(bookmark_records.load(db, group_id)))
        except Exception:
            return 0, 0

    def _bm_activate_group(self, group_id):
        """A group click lists every bookmark in the group on the
        Bookmarks tab. A group that holds only files opens them in the
        File Browser, the same as Open in File Browser on Files, from
        whichever tab is showing."""
        n_files, n_records = self._bm_group_counts(group_id)
        self._bm_expand_group(group_id)
        if show_files_in_browser(n_files, n_records):
            self._bm_show_files(group_id)
            return
        self._bm_show_summary(group_id)

    def _bm_other_types(self, item) -> int:
        """Bookmark types under this group other than files, ignoring an
        empty branch ("Searches  (0)")."""
        n = 0
        for i in range(item.childCount()):
            child = item.child(i)
            key = child.data(ROLE)
            if not isinstance(key, tuple) or len(key) < 3 or key[2] == "files":
                continue
            if child.text().endswith("(0)"):
                continue
            n += 1
        return n

    def _bm_group_items(self):
        """The bookmark groups, which sit under All bookmarks. That parent
        stays open so the groups stay on screen."""
        tree = getattr(self, "_bookmark_list", None)
        if tree is None:
            return
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            if item.data(ROLE) == ALL_BOOKMARKS:
                item.setExpanded(True)
                for c in range(item.childCount()):
                    yield item.child(c)
            elif isinstance(item.data(ROLE), int):
                yield item

    def _bm_expand_group(self, group_id):
        """One group is current. Every other group collapses. This group
        stays collapsed when it holds only files. Any other bookmark type
        opens it fully, so the reports under Artifacts are visible.
        All bookmarks stays open."""
        tree = getattr(self, "_bookmark_list", None)
        if tree is None or group_id is None:
            return
        self._bm_expanded_group_id = group_id
        chosen = None
        for item in self._bm_group_items():
            if item.data(ROLE) != group_id:
                item.setExpanded(False)
                continue
            chosen = item
        if chosen is None:
            tree.fit_height()
            return

        def open_all(node):
            node.setExpanded(True)
            for c in range(node.childCount()):
                open_all(node.child(c))

        if group_expands_fully(self._bm_other_types(chosen)):
            open_all(chosen)
        else:
            chosen.setExpanded(False)
        tree.scrollToItem(chosen)
        tree.fit_height()

    def _bm_branch_menu(self, menu, key):
        """A Files child opens in the File Browser or the Media Browser.
        A report opens in the Artifact Viewer. Searches, and the Artifacts
        heading, have no menu. triggered passes the action's checked flag,
        so that flag is not the group id."""
        _tag, group_id, part, source = key
        for label in branch_actions(part, source):
            if label == "Open in File Browser":
                menu.addAction(label).triggered.connect(
                    lambda _checked=False, gid=group_id: self._bm_show_files(gid))
            elif label == "Open in Media Browser":
                menu.addAction(label).triggered.connect(
                    lambda _checked=False, gid=group_id: self._bm_open_group_media(gid))
            elif label == "Open report":
                menu.addAction(label).triggered.connect(
                    lambda _checked=False, gid=group_id, s=source: self._bm_open_report(gid, s))

    def _bm_open_group_media(self, group_id):
        """The Files child's pictures and videos, in the Media Browser."""
        from db_utils import _open_results_db, load_bookmark_entries
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                entries = load_bookmark_entries(db, group_id)
        except Exception:
            return
        paths = paths_that_are_media(
            (e["ui_path"] for e in entries), self._is_media_file)
        self._arm_bookmark_media(paths)
        self._pending_media_selection = paths[0] if paths else None
        if not hasattr(self, "center_tabs"):
            return
        if self.center_tabs.currentIndex() == 1:
            self._show_bookmarked_media(paths, select=self._pending_media_selection)
        else:
            self.center_tabs.setCurrentIndex(1)

    def _bm_add_insitu_jumps(self, menu, ui_path):
        """On a file or folder shown from a bookmark group: jump to the
        Bookmarks tab, or to the Media Browser when the file is media."""
        if not getattr(self, "_active_bookmark_group_id", None) or not ui_path:
            return
        paths = getattr(self, "_active_bookmark_group_paths", ()) or ()
        if ui_path not in paths and not any(
                p == ui_path or p.startswith(ui_path + "/") for p in paths):
            return
        menu.addSeparator()
        group_id = self._active_bookmark_group_id
        for label, target in insitu_jumps(ui_path, self._is_media_file):
            if target == "bookmarks":
                menu.addAction(label).triggered.connect(
                    lambda _checked=False, gid=group_id: self._bm_show_summary(gid, "files"))
            elif target == "media":
                menu.addAction(label).triggered.connect(
                    lambda _checked=False, path=ui_path: self._bm_go_media(path))

    # ── summary page ─────────────────────────────────────────────────────────

    def _bm_build_summary(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self._bm_title = QLabel()
        self._bm_title.setStyleSheet("font-weight: bold; padding: 2px 4px;")
        top.addWidget(self._bm_title, 1)
        layout.addLayout(top)
        table = QTableWidget(0, 6)
        table.setHorizontalHeaderLabels(
            ["Group", "Type", "Name / Report", "Time (UTC)", "Detail", "Where"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.verticalHeader().setVisible(False)
        for column, width in enumerate((140, 100, 220, 170, 420, 200)):
            table.horizontalHeader().resizeSection(column, width)
        table.horizontalHeader().setStretchLastSection(True)
        table.setSortingEnabled(True)
        table.clicked.connect(lambda index: self._bm_preview(self._bm_row_at(index.row())))
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._bm_summary_menu)
        layout.addWidget(table, 1)
        self._bm_table = table
        self._bm_summary_key = None
        return page

    def _bm_hide_summary(self):
        """The file table is always the File Browser's page. Older cases
        put the bookmark list in its place; a folder listing still asks
        for that page back."""
        stack = getattr(self, "_file_stack", None)
        if stack is not None and stack.currentIndex() != 0:
            stack.setCurrentIndex(0)

    def _bm_file_browser_chrome(self, show: bool) -> None:
        """The folder tree and the Selected Files row belong to the File
        Browser. The Bookmarks tab hides both. The tree model and the row
        stay, and come back when the File Browser (or any other tab that
        shows this column) is selected."""
        sized = getattr(self, "_bm_panel_user_sized", False)
        bar = getattr(self, "_folder_tree_bar", None)
        if bar is not None and bar.isHidden() == show:
            bar.setVisible(show)
        view = getattr(self, "tree_view", None)
        if view is not None and view.isHidden() == show:
            view.setVisible(show)
        item = getattr(self, "_selected_files_item", None)
        if item is not None and item.isHidden() == show:
            item.setHidden(not show)
        listing = getattr(self, "_bookmark_list", None)
        if listing is not None:
            listing.fit_height()
        self._bm_panel_user_sized = sized

    def _bm_on_tab(self) -> bool:
        index = getattr(self, "_BOOKMARKS_TAB_INDEX", None)
        tabs = getattr(self, "center_tabs", None)
        return index is not None and tabs is not None and tabs.currentIndex() == index

    def _bm_refuse_empty(self) -> bool:
        """True when this click must leave the open view as it is: the
        case has no bookmarks, and the Bookmarks tab is not already showing."""
        if open_bookmarks_tab(getattr(self, "_bm_bookmark_total", None), self._bm_on_tab()):
            return False
        if hasattr(self, "status_bar"):
            self.status_bar.showMessage("No bookmarks.", 4000)
        return True

    def _bm_open_tab(self):
        index = getattr(self, "_BOOKMARKS_TAB_INDEX", None)
        if index is not None and hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(index)

    def _bm_show_all(self):
        """Every bookmark, every group, on the Bookmarks tab. No
        bookmarks at all: stay on the current view."""
        import off_window
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir or self._bm_refuse_empty():
            return
        self._bm_set_list(("all", None, None))

        def show(rows, key=("all", None, None)):
            if self._bm_summary_key != key or getattr(self, "_case_dir", None) != case_dir:
                return
            self._bm_title.setText(f"All bookmarks: {len(rows):,}")
            self._bm_fill(rows)
            self._arm_bookmark_media(media_paths(rows, self._is_media_file))
        off_window.run("bookmark summary", __import__("bookmark_tree").load_all, case_dir,
                       done=show, failed=lambda message: self.status_bar.showMessage(
                           f"Could not read the bookmarks: {message}", 6000))
        self._bm_open_tab()

    def _bm_show_summary(self, group_id, part=None, source=None):
        import off_window
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir or self._bm_refuse_empty():
            return
        self._bm_set_list((group_id, part, source))

        def show(result, key=(group_id, part, source)):
            if self._bm_summary_key != key or getattr(self, "_case_dir", None) != case_dir:
                return
            name, rows = result
            if part:
                rows = [r for r in rows if r["part"] == part]
            if source:
                rows = [r for r in rows if r.get("record", {}).get("source") == source]
            for row in rows:
                row["group"] = name
                row["group_id"] = group_id
            what = {None: "all bookmarks", "searches": "Searches", "artifacts": "Artifacts",
                    "files": "Files"}[part]
            if source and rows:
                what = rows[0]["name"]
            self._bm_title.setText(f"{name} ▸ {what}: {len(rows):,}")
            self._bm_fill(rows)
            self._arm_bookmark_media(media_paths(rows, self._is_media_file))
        off_window.run("bookmark summary", __import__("bookmark_tree").load_group, case_dir, group_id,
                       done=show, failed=lambda message: self.status_bar.showMessage(
                           f"Could not read the bookmarks: {message}", 6000))
        self._bm_open_tab()

    def _bm_set_list(self, key):
        """Another list on the Bookmarks tab (all, a group, or one part of
        it): the row previewed from the last list is forgotten and the
        preview emptied, so an artifact's preview does not stay up over a
        Files list. The same list again (after a remove) keeps both."""
        if key != self._bm_summary_key:
            self._bm_last_row = None
            for clear in ("_clear_hex_preview", "_clear_sqlite_preview", "_clear_segb_preview"):
                if hasattr(self, clear):
                    getattr(self, clear)()
        self._bm_summary_key = key

    def _bm_clear_for_case(self):
        """Another case is opening: none of this case's bookmarks stay on
        the Bookmarks tab (its list, title, chosen group or last previewed
        row). The tab lists the new case's bookmarks when next shown."""
        self._bm_summary_key = None
        self._bm_last_row = None
        table = getattr(self, "_bm_table", None)
        if table is not None:
            table.setRowCount(0)
        title = getattr(self, "_bm_title", None)
        if title is not None:
            title.setText("")

    def _bm_fill(self, rows):
        table = self._bm_table
        table.setSortingEnabled(False)
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            where = row.get("path") or (row.get("record") or {}).get("locator", {}).get("source_path") or ""
            if row["part"] == "artifacts":
                where = ""          # the report is in Name / Report; its script name means nothing here
            cells = (row.get("group") or "", row["type"], row["name"],
                     _utc(row["time"]), row["detail"], where)
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 0:
                    item.setData(ROW_ROLE, row)
                if c == 3 and row["time"] is not None:
                    item.setData(Qt.ItemDataRole.UserRole, row["time"])
                table.setItem(r, c, item)
        table.setSortingEnabled(True)

    def _bm_row_at(self, r):
        item = self._bm_table.item(r, 0)
        return item.data(ROW_ROLE) if item else None

    def _bm_summary_menu(self, pos):
        index = self._bm_table.indexAt(pos)
        row = self._bm_row_at(index.row()) if index.isValid() else None
        labels = row_open_actions(row, self._is_media_file, self._bm_script_is_chat) if row else []
        if not labels:
            return
        menu = QMenu(self._bm_table)
        for label in labels:
            menu.addAction(label).triggered.connect(
                lambda _checked=False, r=row, lab=label: self._bm_open_label(r, lab))
        menu.exec(self._bm_table.viewport().mapToGlobal(pos))

    def _bm_script_is_chat(self, script) -> bool:
        """True when this report is a chat (it declares chat_groups)."""
        if not script or not hasattr(self, "_art_chat_key_column"):
            return False
        try:
            return bool(self._art_chat_key_column(script))
        except Exception:
            return False

    def _bm_open_label(self, row, label):
        """One right-click action. The first one for each kind is also
        what _bm_go does."""
        if label == SHOW_FILE:
            if row.get("part") == "files":
                self._bm_go_file(row)
            else:
                self._bm_show_search_in_browser(row)
        elif label == OPEN_MEDIA:
            self._bm_go_media(row.get("path") or "")
            if row.get("group_id") is not None:
                self._bm_expand_group(row["group_id"])
        elif label == SHOW_REPORT_ROW:
            self._bm_open_report_row(row["record"])
        elif label == OPEN_CHAT:
            self._bm_open_chat_thread(row["record"])

    # ── go to ────────────────────────────────────────────────────────────────

    def _bm_go(self, row):
        """The row's main way back. A click only previews, so this runs
        from the right-click menu, not from a double-click. A file goes
        to its folder. An artifact goes to its row in the report. A
        search goes to the File Browser with that file selected."""
        if not row:
            return
        actions = row_open_actions(row, self._is_media_file, self._bm_script_is_chat)
        if actions:
            self._bm_open_label(row, actions[0])

    def _bm_go_file(self, row):
        """One file in the File Browser: nothing ticked, that file shown
        in its folder with the other files there."""
        self._bm_show_file_in_folder(row.get("path") or "", row.get("group_id"))

    def _bm_show_file_in_folder(self, path, group_id=None):
        """Nothing ticked. The file's own folder is open on the full tree,
        so the other files in that folder are listed, and this file is
        the one on screen."""
        if not path:
            return
        if self._selection_at_risk():
            choice = self._warn_before_losing_selection()
            if choice == "cancel":
                return
            if choice == "save" and not self._save_current_selection_as_new_group():
                return
        self._bookmark_media_hold = False
        self._bookmark_media_paths = []
        self._checked_folders.clear()
        self._checked_files.clear()
        self._deselect_all_files()
        if getattr(self, "_selected_only_mode", False):
            self._apply_selected_only(False)
        if hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(0)
        folder_map = getattr(self, "folder_map", None) or {}
        if path in folder_map:
            self.navigate_tree_to_path(path)
            shown = path
        else:
            folder = path.rsplit("/", 1)[0] if "/" in path else ""
            self.navigate_tree_to_path(folder)
            shown = folder
            self._bm_select_file_later(path)
        if group_id is not None:
            self._bm_expand_group(group_id)
        name = path.rsplit("/", 1)[-1]
        where = self._display_path(shown) if hasattr(self, "_display_path") else (shown or "/")
        self.status_bar.showMessage(
            f"{name} — in {where or '/'}, with the other files there. Nothing is ticked.", 6000)

    def _bm_show_search_in_browser(self, row):
        """The search bookmark's file in the File Browser, that file
        selected. Ticks already made are left as they are. A LevelDB hit
        selects the record in its folder."""
        record = row.get("record") or {}
        data = record.get("data") or {}
        path = _search_browser_path(row)
        if not path and not data.get("leveldb_folder"):
            return
        self._bookmark_media_hold = False
        folder = data.get("leveldb_folder")
        index = data.get("leveldb_record_index")
        if folder and index is not None and hasattr(self, "navigate_tree_to_path"):
            vpath = self._bm_leveldb_record_path(folder, index) or (
                path if path and path != folder else None)
            if hasattr(self, "center_tabs"):
                self.center_tabs.setCurrentIndex(0)
            self.navigate_tree_to_path(folder)
            if vpath:
                self._bm_select_file_later(vpath)
            return
        if not path:
            return
        if hasattr(self, "_open_parent_folder_from_search"):
            self._open_parent_folder_from_search(path, path)
            return
        if hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(0)
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        self.navigate_tree_to_path(folder)
        self._bm_select_file_later(path)

    def _bm_select_file_later(self, path):
        """Select *path* in the file table once the folder it was opened
        in has its rows. The callable is kept: a bare timer callback can
        be collected before it runs."""
        def select(p=path):
            if hasattr(self, "_select_file_in_table"):
                self._select_file_in_table(p)
        self._bm_pending_file_select = select
        QTimer.singleShot(0, select)

    def _bm_leveldb_record_path(self, folder, index):
        """The virtual path of LevelDB record *index*, once the folder is
        decoded. None when it cannot be resolved; the folder is still opened."""
        decoded = getattr(self, "_leveldb_folder_map", None) or {}
        if folder not in decoded and hasattr(self, "_decode_leveldb_folder"):
            try:
                if not self._decode_leveldb_folder(folder):
                    return None
            except Exception:
                return None
            decoded = getattr(self, "_leveldb_folder_map", None) or {}
        entry = decoded.get(folder) or {}
        vpaths = entry.get("record_vpaths") or []
        if isinstance(index, int) and 0 <= index < len(vpaths):
            return vpaths[index]
        return None

    def _bm_go_media(self, path):
        """That picture or video in the Media Browser, among the bookmark
        view's media. The previous folder's selection is not carried over."""
        paths = list(getattr(self, "_bookmark_media_paths", None) or [])
        if path and path not in paths:
            paths.append(path)
        self._bookmark_media_paths = paths
        self._bookmark_media_hold = True
        self._pending_media_selection = path
        if hasattr(self, "center_tabs") and self.center_tabs.currentIndex() == 1:
            self._show_bookmarked_media(paths, select=path)
        elif hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(1)

    def _bm_preview(self, row, open_media=True):
        """A click: the preview this kind of bookmark already uses, without
        leaving the Bookmarks tab. *open_media* is false when the tab is
        shown again, so the picture window is not opened a second time."""
        if not row:
            return
        self._bm_last_row = row
        kind = preview_kind(row, self._is_media_file)
        if kind == "media":
            path = row.get("path") or ""
            self._load_media_item_preview(path)
            if open_media:
                self._open_media_full_view(path)
        elif kind == "file":
            path = row.get("path") or ""
            if path in getattr(self, "_nested_virtual_paths", ()):
                self._load_virtual_entry_preview(path)
            elif path:
                self._load_file_preview(path)
        elif kind == "hit":
            self._bm_preview_hit(row["record"])
        else:
            self._bm_preview_text(row)

    def _bm_resync_preview(self):
        row = getattr(self, "_bm_last_row", None)
        if row:
            self._bm_preview(row, open_media=False)
        elif hasattr(self, "_clear_hex_preview"):
            self._clear_hex_preview()

    def _bm_preview_text(self, row):
        record = row.get("record") or {}
        when = record.get("record_time") if record else row.get("time")
        lines = [record.get("source_label") or record.get("source") or row.get("name") or "",
                 f"Time: {_utc(when)}", ""]
        for key, value in (record.get("data") or {}).items():
            if value not in (None, ""):
                lines.append(f"{key}: {value}")
        self._load_text_preview("\n".join(lines), row.get("name") or "Bookmark")

    def _bm_preview_hit(self, record):
        """The hit in the hex viewer, staying on the Bookmarks tab. A
        LevelDB record has no single offset, so its kept text is shown."""
        data, term = record["data"], (record.get("locator") or {}).get("term") or ""
        if data.get("leveldb_folder"):
            self._load_text_preview(
                f"LevelDB record {data.get('leveldb_record_index')} of {data['leveldb_folder']}\n"
                f"Search “{term}”\n\n{data.get('context') or ''}",
                data["leveldb_folder"])
            return
        offset, path = data.get("offset"), data.get("path") or ""
        self.preview_tabs.setCurrentIndex(0)
        if data.get("stored_path") and data.get("entry_path") and offset is not None:
            self._open_nested_hex_from_search(data["stored_path"], data["entry_path"], path, offset, term)
        elif data.get("physical") and offset is not None:
            self._open_hex_from_search(data["physical"], path, offset, term)
        else:
            self._bm_preview_text({"name": path, "record": record})

    def _arm_bookmark_media(self, paths):
        """While this bookmark view is current, the Media Browser shows
        these files. An empty list is still a hold: the previous folder's
        pictures must not stay on screen as if they were the bookmarks."""
        self._bookmark_media_hold = True
        self._bookmark_media_paths = list(paths)
        pending = getattr(self, "_pending_media_selection", None)
        if pending not in self._bookmark_media_paths:
            self._pending_media_selection = None
        if hasattr(self, "center_tabs") and self.center_tabs.currentIndex() == 1:
            self._show_bookmarked_media(self._bookmark_media_paths, select=self._pending_media_selection)

    def _show_bookmarked_media(self, paths, select=None):
        paths = list(paths)
        select = bookmark_media_selection(paths, select)
        self._media_showing_embedded = False
        self._media_showing_user_only = False
        self._media_context = tuple(paths)
        self._pending_media_selection = select
        self._selected_media_path = select
        if hasattr(self, "_media_type_all_btn"):
            self._media_type_filter = "all"
            self._media_type_all_btn.setChecked(True)
        self._start_thumbnail_load(paths, len(paths), " bookmarked" if paths else "")
        if not paths and hasattr(self, "_media_status"):
            self._media_status.setText("No bookmarked media.")
            self._selected_media_path = None

    def _bm_take_media_tab(self) -> bool:
        """True when this switch to the Media Browser should show the
        bookmark view's media, not the last folder's selection."""
        if not getattr(self, "_bookmark_media_hold", False):
            return False
        paths = list(getattr(self, "_bookmark_media_paths", None) or [])
        select = bookmark_media_selection(paths, getattr(self, "_pending_media_selection", None))
        self._pending_media_selection = None
        self._show_bookmarked_media(paths, select=select)
        return True

    def _bm_open_hit(self, record):
        """A Keyword Search hit: at its offset in the Hex Viewer (a record
        of a decoded LevelDB/IndexedDB folder: that folder in the File
        Browser)."""
        data, term = record["data"], record["locator"].get("term") or ""
        if data.get("leveldb_folder"):
            self._bm_hide_summary()
            self._bookmark_media_hold = False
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

    def _bm_locate_report_row(self, record):
        """The current report's rowid for this bookmark, or None when the
        report no longer has that row."""
        import bookmark_records
        from db_utils import _open_results_db
        with closing(_open_results_db(self._case_dir)) as db:
            return bookmark_records.find_report_row(db, record["source"], record["data"])

    def _bm_missing_report_row(self, record):
        self.status_bar.showMessage(
            f"That row is no longer in “{record['source_label']}” (the report was run again "
            "or not at all); showing the bookmark's kept copy.", 8000)
        self._bm_show_copy({"name": record["source_label"], "record": record, "time": record["record_time"]})

    def _bm_open_report_row(self, record):
        """The row in the report (the parent of a chat), not the thread."""
        rowid = self._bm_locate_report_row(record)
        if rowid is None:
            self._bm_missing_report_row(record)
            return
        self._art_jump_to_report_row(record["source"], rowid)

    def _bm_open_chat_thread(self, record):
        """That row inside its chat thread."""
        rowid = self._bm_locate_report_row(record)
        if rowid is None:
            self._bm_missing_report_row(record)
            return
        self._art_jump_to_chat_row(record["source"], rowid)

    def _bm_open_report(self, group_id, script):
        """That report in the Artifact Viewer, with its rows. A bookmarked
        row that is still in the report is the one selected."""
        import bookmark_records
        from db_utils import _open_results_db
        rowid = None
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                for record in bookmark_records.load(db, group_id, bookmark_records.REPORT_ROW, script):
                    found = bookmark_records.find_report_row(db, script, record["data"])
                    if found is not None:
                        rowid = found
                        break
        except Exception:
            rowid = None
        if rowid is not None:
            self._art_jump_to_report_row(script, rowid)
            return
        if hasattr(self, "center_tabs"):
            self.center_tabs.setCurrentIndex(3)
        self._art_show_report(script)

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
