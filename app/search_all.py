"""Keyword Search ▸ "Search All": one term searched four ways at once, file
and folder names, file content, the Unified Log and the reports, each into
the table its own mode uses. A row of tabs over the results, one per part,
each with its count; one part's table shows at a time:

    [File & folder names (12)] [File content (1,100 hits in 40 files)] [Unified Log (85)] [Reports (43)]

A search opens on the first part (in that order) that has results, until
the examiner picks a tab (owner request 2026-12-16; the tree with every
table stacked under one another was hard to read). The Tree / Table
dropdown (search_layout_combo) switches the tab shown: content as in
Keyword mode (tree by default), names grouped by folder and report rows
by report (table by default); the Unified Log is a table only. Right-click
a tab to open the part in its own mode (the same results stay in its table). The content search runs as Keyword mode runs it (Process Case
reminder, progress window); it stops every other search when it starts, so
the other three are started just after that (_sa_content_started).
A mixin KeywordSearchMixin inherits: it overrides the Unified Log and Reports
row and done handlers to keep the tree's counts, then calls theirs."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QAbstractItemView, QApplication, QMenu, QTabBar, QTableView, QTreeView

PARTS = ("names", "content", "unified_log", "reports")
PART_LABELS = {"names": "File & folder names", "content": "File content",
               "unified_log": "Unified Log", "reports": "Reports"}
PART_MODES = {"names": "names", "content": "keyword", "unified_log": "unified_log", "reports": "reports"}
NAMES_COLUMNS = ("Name", "Kind", "Path")
NAMES_LIMIT = 50_000           # rows put in the names table; the tree says when more were found
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
PART_ROLE = Qt.ItemDataRole.UserRole
import itertools as _itertools
_KEEP_SEQ = _itertools.count(1)
TREE_PARTS = ("names", "reports")   # a Tree view of their own in Search All
TREE_EXPAND_GROUPS = 50             # groups opened when the tree has no more than this
RECENT_LIMIT = 20


def save_recent(case_dir, mode, term, scope="", detail=None):
    """Keep a Reports or Search All search for Recent (caseresults.db
    recent_mode_searches; one per mode, term and scope). Qt-free."""
    import json
    import time
    from contextlib import closing
    from db_utils import _open_results_db
    with closing(_open_results_db(case_dir)) as db:
        db.execute(
            "INSERT INTO recent_mode_searches (mode, term, scope, detail, used_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(mode, term, scope) DO UPDATE SET detail=excluded.detail, used_at=excluded.used_at",
            (mode, term, scope or "", json.dumps(detail or {}), time.time()))
        db.commit()


def keep_search(case_dir, mode, term, scope, detail, parts):
    """A finished Reports or Search All search for Recent: the entry and
    the rows each part showed (*parts*: {part: (rows, count)}), so it opens
    again as it was. Qt-free (run off the window thread)."""
    import json
    import time
    import zlib
    from contextlib import closing
    from db_utils import _open_results_db
    save_recent(case_dir, mode, term, scope, {**(detail or {}), "kept_parts": sorted(parts)})
    with closing(_open_results_db(case_dir)) as db:
        db.execute("DELETE FROM kept_search_parts WHERE mode = ? AND term = ? AND scope = ?",
                   (mode, term, scope or ""))
        db.executemany(
            "INSERT INTO kept_search_parts (mode, term, scope, part, run_at, count, rows) "
            "VALUES (?,?,?,?,?,?,?)",
            [(mode, term, scope or "", part, time.time(), count,
              zlib.compress(json.dumps(rows, ensure_ascii=False).encode("utf-8"), 6))
             for part, (rows, count) in parts.items()])
        db.commit()


def load_kept(case_dir, mode, term, scope):
    """{part: {"rows", "count", "run_at"}} as keep_search left them; {} for
    a search kept before parts were (Recent then searches again). Qt-free."""
    import json
    import zlib
    from contextlib import closing
    from db_utils import _open_results_db
    with closing(_open_results_db(case_dir)) as db:
        found = db.execute(
            "SELECT part, run_at, count, rows FROM kept_search_parts "
            "WHERE mode = ? AND term = ? AND scope = ?", (mode, term, scope or "")).fetchall()
    return {part: {"rows": json.loads(zlib.decompress(blob)), "count": count, "run_at": run_at}
            for part, run_at, count, blob in found}


def _kept_note(run_at):
    from datetime import datetime, timezone
    when = datetime.fromtimestamp(run_at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"Kept search from {when} · "


def list_recent(case_dir, mode, limit=RECENT_LIMIT):
    """The kept searches of *mode*, newest first: dicts with term, scope,
    detail (parsed). Qt-free."""
    import json
    from contextlib import closing
    from db_utils import _open_results_db
    with closing(_open_results_db(case_dir)) as db:
        rows = db.execute(
            "SELECT term, scope, detail FROM recent_mode_searches WHERE mode = ? "
            "ORDER BY used_at DESC, id DESC LIMIT ?", (mode, limit)).fetchall()
    out = []
    for term, scope, detail in rows:
        try:
            detail = json.loads(detail)
        except ValueError:
            detail = {}
        out.append({"term": term, "scope": scope, "detail": detail})
    return out


def parse_name_hit(context):
    """'[file name] a[b]c' -> ('File', 'abc'): kind and matched text."""
    kind = "Folder" if context.startswith("[folder name] ") else "File"
    text = context.split("] ", 1)[1] if context.startswith("[") and "] " in context else context
    return kind, text.replace("[", "").replace("]", "")


def _tab_text(text):
    """A tab shows '&' as a shortcut marker; '&&' is a plain '&'."""
    return text.replace("&", "&&")


class SearchAllMixin:

    # ── widgets ──────────────────────────────────────────────────────────────

    def _sa_build_widgets(self, results_layout):
        """The parts' tabs over the results and the names table."""
        tabs = QTabBar()
        tabs.setExpanding(False)
        tabs.setDrawBase(True)
        for part in PARTS:
            tabs.setTabData(tabs.addTab(_tab_text(PART_LABELS[part])), part)
        tabs.currentChanged.connect(lambda index: self._sa_show(PARTS[index]))
        tabs.tabBarClicked.connect(self._sa_tab_chosen)
        tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tabs.customContextMenuRequested.connect(self._sa_tab_menu)
        tabs.setVisible(False)
        results_layout.insertWidget(0, tabs)
        self._sa_tabs = tabs
        self._sa_user_chose = False

        self._sa_names_model = QStandardItemModel(0, len(NAMES_COLUMNS))
        self._sa_names_model.setHorizontalHeaderLabels(NAMES_COLUMNS)
        view = QTableView()
        view.setModel(self._sa_names_model)
        view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        view.setAlternatingRowColors(True)
        view.setWordWrap(False)
        view.verticalHeader().setVisible(False)
        view.verticalHeader().setDefaultSectionSize(view.fontMetrics().height() + 6)
        view.horizontalHeader().resizeSection(0, 260)
        view.horizontalHeader().resizeSection(1, 70)
        view.horizontalHeader().setStretchLastSection(True)
        view.doubleClicked.connect(self._sa_open_name)
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(self._sa_names_menu)
        view.setVisible(False)
        results_layout.insertWidget(1, view, 1)
        self._sa_names_view = view

        self._sa_tree_on = {part: False for part in TREE_PARTS}
        self._sa_trees, self._sa_tree_rows = {}, {}
        for part in TREE_PARTS:
            tree = QTreeView()
            tree.setModel(QStandardItemModel())
            tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            tree.setAlternatingRowColors(True)
            tree.setUniformRowHeights(True)
            tree.header().setStretchLastSection(True)
            tree.doubleClicked.connect(lambda index, p=part: self._sa_tree_open(p, index))
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tree.customContextMenuRequested.connect(lambda pos, p=part: self._sa_tree_menu(p, pos))
            tree.setVisible(False)
            results_layout.insertWidget(results_layout.indexOf(self._sa_table(part)) + 1, tree, 1)
            self._sa_trees[part] = tree
            self._sa_tree_rows[part] = -1
        self._sa_tree_timer = QTimer(self)
        self._sa_tree_timer.setSingleShot(True)
        self._sa_tree_timer.setInterval(1000)
        self._sa_tree_timer.timeout.connect(lambda: self._sa_sync_trees(force=True))

        self._sa_names_worker = None
        self._sa_names_buffer = []
        self._sa_names_kept = []          # (zip name, match) as found, kept for Recent
        self._sa_names_found = 0
        self._sa_term = ""
        self._sa_state = {}
        self._sa_flush_timer = QTimer(self)
        self._sa_flush_timer.setInterval(150)
        self._sa_flush_timer.timeout.connect(self._sa_flush_names)

    def _sa_table(self, part):
        return {"names": self._sa_names_view, "content": self.search_results_view,
                "unified_log": self._ul_view, "reports": self._rs_view}[part]

    def _sa_view(self, part):
        """The widget that shows *part* now: its tree when Tree is chosen."""
        if part in TREE_PARTS and self._sa_tree_on[part]:
            return self._sa_trees[part]
        return self._sa_table(part)

    def _sa_active(self):
        return self.search_mode_combo.currentData() == "all"

    def _sa_mode_changed(self, active):
        self._sa_tabs.setVisible(active)
        if active:
            self.search_field.setPlaceholderText(
                "Search file and folder names, file content, the Unified Log and reports…")
            self._sa_show(self._sa_shown_part())
        else:
            self._sa_names_view.setVisible(False)
            for tree in self._sa_trees.values():
                tree.setVisible(False)
            self._sa_sync_layout_combo(None)

    def _sa_shown_part(self):
        return PARTS[max(0, self._sa_tabs.currentIndex())]

    def _sa_show(self, part):
        """Only *part*'s table, its tab selected."""
        if self._sa_tabs.currentIndex() != PARTS.index(part):
            self._sa_tabs.setCurrentIndex(PARTS.index(part))     # calls this again
            return
        if not self._sa_active():
            return
        for p in PARTS:
            shown = self._sa_view(p)
            for widget in {self._sa_table(p), self._sa_trees.get(p, shown)}:
                widget.setVisible(p == part and widget is shown)
        self._sa_sync_layout_combo(part)
        self._sa_sync_trees()

    # ── Tree / Table ─────────────────────────────────────────────────────────

    def _sa_sync_layout_combo(self, part):
        """The Tree / Table dropdown shows the tab's own choice; the Unified
        Log has no tree. *part* None: back to Keyword mode's own state."""
        combo = self.search_layout_combo
        combo.blockSignals(True)
        if part in TREE_PARTS:
            combo.setCurrentIndex(0 if self._sa_tree_on[part] else 1)
        else:
            combo.setCurrentIndex(int(self._search_flat_results))
        combo.blockSignals(False)
        if part == "unified_log":
            combo.setEnabled(False)
            self._sa_combo_off = True
        elif getattr(self, "_sa_combo_off", False):
            combo.setEnabled(True)
            self._sa_combo_off = False

    def _sa_layout_changed(self):
        """Tree / Table chosen on a names or reports tab."""
        part = self._sa_shown_part()
        if part not in TREE_PARTS:
            return
        self._sa_tree_on[part] = not bool(self.search_layout_combo.currentData())
        self._sa_show(part)

    def _sa_sync_trees(self, force=False):
        """Build the shown tree again when its table has new rows; while
        the part is still running, at most once a second."""
        if not self._sa_active():
            return
        part = self._sa_shown_part()
        if part not in TREE_PARTS or not self._sa_tree_on[part]:
            return
        rows = self._sa_table(part).model().rowCount() if part == "reports" else self._sa_names_model.rowCount()
        if rows == self._sa_tree_rows[part]:
            return
        if not force and self._sa_state.get(part) == "running" and self._sa_tree_rows[part] >= 0:
            if not self._sa_tree_timer.isActive():
                self._sa_tree_timer.start()
            return
        self._sa_tree_rows[part] = rows
        (self._sa_fill_names_tree if part == "names" else self._sa_fill_reports_tree)()

    def _sa_fill_names_tree(self):
        """Every name under the folder it is in, folders in path order."""
        groups = {}
        model = self._sa_names_model
        for r in range(model.rowCount()):
            name_item = model.item(r, 0)
            path = name_item.data(PATH_ROLE) or ""
            shown = model.item(r, 2).text()
            folder = shown.rsplit("/", 1)[0] if "/" in shown else "/"
            groups.setdefault(folder, []).append((name_item.text(), model.item(r, 1).text(), shown, path))
        tree_model = QStandardItemModel()
        tree_model.setHorizontalHeaderLabels(["Name", "Kind", "Path"])
        for folder in sorted(groups, key=str.casefold):
            entries = groups[folder]
            top = QStandardItem(f"{folder}  ({len(entries):,})")
            top.setToolTip(folder)
            for name, kind, shown, path in sorted(entries, key=lambda e: e[0].casefold()):
                item = QStandardItem(name)
                item.setData(path, PATH_ROLE)
                top.appendRow([item, QStandardItem(kind), QStandardItem(shown)])
            tree_model.appendRow([top, QStandardItem(), QStandardItem()])
        self._sa_set_tree_model("names", tree_model, len(groups), (320, 70))

    def _sa_fill_reports_tree(self):
        """Every matching row under its report, reports by name."""
        from report_search import HIT_ROLE
        groups = {}
        model = self._rs_model
        for r in range(model.rowCount()):
            hit = model.item(r, 0).data(HIT_ROLE)
            groups.setdefault(model.item(r, 0).text(), []).append(
                (hit, [model.item(r, c).text() for c in range(1, model.columnCount())]))
        tree_model = QStandardItemModel()
        tree_model.setHorizontalHeaderLabels(["Report", "Time (UTC)", "Matched Column", "Match", "Row"])
        for report in sorted(groups, key=str.casefold):
            rows = groups[report]
            top = QStandardItem(f"{report}  ({len(rows):,})")
            for hit, cells in rows:
                first = QStandardItem("")
                first.setData(hit, HIT_ROLE)
                top.appendRow([first] + [QStandardItem(text) for text in cells])
            tree_model.appendRow([top] + [QStandardItem() for _ in range(model.columnCount() - 1)])
        self._sa_set_tree_model("reports", tree_model, len(groups), (220, 150, 150, 260))

    def _sa_set_tree_model(self, part, model, groups, widths):
        tree = self._sa_trees[part]
        old = tree.model()
        tree.setModel(model)
        if old is not None:
            old.deleteLater()
        for column, width in enumerate(widths):
            tree.header().resizeSection(column, width)
        for r in range(model.rowCount()):
            tree.setFirstColumnSpanned(r, tree.rootIndex(), True)
        if groups <= TREE_EXPAND_GROUPS:
            tree.expandAll()

    def _sa_tree_open(self, part, index):
        if part == "names":
            path = index.siblingAtColumn(0).data(PATH_ROLE)
            if path:
                self._sa_open_path(path)
            return
        from report_search import HIT_ROLE
        hit = index.siblingAtColumn(0).data(HIT_ROLE)
        if hit and hasattr(self, "_art_jump_to_report_row"):
            self._art_jump_to_report_row(hit["script"], hit["rowid"])

    def _sa_tree_menu(self, part, pos):
        tree = self._sa_trees[part]
        index = tree.indexAt(pos)
        if not index.isValid():
            return
        menu = QMenu(self)
        if part == "names":
            path = index.siblingAtColumn(0).data(PATH_ROLE)
            if not path:
                return
            menu.addAction("Show in File Browser").triggered.connect(lambda: self._sa_open_path(path))
            menu.addAction("Copy Path").triggered.connect(lambda: QApplication.clipboard().setText(path))
        else:
            from report_search import HIT_ROLE
            if not index.siblingAtColumn(0).data(HIT_ROLE):
                return
            menu.addAction("Open row in report").triggered.connect(lambda: self._sa_tree_open(part, index))
            hit = index.siblingAtColumn(0).data(HIT_ROLE)
            if hasattr(self, "_art_chat_key_column") and self._art_chat_key_column(hit["script"]):
                menu.addAction("Open row in its chat").triggered.connect(
                    lambda: self._art_jump_to_chat_row(hit["script"], hit["rowid"]))
        menu.exec(tree.viewport().mapToGlobal(pos))

    def _sa_tab_chosen(self, index):
        """A tab clicked: the search stays there, not on the first part
        with results."""
        if index >= 0:
            self._sa_user_chose = True

    # ── running ──────────────────────────────────────────────────────────────

    def _sa_begin(self, term):
        """Search pressed in Search All: a fresh tree; the content search then
        starts the usual way and calls _sa_content_started."""
        self._sa_stop()
        self._sa_run_id = getattr(self, "_sa_run_id", 0) + 1
        self._sa_saved = False
        self._sa_kept_note = ""
        self._sa_term = term
        self._sa_state = {p: "waiting" for p in PARTS}
        self._sa_state["content"] = "running"
        self._sa_names_model.removeRows(0, self._sa_names_model.rowCount())
        self._sa_names_buffer = []
        self._sa_names_kept = []
        self._sa_names_found = 0
        self._ul_clear()
        self._rs_clear()
        self._sa_user_chose = False
        for part in TREE_PARTS:
            self._sa_tree_rows[part] = -1
        self._sa_show(self._sa_shown_part())
        self._sa_refresh()

    def _sa_content_started(self, term):
        """Called by the content run right after it stopped the other
        searches: start names, Unified Log and Reports now."""
        if not self._sa_active() or self._sa_state.get("content") != "running":
            return
        self._sa_start_names(term)
        for part, start, worker_attr in (("unified_log", self._ul_start, "_ul_worker"),
                                         ("reports", self._rs_start, "_rs_worker")):
            self._sa_state[part] = "running"
            start(term)
            worker = getattr(self, worker_attr, None)
            if worker is None or not worker.isRunning():
                self._sa_state[part] = "not run"      # no case, nothing to search
        self._sa_refresh()

    def _sa_content_skipped(self, why):
        """The content part did not run (nothing in scope); the others did."""
        if self._sa_active() and self._sa_state.get("content") == "running":
            self._sa_state["content"] = f"not run: {why}"
            self._sa_refresh()

    def _sa_content_cancelled(self):
        """The search never got going (the Process Case reminder was taken
        up, or another case opened): nothing ran."""
        if self._sa_active() and self._sa_state.get("content") == "running":
            self._sa_state = {p: "not run" for p in PARTS}
            self._sa_refresh()

    def _sa_content_done(self, stopped):
        if self._sa_active() and self._sa_state.get("content") == "running":
            self._sa_state["content"] = "stopped" if stopped else "done"
            self._sa_refresh()

    def _sa_start_names(self, term):
        scope = self.search_scope_combo.currentData()
        try:
            worker = self._make_name_search_worker(term, scope)
        except Exception as exc:
            self._sa_state["names"] = f"failed: {exc}"
            return
        if worker is None:
            self._sa_state["names"] = "not run: nothing in scope"
            return
        self._sa_names_worker = worker
        self._sa_state["names"] = "running"
        worker.results_found.connect(
            lambda name, hits, w=worker: self._sa_names_found_hits(name, hits) if w is self._sa_names_worker else None)
        worker.finished.connect(
            lambda _n, w=worker: self._sa_names_finished(w) if w is self._sa_names_worker else None)
        self._sa_flush_timer.start()
        worker.start()

    def _sa_names_found_hits(self, zip_name, hits):
        self._sa_names_found += len(hits)
        room = NAMES_LIMIT - self._sa_names_model.rowCount() - len(self._sa_names_buffer)
        if room > 0:
            pairs = [(zip_name, context) for _offset, context in hits[:room]]
            self._sa_names_buffer.extend(pairs)
            self._sa_names_kept.extend(pairs)

    def _sa_flush_names(self):
        """A slice of the found names into the table per tick (never one
        row per signal: a common word matches hundreds of thousands)."""
        take, self._sa_names_buffer = self._sa_names_buffer[:2000], self._sa_names_buffer[2000:]
        for zip_name, context in take:
            ui_path = (self._adapter.ui_path_from_physical(zip_name)
                       or self._strip_archive_prefix(zip_name))
            kind, _matched = parse_name_hit(context)
            name = ui_path.rstrip("/").rsplit("/", 1)[-1]
            row = [QStandardItem(self._display_name(name)), QStandardItem(kind),
                   QStandardItem(self._display_path(ui_path))]
            row[0].setData(ui_path, PATH_ROLE)
            row[2].setToolTip(ui_path)
            self._sa_names_model.appendRow(row)
        if take:
            self._sa_refresh()
        worker = self._sa_names_worker
        if not self._sa_names_buffer and (worker is None or not worker.isRunning()):
            self._sa_flush_timer.stop()

    def _sa_names_finished(self, worker):
        self._sa_state["names"] = "stopped" if worker.was_stopped else "done"
        self._sa_flush_timer.start()          # the rest of the buffer
        self._sa_refresh()

    def _sa_clear(self):
        """A new case: nothing of the previous one's Search All stays."""
        if not hasattr(self, "_sa_tabs"):
            return
        self._sa_stop()
        for i, part in enumerate(PARTS):
            self._sa_tabs.setTabText(i, _tab_text(PART_LABELS[part]))
            self._sa_tabs.setTabToolTip(i, "")
        self._sa_user_chose = False
        for part in TREE_PARTS:
            self._sa_tree_rows[part] = -1
            self._sa_trees[part].model().removeRows(0, self._sa_trees[part].model().rowCount())
        self._sa_names_model.removeRows(0, self._sa_names_model.rowCount())
        self._sa_names_buffer = []
        self._sa_names_kept = []
        self._sa_names_found = 0
        self._sa_state = {}
        self._sa_term = ""

    def _sa_stop(self):
        worker = getattr(self, "_sa_names_worker", None)
        if worker is not None and worker.isRunning():
            worker.stop()

    # Unified Log and Reports keep their own handlers; the tree follows them.

    def _ul_add_rows(self, records):
        super()._ul_add_rows(records)
        if self._sa_active():
            self._sa_refresh()

    def _ul_done(self, count, error, summaries, stopped, seconds, save_note=""):
        super()._ul_done(count, error, summaries, stopped, seconds, save_note)
        if self._sa_active() and self._sa_state.get("unified_log") == "running":
            no_capture = error and "no unified log capture" in error.lower()
            self._sa_state["unified_log"] = ("not present: no Unified Log in this extraction" if no_capture
                                             else f"failed: {error}" if error
                                             else "stopped" if stopped else "done")
            self._sa_ul_note = "" if error else self.search_status.text()
            self._sa_refresh()

    def _rs_add_rows(self, hits):
        super()._rs_add_rows(hits)
        if self._sa_active():
            self._sa_refresh()

    def _rs_done(self, rows, reports, error, stopped, seconds):
        super()._rs_done(rows, reports, error, stopped, seconds)
        if (self.search_mode_combo.currentData() == "reports" and not error and reports
                and getattr(self, "_case_dir", None) and self._rs_term
                and not getattr(self, "_rs_showing_kept", False)):
            detail = {"rows": rows, "reports": reports, "stopped": stopped, "seconds": seconds}
            self._sa_keep_off_window("reports", self._rs_term, "", detail,
                                     {"reports": (list(self._rs_hits), rows)})
        if self._sa_active() and self._sa_state.get("reports") == "running":
            self._sa_state["reports"] = (f"failed: {error}" if error
                                         else "not run: no reports in this case" if not reports
                                         else "stopped" if stopped else "done")
            self._sa_refresh()

    # ── counts ───────────────────────────────────────────────────────────────

    def _sa_count(self, part):
        """(number for the total, text for the tree)."""
        if part == "names":
            shown = self._sa_names_model.rowCount() + len(self._sa_names_buffer)
            more = (f", first {NAMES_LIMIT:,} shown" if self._sa_names_found > NAMES_LIMIT else "")
            return self._sa_names_found, f"{self._sa_names_found:,}{more}" if shown or self._sa_names_found else "0"
        if part == "content":
            # the hits in the tree, live or loaded from a kept search
            hits, files = self._search_total_hits(), len(self._search_file_items)
            return hits, f"{hits:,} hit{'' if hits == 1 else 's'} in {files:,} file{'' if files == 1 else 's'}"
        if part == "unified_log":
            # the table holds the first SHOW_LIMIT records; say so, with how
            # many were found (the total counts them all)
            n, found = self._ul_model.rowCount(), getattr(self, "_ul_found", 0)
            if found > n:
                return found, f"{n:,} of {found:,} shown"
            return n, f"{n:,}"
        from report_search import SHOW_LIMIT as REPORT_LIMIT
        n = self._rs_model.rowCount()
        if n >= REPORT_LIMIT:            # the report search stops there: no total
            return n, f"first {n:,}, search stopped at the limit"
        return n, f"{n:,}"

    def _sa_refresh(self):
        """The tabs' counts, the status line, and the Search button once
        every part has ended. Until a tab is clicked, the first part with
        results is the one shown."""
        if not self._sa_state:
            return
        total, bits, first = 0, [], None
        for i, part in enumerate(PARTS):
            state = self._sa_state.get(part, "")
            n, text = self._sa_count(part)
            if state.startswith(("not run", "not present", "failed")):
                text = state
            elif state == "waiting":
                text = "waiting…"
            else:
                total += n
                if n and first is None:
                    first = part
                if state == "running":
                    text = f"{text}…"
                elif state == "stopped":
                    text = f"{text}, stopped"
            # a part that did not run, is not in the extraction or failed says
            # why in its tooltip and the status line; the tab only which of
            # the three (the reasons made it wide)
            short = text.split(":")[0] if text.startswith(("not run", "not present", "failed")) else text
            self._sa_tabs.setTabText(i, _tab_text(f"{PART_LABELS[part]} ({short})"))
            self._sa_tabs.setTabToolTip(i, f"{PART_LABELS[part]} ({text})")
            bits.append(f"{PART_LABELS[part].lower()} {text}")
        if self._sa_active():
            self._sa_show(first if first and not self._sa_user_chose else self._sa_shown_part())
        running = [p for p in PARTS if self._sa_state.get(p) in ("waiting", "running")]
        self._sa_total_text = f"“{self._sa_term}” ({total:,}{'…' if running else ''})"
        if running:
            self.search_btn.setEnabled(False)
            self.search_stop_btn.setEnabled(True)
            self.search_status.setText(f"Searching “{self._sa_term}”: " + " · ".join(bits))
        else:
            self.search_btn.setEnabled(True)
            self.search_stop_btn.setEnabled(False)
            self.search_status.setText(self._sa_kept_note + f"“{self._sa_term}”: " + " · ".join(bits))
            if not self._sa_saved:
                self._sa_saved = True
                self._sa_keep(total)

    # ── Recent ───────────────────────────────────────────────────────────────

    def _sa_keep(self, total):
        """Keep the finished search for Recent: what each part ended as,
        the content search's key (its hits are kept by Keyword Search) and
        the Unified Log search's term and whether it was Quick (kept by that mode)."""
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir or not any(self._sa_state.get(p) in ("done", "stopped") for p in PARTS):
            return
        from keyword_search import _decode_search_key
        content_key = self._current_search_db_key if self._sa_state.get("content") in ("done", "stopped") else None
        scope = _decode_search_key(content_key)[1] if content_key else ""
        detail = {"content_key": content_key, "states": dict(self._sa_state), "total": total,
                  "ul_exact": not self.search_ul_quick.isChecked(),
                  "names_found": self._sa_names_found, "reports_rows": len(self._rs_hits)}
        parts = {}
        if self._sa_state.get("names") in ("done", "stopped"):
            parts["names"] = (list(self._sa_names_kept), self._sa_names_found)
        if self._sa_state.get("reports") in ("done", "stopped"):
            parts["reports"] = (list(self._rs_hits), len(self._rs_hits))
        self._sa_keep_off_window("all", self._sa_term, scope, detail, parts)

    def _sa_keep_off_window(self, mode, term, scope, detail, parts):
        """keep_search on a worker thread (a long list takes a moment to
        write); Recent shows it when written. Each save has its own key, so
        a later save never drops it (off_window skips older runs of a key)."""
        import off_window
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            return
        key = f"keep search {next(_KEEP_SEQ)}"
        off_window.run(key, keep_search, case_dir, mode, term, scope, detail, parts,
                       done=lambda _result: self._refresh_search_recent_combo(),
                       failed=lambda message: self.status_bar.showMessage(
                           f"The search was not kept for Recent: {message}", 8000)
                       if hasattr(self, "status_bar") else None)

    def _sa_fill_recent(self, mode):
        """The Recent list in Reports or Search All mode."""
        import off_window
        combo = self.search_recent_combo
        case_dir = getattr(self, "_case_dir", None)

        def fill(entries):
            if getattr(self, "_case_dir", None) != case_dir or self.search_mode_combo.currentData() != mode:
                return
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Recent searches…")
            first = combo.model().item(0)
            first.setFlags(first.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
            for entry in entries:
                if mode == "all":
                    label = f"{entry['term']} · {entry['detail'].get('total', 0):,}"
                    if entry["scope"]:
                        label += f"  [{entry['scope']}]"
                else:
                    label = f"{entry['term']} · {entry['detail'].get('rows', 0):,} rows"
                combo.addItem(label, userData=(mode, entry))
            combo.blockSignals(False)

        fill([])
        if case_dir:
            off_window.run(f"recent {mode}", list_recent, case_dir, mode, done=fill,
                           failed=lambda _message: None)

    def _sa_open_recent(self, mode, entry):
        """A Reports or Search All search from Recent: its kept rows read off
        the window, then shown as the search showed them."""
        import off_window
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            return
        self.search_status.setText(f"Opening the kept search “{entry['term']}”…")
        off_window.run("open kept search", load_kept, case_dir, mode, entry["term"], entry["scope"],
                       done=lambda parts: self._sa_open_kept(mode, entry, parts),
                       failed=lambda _message: self._sa_open_kept(mode, entry, {}),
                       still_valid=lambda: getattr(self, "_case_dir", None) == case_dir)

    def _sa_open_kept(self, mode, entry, parts):
        if mode != "reports":
            self._sa_restore(entry, parts)
            return
        term, kept = entry["term"], parts.get("reports")
        self.search_field.setText(term)
        if kept is None:                              # kept before its rows were
            self._rs_start(term)
            return
        self._rs_stop(wait=True)
        self._rs_model.removeRows(0, self._rs_model.rowCount())
        self._rs_term, self._rs_hits = term, []
        detail = entry["detail"]

        def finished():
            self._rs_showing_kept = True
            try:
                super(SearchAllMixin, self)._rs_done(
                    detail.get("rows", len(kept["rows"])), detail.get("reports", 1), "",
                    bool(detail.get("stopped")), float(detail.get("seconds") or 0))
            finally:
                self._rs_showing_kept = False
            self.search_status.setText(f"{_kept_note(kept['run_at'])}{self.search_status.text()}")
        self._sa_feed(kept["rows"], self._rs_add_rows, finished, lambda: self._rs_term == term)

    def _sa_feed(self, rows, add, finished, still_valid):
        """*rows* into a table a batch per tick, so a long list does not hold
        the window; *finished* after the last."""
        rows = list(rows)

        def step():
            if not still_valid():
                return
            batch, rows[:] = rows[:500], rows[500:]
            if batch:
                add(batch)
            if rows:
                QTimer.singleShot(0, step)
            else:
                finished()
        step()

    def _sa_restore(self, entry, parts=None):
        """A kept Search All, every tab as the search left it: names and
        report rows from what it kept (keep_search), content and the Unified
        Log from what their modes kept. Nothing is searched again, except a
        part a search kept before 2026-12-16 did not keep the rows of."""
        parts = parts or {}
        term, detail = entry["term"], entry["detail"]
        states = detail.get("states", {})
        self.search_field.setText(term)
        if entry["scope"]:
            self._set_search_scope_by_label(entry["scope"], set_mode=False)
        self._sa_begin(term)
        self._sa_saved = True                       # already kept
        when = max((p["run_at"] for p in parts.values()), default=None)
        self._sa_kept_note = (_kept_note(when) if when is not None
                              else "Kept search (names and reports searched again) · ")
        run_id = self._sa_run_id
        # file and folder names as found
        if "names" in parts:
            self._sa_names_found = parts["names"]["count"]
            pairs = [tuple(pair) for pair in parts["names"]["rows"]]
            self._sa_names_kept = list(pairs)
            self._sa_names_buffer = pairs
            self._sa_state["names"] = states.get("names", "done")
            self._sa_flush_timer.start()
        elif states.get("names") in ("done", "stopped") or not states:
            self._sa_start_names(term)
        else:
            self._sa_state["names"] = states["names"]
        # report rows as found
        if "reports" in parts:
            self._rs_term = term
            self._sa_state["reports"] = "running"

            def reports_shown():
                self._sa_state["reports"] = states.get("reports", "done")
                self._sa_refresh()
            self._sa_feed(parts["reports"]["rows"], self._rs_add_rows, reports_shown,
                          lambda: run_id == self._sa_run_id)
        elif states.get("reports") in ("done", "stopped") or not states:
            self._sa_state["reports"] = "running"
            self._rs_start(term)
            if self._rs_worker is None or not self._rs_worker.isRunning():
                self._sa_state["reports"] = "not run"
        else:
            self._sa_state["reports"] = states["reports"]
        # the Unified Log as its mode kept it
        if states.get("unified_log") in ("done", "stopped"):
            self._sa_state["unified_log"] = "running"
            self._sa_open_kept_log(term, bool(detail.get("ul_exact")), run_id)
        else:
            kept = states.get("unified_log") or "not run"
            if kept == "not run: none in this extraction":       # kept before 2026-12-16
                kept = "not present: no Unified Log in this extraction"
            self._sa_state["unified_log"] = kept
        # file content as Keyword Search kept it
        content_key = detail.get("content_key")
        self._sa_state["content"] = "running"
        if not content_key or not self._load_search_from_db(content_key):
            if run_id == self._sa_run_id:
                self._sa_state["content"] = "not run: not kept, press Search"
        elif run_id == self._sa_run_id:
            self._current_search_db_key = content_key
            loader = getattr(self, "_db_loader", None)
            if loader is None or not loader.isRunning():
                self._sa_state["content"] = "done"  # nothing to load (no hits)
        self._sa_refresh()

    def _sa_open_kept_log(self, term, exact, run_id):
        import off_window
        from unified_log_search import list_searches
        case_dir = self._case_dir

        def found(searches):
            if run_id != getattr(self, "_sa_run_id", 0):
                return
            match = next((s for s in searches if s["term"] == term and bool(s["exact"]) == exact), None)
            if match is None:
                self._sa_state["unified_log"] = "not run: not kept, press Search"
                self._sa_refresh()
                return
            self._ul_open_saved(match["id"])
        off_window.run("search all kept log", list_searches, case_dir, 200, done=found,
                       failed=lambda _message: None)

    def _ul_saved_shown(self, ok):
        """The Unified Log mode has finished showing a kept search."""
        super()._ul_saved_shown(ok)
        if self._sa_active() and self._sa_state.get("unified_log") == "running":
            self._sa_state["unified_log"] = "done" if ok else "not run: not kept, press Search"
            self._sa_refresh()

    # ── tabs and menus ───────────────────────────────────────────────────────

    def _sa_tab_menu(self, pos):
        index = self._sa_tabs.tabAt(pos)
        if index < 0:
            return
        part = PARTS[index]
        mode = {"names": "Names & Paths", "content": "Keyword", "unified_log": "Unified Log",
                "reports": "Reports"}[part]
        menu = QMenu(self)
        menu.addAction(f"Open in {mode} mode").triggered.connect(lambda: self._sa_open_in_mode(part))
        menu.exec(self._sa_tabs.mapToGlobal(pos))

    def _sa_open_in_mode(self, part):
        """The part in its own mode. Content, Unified Log and Reports keep
        their results in their tables; names are looked up again in Names &
        Paths (a second or two), which also searches partial paths."""
        combo = self.search_mode_combo
        combo.setCurrentIndex(combo.findData(PART_MODES[part]))
        if part == "names":
            self.search_field.setText(self._sa_term)
            self._start_keyword_search()

    def _sa_name_path(self, index):
        return self._sa_names_model.item(index.row(), 0).data(PATH_ROLE) if index.isValid() else None

    def _sa_open_name(self, index):
        path = self._sa_name_path(index)
        if path:
            self._sa_open_path(path)

    def _sa_open_path(self, path):
        if path in self.folder_map:
            self.center_tabs.setCurrentIndex(0)
            self.navigate_tree_to_path(path)
        else:
            self._open_parent_folder_from_search(path, path)

    def _sa_names_menu(self, pos):
        index = self._sa_names_view.indexAt(pos)
        path = self._sa_name_path(index)
        if not path:
            return
        menu = QMenu(self)
        menu.addAction("Show in File Browser").triggered.connect(lambda: self._sa_open_name(index))
        menu.addAction("Copy Path").triggered.connect(lambda: QApplication.clipboard().setText(path))
        menu.exec(self._sa_names_view.viewport().mapToGlobal(pos))
