"""Keyword Search ▸ "Search All": one term searched four ways at once, file
and folder names, file content, the Unified Log and the reports, each into
the table its own mode uses. A small tree on the left holds the search with
a count per part:

    ▼ “bob”  (1,240)                  click: every part's table, one under another
        File & folder names  (12)     click: only that table
        File content  (1,100 hits in 40 files)
        Unified Log  (85)
        Reports  (43)

Right-click a part to open it in its own mode (the same results stay in its
table). The content search runs as Keyword mode runs it (Process Case
reminder, progress window); it stops every other search when it starts, so
the other three are started just after that (_sa_content_started).
A mixin KeywordSearchMixin inherits: it overrides the Unified Log and Reports
row and done handlers to keep the tree's counts, then calls theirs."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QLabel, QMenu, QTableView, QTreeWidget, QTreeWidgetItem,
)

PARTS = ("names", "content", "unified_log", "reports")
PART_LABELS = {"names": "File & folder names", "content": "File content",
               "unified_log": "Unified Log", "reports": "Reports"}
PART_MODES = {"names": "names", "content": "keyword", "unified_log": "unified_log", "reports": "reports"}
NAMES_COLUMNS = ("Name", "Kind", "Path")
NAMES_LIMIT = 50_000           # rows put in the names table; the tree says when more were found
PATH_ROLE = Qt.ItemDataRole.UserRole + 1
PART_ROLE = Qt.ItemDataRole.UserRole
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


class SearchAllMixin:

    # ── widgets ──────────────────────────────────────────────────────────────

    def _sa_build_widgets(self, results_layout):
        """The parts tree (placed by the caller) and the names table, plus a
        title over each part's table for when they are shown together."""
        self._sa_tree = QTreeWidget()
        self._sa_tree.setHeaderHidden(True)
        self._sa_tree.setMinimumWidth(200)
        self._sa_tree.itemClicked.connect(self._sa_item_clicked)
        self._sa_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._sa_tree.customContextMenuRequested.connect(self._sa_tree_menu)
        self._sa_tree.setVisible(False)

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
        results_layout.insertWidget(0, view, 1)
        self._sa_names_view = view

        self._sa_titles = {}
        for part in PARTS:
            title = QLabel()
            title.setStyleSheet("font-weight: bold; padding: 4px 0 2px 0;")
            title.setVisible(False)
            results_layout.insertWidget(results_layout.indexOf(self._sa_view(part)), title)
            self._sa_titles[part] = title

        self._sa_names_worker = None
        self._sa_names_buffer = []
        self._sa_names_found = 0
        self._sa_term = ""
        self._sa_state = {}
        self._sa_flush_timer = QTimer(self)
        self._sa_flush_timer.setInterval(150)
        self._sa_flush_timer.timeout.connect(self._sa_flush_names)

    def _sa_view(self, part):
        return {"names": self._sa_names_view, "content": self.search_results_view,
                "unified_log": self._ul_view, "reports": self._rs_view}[part]

    def _sa_active(self):
        return self.search_mode_combo.currentData() == "all"

    def _sa_mode_changed(self, active):
        self._sa_tree.setVisible(active)
        if active:
            self.search_field.setPlaceholderText(
                "Search file and folder names, file content, the Unified Log and reports…")
            self._sa_show(self._sa_shown_part())
        else:
            self._sa_names_view.setVisible(False)
            for title in self._sa_titles.values():
                title.setVisible(False)

    def _sa_shown_part(self):
        item = self._sa_tree.currentItem()
        return item.data(0, PART_ROLE) if item is not None else None

    def _sa_show(self, part=None):
        """*part* None: every part's table, each under its title."""
        for p in PARTS:
            ran = not self._sa_state.get(p, "").startswith(("not run", "failed"))
            # shown together, a part that did not run is its title alone
            self._sa_view(p).setVisible(part == p or (part is None and ran))
            self._sa_titles[p].setVisible(part is None)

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
        self._sa_names_found = 0
        self._ul_clear()
        self._rs_clear()
        self._sa_tree.clear()
        top = QTreeWidgetItem([f"“{term}”"])
        top.setData(0, PART_ROLE, None)
        for part in PARTS:
            child = QTreeWidgetItem([PART_LABELS[part]])
            child.setData(0, PART_ROLE, part)
            top.addChild(child)
        self._sa_tree.addTopLevelItem(top)
        top.setExpanded(True)
        self._sa_tree.setCurrentItem(top)
        self._sa_show(None)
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
            self._sa_names_buffer.extend((zip_name, context) for _offset, context in hits[:room])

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
        if not hasattr(self, "_sa_tree"):
            return
        self._sa_stop()
        self._sa_tree.clear()
        self._sa_names_model.removeRows(0, self._sa_names_model.rowCount())
        self._sa_names_buffer = []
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
            self._sa_state["unified_log"] = ("not run: none in this extraction" if no_capture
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
                and getattr(self, "_case_dir", None) and self._rs_term):
            try:
                save_recent(self._case_dir, "reports", self._rs_term, detail={"rows": rows})
            except Exception:
                pass
            self._refresh_search_recent_combo()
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
        model = self._ul_model if part == "unified_log" else self._rs_model
        n = model.rowCount()
        return n, f"{n:,}"

    def _sa_refresh(self):
        """The tree's counts, the status line, and the Search button once
        every part has ended."""
        top = self._sa_tree.topLevelItem(0)
        if top is None or not self._sa_state:
            return
        total, bits = 0, []
        for i, part in enumerate(PARTS):
            state = self._sa_state.get(part, "")
            n, text = self._sa_count(part)
            if state.startswith(("not run", "failed")):
                text = state
            elif state == "waiting":
                text = "waiting…"
            else:
                total += n
                if state == "running":
                    text = f"{text}…"
                elif state == "stopped":
                    text = f"{text}, stopped"
            child = top.child(i)
            child.setText(0, f"{PART_LABELS[part]}  ({text})")
            child.setToolTip(0, child.text(0))
            self._sa_titles[part].setText(f"{PART_LABELS[part]}  ({text})")
            bits.append(f"{PART_LABELS[part].lower()} {text}")
        if self._sa_active():
            self._sa_show(self._sa_shown_part())
        running = [p for p in PARTS if self._sa_state.get(p) in ("waiting", "running")]
        top.setText(0, f"“{self._sa_term}”  ({total:,}{'…' if running else ''})")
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
        the Unified Log search's term and Decode all (kept by that mode)."""
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir or not any(self._sa_state.get(p) in ("done", "stopped") for p in PARTS):
            return
        from keyword_search import _decode_search_key
        content_key = self._current_search_db_key if self._sa_state.get("content") in ("done", "stopped") else None
        scope = _decode_search_key(content_key)[1] if content_key else ""
        detail = {"content_key": content_key, "states": dict(self._sa_state), "total": total,
                  "ul_exact": bool(self.search_ul_exact.isChecked())}
        try:
            save_recent(case_dir, "all", self._sa_term, scope, detail)
        except Exception:
            return
        self._refresh_search_recent_combo()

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
        if mode == "reports":
            self.search_field.setText(entry["term"])
            self._rs_start(entry["term"])
            return
        self._sa_restore(entry)

    def _sa_restore(self, entry):
        """A kept Search All: content and Unified Log from what their modes
        kept (nothing decoded or searched again), names and reports searched
        again (seconds, and the reports as they are now)."""
        term, detail = entry["term"], entry["detail"]
        states = detail.get("states", {})
        self.search_field.setText(term)
        if entry["scope"]:
            self._set_search_scope_by_label(entry["scope"], set_mode=False)
        self._sa_begin(term)
        self._sa_saved = True                       # already kept
        self._sa_kept_note = "Kept search (names and reports searched again) · "
        run_id = self._sa_run_id
        self._sa_start_names(term)
        self._sa_state["reports"] = "running"
        self._rs_start(term)
        if self._rs_worker is None or not self._rs_worker.isRunning():
            self._sa_state["reports"] = "not run"
        # the Unified Log as its mode kept it
        if states.get("unified_log") in ("done", "stopped"):
            self._sa_state["unified_log"] = "running"
            self._sa_open_kept_log(term, bool(detail.get("ul_exact")), run_id)
        else:
            self._sa_state["unified_log"] = states.get("unified_log") or "not run"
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

    # ── tree and menus ───────────────────────────────────────────────────────

    def _sa_item_clicked(self, item, _column=0):
        self._sa_show(item.data(0, PART_ROLE))

    def _sa_tree_menu(self, pos):
        item = self._sa_tree.itemAt(pos)
        if item is None:
            return
        part = item.data(0, PART_ROLE)
        menu = QMenu(self)
        if part is None:
            menu.addAction("Show every part").triggered.connect(lambda: self._sa_show(None))
        else:
            menu.addAction(f"Show only {PART_LABELS[part]}").triggered.connect(lambda: self._sa_show(part))
            mode = {"names": "Names & Paths", "content": "Keyword", "unified_log": "Unified Log",
                    "reports": "Reports"}[part]
            menu.addAction(f"Open in {mode} mode").triggered.connect(lambda: self._sa_open_in_mode(part))
        menu.exec(self._sa_tree.viewport().mapToGlobal(pos))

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
        if not path:
            return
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
