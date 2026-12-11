"""The Bookmark menu for things that are not files: report rows and Unified
Log records (app/bookmark_records.py). Mirrors the file menu
(FastZipBrowser._bookmark_submenu): the case's groups, then "New Group…".
A mixin; KeywordSearchMixin inherits it, so the window, the Artifact Viewer
and the search tables share one implementation."""

from contextlib import closing

from PySide6.QtWidgets import QInputDialog


class RecordBookmarkMixin:

    def _record_bookmark_submenu(self, menu, records, as_submenu=True):
        """Append the groups and "New Group…" to *menu*. *records* is a list
        of bookmark_records dicts or a zero-argument callable returning one
        (read only when a group is chosen)."""
        from db_utils import _open_results_db, load_bookmark_groups
        case_dir = getattr(self, "_case_dir", None)
        if not case_dir:
            return
        try:
            with closing(_open_results_db(case_dir)) as db:
                groups = load_bookmark_groups(db)
        except Exception:
            groups = []
        target = menu.addMenu("Bookmark") if as_submenu else menu
        for group in groups:
            target.addAction(group["name"]).triggered.connect(
                lambda _=False, g=group: self._add_record_bookmarks(records, g["id"], g["name"]))
        if groups:
            target.addSeparator()
        target.addAction("New Group…").triggered.connect(
            lambda _=False: self._new_record_bookmark_group(records))

    def _add_record_bookmarks(self, records, group_id, group_name):
        import bookmark_records
        from db_utils import _open_results_db
        records = records() if callable(records) else records
        if not records:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                added = bookmark_records.add(db, group_id, records)
        except Exception as exc:
            self._record_bookmark_status(f"Could not bookmark: {exc}")
            return
        kind = {bookmark_records.REPORT_ROW: "row",
                bookmark_records.SEARCH_HIT: "hit"}.get(records[0]["kind"], "record")
        kind += "" if added == 1 else "s"
        already = len(records) - added
        note = f" ({already:,} already there)" if already else ""
        self._record_bookmark_status(f"Bookmarked {added:,} {kind} in “{group_name}”{note}.")
        if hasattr(self, "_refresh_bookmark_panel"):
            self._refresh_bookmark_panel()

    def _new_record_bookmark_group(self, records):
        from db_utils import _open_results_db, save_bookmark_group
        name, ok = QInputDialog.getText(self, "New Bookmark Group", "Group name:")
        name = (name or "").strip()
        if not ok or not name:
            return
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                group_id = save_bookmark_group(db, name)
        except Exception as exc:          # e.g. the name is already a group
            self._record_bookmark_status(f"Could not create “{name}”: {exc}")
            return
        self._add_record_bookmarks(records, group_id, name)

    def _record_bookmark_status(self, text):
        bar = getattr(self, "status_bar", None)
        if bar is not None:
            bar.showMessage(text, 6000)
        elif hasattr(self, "search_status"):
            self.search_status.setText(text)
