"""folder_tree.py — the folder tree: building it (reload_tree_entirely,
children filled in batches and on expand), finding and inserting items,
navigating to a path (navigate_tree_to_path, the private/var walk), what a
tree click shows (_on_tree_current_changed), the tree's right-click menu,
folder file counts worked out in the background, and fitting the column
and splitter. Moved verbatim from ffs-explorer.py (step 2h, 2026-12-19);
FastZipBrowser inherits FolderTreeMixin. Ticking is selection_ticks.py."""
import bisect
import off_window
import os
import threading
import time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QLabel, QMenu, QSizePolicy, QWidget)
from bg_pools import _BG_POOL, _CASE_OPEN_POOL
from concurrent.futures import Future
from contextlib import closing
from db_utils import _open_cache_db, load_blob, save_blob, save_folder_counts
from functools import partial
from lazy_selection_model import FRAME_BUDGET_SECS
from leveldb_viewer import _looks_like_leveldb_dir
from selection_state import _SELECTED_ROOT_MARKER, _TREE_COL_MIN, _TREE_PLACEHOLDER


class FolderTreeMixin:
    def _on_tree_item_expanded(self, index):
        """Lazy-load children when a tree node is expanded for the first time.

        Population runs in frame-sized batches so folders with tens of
        thousands of immediate children don't freeze the UI.  The placeholder
        guard doubles as re-entry protection: once the placeholder is removed
        a re-fired expanded signal returns early.  _tree_populating is NOT
        held across the async span — it would silently drop user checkbox
        ticks between batches, and new items can't emit spurious itemChanged
        because setCheckState happens before appendRow.

        The scroll position is saved before children are added and restored
        after Qt's internal scrollTo settles, so expanding a node keeps the
        viewport stable.
        """
        hpos = self.tree_view.horizontalScrollBar().value()
        vpos = self.tree_view.verticalScrollBar().value()
        item = self.tree_model.itemFromIndex(index)
        if item is None or item.rowCount() != 1:
            return
        placeholder = item.child(0)
        if placeholder is None or placeholder.data(Qt.ItemDataRole.UserRole) != _TREE_PLACEHOLDER:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is None:
            return
        if self._selected_chain_expand(item):
            return      # a "Selected Only" chain item: its chain children only
        item.removeRow(0)
        self._populate_tree_children_batched(item, path)
        QTimer.singleShot(0, lambda hpos=hpos, vpos=vpos: (
            self.tree_view.horizontalScrollBar().setValue(hpos),
            self.tree_view.verticalScrollBar().setValue(vpos)
        ))

    def _ensure_children_loaded(self, item):
        """If item still holds only a placeholder, replace it with real children.

        Synchronous by contract: callers (navigate_tree_to_path,
        _expand_to_private_var, _tick_single_path) walk paths level by level
        and need the complete child list before continuing.  If a batched
        expansion for this folder is mid-flight, drain it to completion
        instead of repopulating."""
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is not None and path in self._tree_pending_jobs:
            self._tree_pending_jobs[path]()
            return
        if item.rowCount() == 1:
            placeholder = item.child(0)
            if placeholder and placeholder.data(Qt.ItemDataRole.UserRole) == _TREE_PLACEHOLDER:
                if self._selected_chain_expand(item):
                    return      # a "Selected Only" chain item
                if path is not None:
                    self._tree_populating = True
                    item.removeRow(0)
                    self._populate_tree_children_batched(item, path, synchronous=True)
                    self._tree_populating = False

    def _find_tree_item(self, path: str, root_item=None):
        """Return the tree QStandardItem for *path* if already loaded under
        *root_item*, else None. root_item defaults to "/ [Full Filesystem]"
        (every existing caller's own expectation, unchanged) — pass
        self._selected_root_item to look under "Selected Only" instead,
        added 2026-09-27 for _refresh_tree_check_states, which needs to
        check both roots for an already-materialized item."""
        if root_item is None:
            invisible_root = self.tree_model.invisibleRootItem()
            if invisible_root.rowCount() == 0:
                return None
            root_item = invisible_root.child(0)  # "/ [Full Filesystem]"
        current = root_item
        if not path:
            return current
        for part in (p for p in path.split('/') if p):
            found = None
            for row in range(current.rowCount()):
                child = current.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == part:
                    found = child
                    break
            if found is None:
                return None
            current = found
        return current

    def _item_has_placeholder(self, item) -> bool:
        """Return True if item's only child is an unloaded placeholder."""
        return (item.rowCount() == 1
                and item.child(0) is not None
                and item.child(0).data(Qt.ItemDataRole.UserRole) == _TREE_PLACEHOLDER)

    def _insert_tree_folder_item(self, parent_item, ui_path: str, check_state):
        """Insert a folder item for *ui_path* under *parent_item* if not already present."""
        for row in range(parent_item.rowCount()):
            child = parent_item.child(row)
            if child.data(Qt.ItemDataRole.UserRole) == ui_path:
                return child
        item = self._new_tree_folder_item(ui_path, check_state)
        # In sorted position (the order _populate_tree_children_batched uses),
        # not at the end: a container found by a sweep in a folder with
        # thousands of subfolders was easy to miss at the bottom.
        row = parent_item.rowCount()
        for r in range(parent_item.rowCount()):
            other = parent_item.child(r).data(Qt.ItemDataRole.UserRole)
            if isinstance(other, str) and other != _TREE_PLACEHOLDER and other > ui_path:
                row = r
                break
        self._tree_populating = True
        try:
            parent_item.insertRow(row, [item])
        finally:
            self._tree_populating = False
        return item

    def _insert_tree_folder_items(self, parent_item, new_items) -> None:
        """_insert_tree_folder_item for many folders under one parent:
        *new_items* is [(ui_path, check_state)]. A parent not expanded yet
        (only its placeholder) gets nothing: expanding it builds every child
        from folder_map, ticks from _checked_folders. Otherwise the parent's
        children are read once and each run of new folders that lands in
        the same place goes in with one insertRows. One insert per folder,
        each reading every sibling twice, froze the window 6.7 s after
        Process Case unpacked IOS17's archives (v0.50.152 test, 2026-12-15)."""
        if not new_items or self._item_has_placeholder(parent_item):
            return
        existing = [parent_item.child(r).data(Qt.ItemDataRole.UserRole)
                    for r in range(parent_item.rowCount())]
        keys = [p if isinstance(p, str) else '' for p in existing]
        if any(keys[i] > keys[i + 1] for i in range(len(keys) - 1)):
            for ui_path, state in new_items:      # not in sorted order: one by one
                self._insert_tree_folder_item(parent_item, ui_path, state)
            return
        have = set(keys)
        runs: dict[int, list] = {}
        for ui_path, state in sorted(new_items):
            if ui_path in have:
                continue
            have.add(ui_path)
            runs.setdefault(bisect.bisect_right(keys, ui_path), []).append(
                self._new_tree_folder_item(ui_path, state))
        if not runs:
            return
        self._tree_populating = True
        self.tree_view.setUpdatesEnabled(False)
        try:
            offset = 0
            for pos in sorted(runs):
                items = runs[pos]
                parent_item.insertRows(pos + offset, items)
                offset += len(items)
        finally:
            self.tree_view.setUpdatesEnabled(True)
            self._tree_populating = False

    def _new_tree_folder_item(self, ui_path: str, check_state):
        """A folder item for the tree (with its placeholder when it has
        children to load), not yet inserted."""
        item = QStandardItem(self._tree_label(ui_path))
        item.setData(ui_path, Qt.ItemDataRole.UserRole)
        item.setEditable(False)
        item.setCheckable(True)
        item.setCheckState(check_state)
        self._research_tree_style(item, ui_path)
        if self.folder_map.get(ui_path):
            placeholder = QStandardItem()
            placeholder.setData(_TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
            item.appendRow(placeholder)
        return item

    def _tree_label(self, ui_path: str) -> str:
        """A folder-tree node's text: its display name, plus " (EM)" for a
        database/plist/web cache record with embedded media inside (owner
        request, 2026-10-23), matching its "(EM)" type in the file list."""
        label = self._display_name(ui_path.split('/')[-1])
        if ui_path in self._embedded_media_containers:
            label += ' (EM)'
        return label

    def _select_file_by_path(self, path: str) -> None:
        """Select and scroll to the file-browser row for *path*, if visible."""
        # the model's path lookup, not a walk through every row (a lazy
        # model would build each row it passed)
        row = self.file_model.row_of_path(path)
        if row >= 0:
            src_idx   = self.file_model.index(row, 0)
            proxy_idx = self.proxy_model.mapFromSource(src_idx)
            if proxy_idx.isValid():
                self.file_view.selectRow(proxy_idx.row())
                self.file_view.scrollTo(
                    proxy_idx, QAbstractItemView.ScrollHint.EnsureVisible)

    def _reset_tree_model(self):
        # Invalidate in-flight populate batches — their closures hold items of
        # the model being replaced, and touching those after the swap would
        # raise "Internal C++ object already deleted".
        self._tree_gen += 1
        self._tree_pending_jobs.clear()
        self.tree_model = QStandardItemModel()
        self.tree_model.setHorizontalHeaderLabels(['Folder Structure'])
        self.tree_model.itemChanged.connect(self.on_tree_item_changed)

    def _expand_to_private_var(self):
        """Expand the tree down to private/var on GrayKey load so its children
        are visible. Does not select anything or trigger the file browser."""
        invisible_root = self.tree_model.invisibleRootItem()
        if invisible_root.rowCount() == 0:
            return
        root = invisible_root.child(0)  # "/ [Full Filesystem]"
        self._ensure_children_loaded(root)
        self.tree_view.expand(self.tree_model.indexFromItem(root))
        for seg in ("private", "var"):
            found = None
            for row in range(root.rowCount()):
                child = root.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == seg:
                    found = child
                    break
            if found is None:
                break
            self._ensure_children_loaded(found)
            self.tree_view.expand(self.tree_model.indexFromItem(found))
            root = found
        # Scroll so the expanded node is visible without selecting it
        idx = self.tree_model.indexFromItem(root)
        QTimer.singleShot(0, lambda: self.tree_view.scrollTo(
            idx, self.tree_view.ScrollHint.PositionAtTop))

    def _expand_walk_to_path(self, target_path: str, root_item=None):
        """Expand (and lazily populate) the tree from root_item down to
        target_path, returning the final QStandardItem actually reached —
        an ANCESTOR of target_path if the walk can't go all the way (e.g.
        target_path doesn't exist, or 'hide empty folders' currently
        hides part of the path). None if root_item is None (the default)
        and the tree hasn't been populated at all yet. Factored out
        2026-09-26, originally to also share with a since-superseded
        'Selected only' implementation (see the "Selected only" tree
        Conventions entry for the dual-root design that replaced it) —
        kept as its own function regardless, since navigate_tree_to_path's
        own select+scroll+navigate tail is a distinct concern from this
        walk. root_item defaults to "/ [Full Filesystem]" (every existing
        caller's own expectation, unchanged); pass self._selected_root_item
        to walk the "Selected Only" branch instead — added the same day
        for the tree-position carry-over feature (_carry_over_tree_
        selection) and reused by navigate_tree_to_path's own "Jump to"
        branch-awareness, see each method's own docstring."""
        if root_item is None:
            invisible_root = self.tree_model.invisibleRootItem()
            if invisible_root.rowCount() == 0:
                return None
            root_item = invisible_root.child(0)  # "/ [Full Filesystem]"
        current = root_item
        self._ensure_children_loaded(current)
        self.tree_view.expand(self.tree_model.indexFromItem(current))
        parts = [p for p in target_path.split('/') if p]

        for part in parts:
            found = False
            for row in range(current.rowCount()):
                child = current.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == part:
                    self._ensure_children_loaded(child)
                    self.tree_view.expand(self.tree_model.indexFromItem(child))
                    current = child
                    found = True
                    break
            if not found: break
        return current

    def _tree_item_root_is_selected_only(self, item) -> bool:
        """True when *item* belongs to the "Selected Only" branch rather
        than "/ [Full Filesystem]" — walks up to the top-level ancestor
        and compares identity against self._selected_root_item. Added
        2026-10-03 for the "Recursive" checkbox's own on_folder_selected
        branch, which must only ever apply within "Selected Only" —
        checking item ancestry directly rather than the separate
        self._selected_only_mode flag, since that flag only tracks which
        branch is currently VISIBLE and item identity is the more direct,
        always-correct signal for "which branch was this click in"."""
        current = item
        while current is not None and current.parent() is not None:
            current = current.parent()
        return current is self._selected_root_item

    def navigate_tree_to_path(self, target_path):
        """Used by "Jump to ▾" and every other programmatic tree jump.

        Added 2026-09-26, direct request: "if the user select[s] the
        jump to and the selected view is present then the folder tree
        will hi[gh]light the folder in the selected list[;] but if it is
        not present then it will switch to the full tree." While
        "Selected only" is showing, tries the jump target there FIRST —
        staying on that branch if it's genuinely part of the current
        scope — and only falls back to "Full Filesystem" (switching the
        view there) when the target isn't reachable in "Selected only" at
        all. When "Selected only" isn't active to begin with, this is
        unchanged from before — a plain jump on the full tree."""
        if self._selected_only_mode:
            item = self._expand_walk_to_path(target_path, root_item=self._selected_root_item)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == target_path:
                self._navigate_tree_select_and_open(item)
                return
            # Not part of the current "Selected only" scope -- fall back
            # to the full tree instead of jumping nowhere.
            self._apply_selected_only(False)
        current = self._expand_walk_to_path(target_path)
        if current is None:
            return
        self._navigate_tree_select_and_open(current)

    def _navigate_tree_select_and_open(self, item) -> None:
        """The shared select+scroll+open tail navigate_tree_to_path uses
        for either branch — factored out 2026-09-26 so both the
        "Selected only" and "Full Filesystem" jump paths share exactly
        one implementation of it. setCurrentIndex alone drives the
        actual scrolling — see _on_tree_current_changed, connected to
        the tree's own selection model — so this no longer needs its
        own visibility check."""
        new_idx = self.tree_model.indexFromItem(item)
        self.tree_view.setCurrentIndex(new_idx)
        self._view_is_recursive = False
        self.on_folder_selected(new_idx)

    def _on_tree_current_changed(self, current, previous) -> None:
        """Connected to the tree's own QItemSelectionModel.currentChanged
        — reconnected after every setModel() call, since Qt replaces the
        selection model each time (see each setModel call site) — so
        this one slot covers every way the tree's current item can
        change: a click, arrow keys, or any of this file's many
        programmatic jumps/rebuilds/redirects. Added 2026-10-05, direct
        request to keep the selected item "clear[ly] visible" by always
        showing it in hierarchical context rather than isolated:
        vertically, the row directly ABOVE the selection (its immediate
        predecessor in display order — NOT necessarily its parent, e.g.
        when the selection has preceding siblings or their own expanded
        subtrees) should stay visible too, not just the selection
        itself; horizontally, the PARENT's own name/arrow specifically
        should stay visible from its own start, even if the child's full
        name has to be cut off on the right to make room. Replaces what
        used to be separate, inconsistent manual scrollTo calls at each
        selection call site.

        Two real, non-obvious Qt behaviors confirmed empirically here
        (reproduced on a bare QTreeView with no app code involved, not
        just this view) before relying on them:
          1. QTreeView.scrollTo(idx, EnsureVisible) only scrolls the
             MINIMUM distance needed — when the target is below the
             current viewport (the common case: selecting/navigating
             forward/down), that lands it flush against the BOTTOM edge,
             with nothing of it visible below and no row of context
             above it guaranteed either. Direct report, 2026-10-06: "the
             vertical lock is at the bottom I want near the top just
             leave one row above" — EnsureVisible is the wrong primitive
             for that; PositionAtTop plus a one-row-up nudge (below) is
             used instead, whenever a scroll is actually needed at all.
          2. QTreeView.scrollTo(idx, EnsureVisible) only ever adjusts the
             VERTICAL scrollbar — it never touches the horizontal one,
             even when the item's rect is entirely outside the viewport
             horizontally. Only PositionAtCenter/Top/Bottom move it (and
             PositionAtTop resets it to 0, harmless here since the
             horizontal section below always recomputes its target from
             whatever the scrollbar's value is at that point, never
             assuming it's unchanged from before this method ran).
             Confirmed by scrolling a deeply-indented item with EnsureVisible
             and observing the horizontal scrollbar's value never changes."""
        if not current.isValid():
            return
        item = self.tree_model.itemFromIndex(current)
        if item is None:
            return
        viewport_rect = self.tree_view.viewport().rect()

        # Vertical: if the item isn't already fully on-screen, land it
        # near the TOP of the viewport (not minimally-scrolled flush
        # against whichever edge is nearest, which is what plain
        # EnsureVisible does and is what prompted this fix) — then nudge
        # up by one row so the immediately preceding row (in display
        # order, not necessarily the parent) stays visible as context
        # above it. Already fully visible -> leave the scroll position
        # alone (don't yank the view on every click) except for that same
        # one-row-of-context nudge if it's missing. verticalScrollMode
        # defaults to ScrollPerItem for this view (confirmed empirically
        # — never set explicitly anywhere in this file), so a single step
        # is exactly one row.
        cur_rect = self.tree_view.visualRect(current)
        fully_visible = (viewport_rect.top() <= cur_rect.top()
                          and cur_rect.bottom() <= viewport_rect.bottom())
        if not fully_visible:
            self.tree_view.scrollTo(current, QAbstractItemView.ScrollHint.PositionAtTop)
        above_idx = self.tree_view.indexAbove(current)
        if above_idx.isValid():
            above_rect = self.tree_view.visualRect(above_idx)
            if above_rect.top() < viewport_rect.top():
                vsb = self.tree_view.verticalScrollBar()
                vsb.setValue(max(vsb.minimum(), vsb.value() - 1))

        # A mouse click: the row is already on screen under the pointer.
        # Moving sideways here (to show the parent's start) and then
        # _on_tree_clicked putting the click-time position back made the
        # view jerk left then right on every click (reported 2026-11-02).
        if getattr(self, '_tree_mouse_press', False):
            return

        parent_item = item.parent()
        if parent_item is None:
            return  # top-level root ("/ [Full Filesystem]" / "Selected Only") has no parent to show
        parent_index = self.tree_model.indexFromItem(parent_item)
        if not parent_index.isValid():
            return

        # Horizontal: horizontalScrollMode defaults to ScrollPerPixel
        # (also confirmed empirically) and scrollTo never moves it (see
        # docstring above), so compute the target value directly rather
        # than nudging from wherever scrollTo happened to leave it.
        # "Virtual" (scroll-independent) x positions are recovered by
        # adding back the CURRENT scrollbar value to each item's
        # scroll-relative visualRect — this must happen before the
        # scrollbar is changed below, since visualRect reports positions
        # relative to whatever the scroll position is at the time of the
        # call. Priority, per direct request: the parent's own name/
        # arrow start must stay visible even if that cuts off the
        # (already-indicated-by-selection) child's own full name on the
        # right — so the final value is capped at the parent's own
        # virtual left edge, never scrolled past it.
        hsb = self.tree_view.horizontalScrollBar()
        cur_hsb = hsb.value()
        child_rect = self.tree_view.visualRect(current)
        child_virtual_left = child_rect.left() + cur_hsb
        child_virtual_right = child_virtual_left + child_rect.width()
        if child_virtual_left < cur_hsb:
            desired = child_virtual_left
        elif child_virtual_right > cur_hsb + viewport_rect.width():
            desired = child_virtual_right - viewport_rect.width()
        else:
            desired = cur_hsb
        parent_rect = self.tree_view.visualRect(parent_index)
        parent_virtual_left = parent_rect.left() + cur_hsb
        new_hsb = min(desired, parent_virtual_left)
        hsb.setValue(max(hsb.minimum(), min(hsb.maximum(), new_hsb)))

    def _update_tree_column(self):
        """Keep the tree column filling the panel, with a minimum for deep nesting."""
        vw = self.tree_view.viewport().width()
        self.tree_view.header().resizeSection(0, max(vw, _TREE_COL_MIN))

    def _on_tree_clicked(self, index):
        # Preserve the horizontal scroll position when a tree item is clicked.
        hpos = getattr(self, '_tree_click_hpos', self.tree_view.horizontalScrollBar().value())
        self.on_folder_selected(index)
        QTimer.singleShot(0, lambda hpos=hpos: self.tree_view.horizontalScrollBar().setValue(hpos))

    def _count_files_recursive(self, folder_path: str, visited: set | None = None) -> int:
        """Return the total number of files under folder_path (recursive, no double-counting)."""
        if folder_path in self._file_count_cache:
            return self._file_count_cache[folder_path]
        if visited is None:
            visited = set()
        if folder_path in visited:
            return 0
        visited.add(folder_path)
        count = 0
        for child in self.folder_map.get(folder_path, []):
            if child in self.folder_map:
                count += self._count_files_recursive(child, visited)
            else:
                count += 1
        self._file_count_cache[folder_path] = count
        return count

    def _start_precompute_folder_counts(self):
        """Begin batch precomputation of all folder file counts on the main thread."""
        self._precompute_zip_path = self.zip_path
        # Deepest-first: every recursive call finds its subfolders already
        # cached, so each call only touches immediate children.  In arbitrary
        # order the first near-root folder would walk the entire archive in
        # one uninterruptible slot (hundreds of ms for 300k+ entries).
        # The order is worked out in the background (a sort of every folder
        # path on the window thread), and the tree waits for the counts
        # (a case-open job, _build_tree_when_case_ready).
        self._precompute_folders = []
        self._precompute_batch_index = 0
        self._precompute_done = done = Future()
        self._track_load_job('folder file counts', done)
        order = _BG_POOL.submit(lambda fm=self.folder_map: sorted(
            fm.keys(), key=lambda p: p.count('/'), reverse=True))
        zip_path = self.zip_path

        def _wait():
            if self.zip_path != zip_path:
                done.set_result(None)
                return
            if not order.done():
                QTimer.singleShot(30, _wait)
                return
            try:
                self._precompute_folders = order.result()
            except Exception:
                done.set_result(None)
                return
            self._precompute_counts_batch()
        QTimer.singleShot(30, _wait)

    def _precompute_counts_batch(self):
        if self.zip_path != self._precompute_zip_path:
            self._precompute_done.set_result(None)
            return  # archive changed; abort stale callbacks
        folders = self._precompute_folders
        i = self._precompute_batch_index
        deadline = time.monotonic() + FRAME_BUDGET_SECS
        while i < len(folders):
            self._count_files_recursive(folders[i])
            i += 1
            if time.monotonic() >= deadline:
                break
        self._precompute_batch_index = i
        if i < len(folders):
            QTimer.singleShot(0, self._precompute_counts_batch)
        else:
            self._save_folder_counts_to_db()
            self._precompute_done.set_result(None)

    def _save_folder_counts_to_db(self):
        if not self._case_dir:
            return
        counts = dict(self._file_count_cache)
        case_dir = self._case_dir
        def _save():
            try:
                with closing(_open_cache_db(case_dir)) as db:
                    save_folder_counts(db, counts)
            except Exception:
                pass
        self._track_load_job('saving folder counts', _CASE_OPEN_POOL.submit(_save))

    def show_tree_context_menu(self, point):
        index = self.tree_view.indexAt(point)
        if not index.isValid(): return
        self.tree_view.setCurrentIndex(index)
        item = self.tree_model.itemFromIndex(index)
        folder_path = item.data(Qt.ItemDataRole.UserRole) if item else None
        menu = QMenu(self)
        if folder_path is not None:
            if self._branch_has_checked(folder_path):
                rec_act = QAction("☐ Recursively Deselect", self)
                rec_act.triggered.connect(partial(self._recursive_untick_folder, index))
            else:
                rec_act = QAction("☑ Recursively Add All Files", self)
                rec_act.triggered.connect(partial(self._recursive_tick_folder, index))
            menu.addAction(rec_act)
            menu.addSeparator()
            # Bookmark all files under this folder — collected lazily: walking
            # a big branch is O(archive), so defer it until a bookmark action
            # is actually clicked instead of paying it on every right-click.
            self._bookmark_submenu(
                menu, partial(self._collect_bookmark_paths, folder_path))
            self._bm_add_insitu_jumps(menu, folder_path)
            self._research_menu_action(menu, folder_path)
            menu.addSeparator()
            # Offered whenever this folder either still looks like a real,
            # undecoded LevelDB directory (folder_map still shows its own
            # real CURRENT/MANIFEST/.ldb/.log children — see
            # leveldb_viewer.py's own _looks_like_leveldb_dir) OR has
            # already been decoded (on_folder_selected does this
            # automatically on first double-click/navigation — see
            # _maybe_decode_leveldb_on_navigate) — in which case
            # folder_map[folder_path] now holds synthetic per-record
            # paths instead, so _looks_like_leveldb_dir itself would no
            # longer recognize it, hence the second, explicit
            # _leveldb_folder_map check. Either way this action is a
            # one-off PEEK (per direct user confirmation) — it never
            # changes what a normal double-click on this folder shows
            # afterward, records stay the default.
            if self._case_dir and (
                    folder_path in self._leveldb_folder_map
                    or _looks_like_leveldb_dir(self.folder_map, folder_path)):
                ldb_act = QAction("👁️ View Raw LevelDB Files", self)
                ldb_act.triggered.connect(
                    partial(self._peek_leveldb_raw_files, folder_path))
                menu.addAction(ldb_act)
                menu.addSeparator()
        export_act = QAction("📁 Export Folder (Recursive)", self)
        export_act.triggered.connect(partial(self.handle_export_request, is_tree=True))
        menu.addAction(export_act)
        menu.exec(self.tree_view.viewport().mapToGlobal(point))

    def _descendant_folders(self, root: str) -> list[str]:
        """Return *root* and every descendant folder path, from folder_map.

        Pure dict traversal — never touches the tree widgets, so it stays
        fast (<0.5 s) even for the archive root on 500k-entry archives.
        """
        fm = self.folder_map
        if root not in fm:
            return []
        # A small branch is walked. A big one is a pass over the folder
        # names instead (_all_folder_names, kept per case): walking reads
        # every folder's whole child list, files included, which for the
        # root of a 2.19-million-entry case took 22.7 s of frozen window
        # when it was ticked (2026-11-21). Same folders either way.
        if root == '' and len(fm) > 5000:
            # every folder hangs under the root (_build_folder_tree links
            # each up to it), as the walk below would find, after
            # 0.13-0.35 s of reading child lists
            return list(self._all_folder_names())
        seen = {root}
        out = [root]
        stack = [root]
        while stack:
            for child in fm.get(stack.pop(), ()):
                if child in fm and child not in seen:
                    seen.add(child)
                    out.append(child)
                    stack.append(child)
            if len(out) > 5000:
                break
        else:
            return out
        names = self._all_folder_names()
        if root == '':
            return list(names)
        pre = root + '/'
        return [root] + [k for k in names if k.startswith(pre)]

    def _all_folder_names(self) -> list:
        """Every folder path of the case, kept until folders are added
        (nested archives, embedded media). Built in the background when
        the case opens (_start_case_meta_load), so the first big tick only
        reads it; 1.6 s to build for 475,233 folders."""
        fm = self.folder_map
        got = getattr(self, '_folder_names_cache', None)
        if got is not None and got[0] is fm and got[1] == len(fm):
            return got[2]
        # Saved in casecache.db per file table and folder count: folders are
        # only added when archives are unpacked or media carved, so a
        # reopen reads it (built, ~3.7 s on 475,233 folders, 2026-11-22).
        table = getattr(fm, 'table', None)
        case_dir = getattr(self, '_case_dir', None)
        saved_as = (f"1|{os.path.basename(table.path)}|{len(fm)}"
                    if table is not None and case_dir else None)
        names = None
        if saved_as:
            try:
                import msgpack
                with closing(_open_cache_db(case_dir)) as db:
                    raw = load_blob(db, 'folder_names', saved_as)
                if raw is not None:
                    # in pieces on a worker: one unpackb of every folder
                    # name held Python's lock beside the window (off_window)
                    names = (off_window.unpackb_list_chunked(raw)
                             if threading.current_thread() is not threading.main_thread()
                             else msgpack.unpackb(raw, raw=False))
            except Exception:
                names = None
        if names is None:
            if threading.current_thread() is threading.main_thread():
                names = list(fm)
            else:
                # a background build pauses every 5,000 folders so the window
                # gets Python's lock (reading the file table is Python code)
                names = []
                for i, k in enumerate(fm):
                    names.append(k)
                    if i % 5000 == 4999:
                        time.sleep(0.001)
            if saved_as:
                try:
                    import msgpack
                    with closing(_open_cache_db(case_dir)) as db:
                        save_blob(db, 'folder_names', saved_as,
                                  off_window.packb_list_chunked(names))
                except Exception:
                    pass
        self._folder_names_cache = (fm, len(fm), names)
        return names

    def _collapse_tree(self):
        self.tree_view.collapseAll()
        # Keep the root node expanded so the top-level folders are visible
        root = self.tree_model.item(0)
        if root:
            self.tree_view.expand(self.tree_model.indexFromItem(root))

    def reload_tree_entirely(self):
        if not self.folder_map:
            # Nothing to populate — don't leave the load bar spinning forever.
            self._tree_done = True
            self._maybe_hide_load_progress()
            return
        self._reset_tree_model()
        self.tree_view.setModel(self.tree_model)
        self.tree_view.selectionModel().currentChanged.connect(self._on_tree_current_changed)
        self._tree_populating = True
        root_item = QStandardItem("/ [Full Filesystem]")
        root_item.setData("", Qt.ItemDataRole.UserRole)
        root_item.setEditable(False)
        root_item.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        root_item.setCheckable(True)
        root_item.setCheckState(self._tree_check_state_for(""))
        self.tree_model.invisibleRootItem().appendRow(root_item)
        self._fs_root_item = root_item

        # "Selected Only" — a SECOND, always-present top-level root next
        # to "/ [Full Filesystem]", holding just the checked/bookmarked
        # folder(s) — added 2026-09-26, replacing an earlier same-day
        # design that filtered/rebuilt the real tree itself on every
        # toggle, per direct follow-up: "there is a pregnant pause as the
        # filter happens[;] can we instead have two list[s] and as the
        # files are s[e]lected they are added to the other list and
        # therefore it is just a qu[i]ck switch? ... a common root and
        # when the file[s] are s[e]lected... they are copied there and...
        # [switching] is [just] hiding and showing that branch of the
        # tree." Built directly from self._selected_only_scope's own path
        # COMPONENTS (_rebuild_selected_only_children) rather than by
        # enumerating and rejecting every sibling at each ancestor level
        # the way filtering the generic population loop used to — cheap
        # regardless of archive size. Switching between the two is a
        # plain QTreeView.setRowHidden flip (_apply_selected_only_visibility)
        # — instant, never a rebuild of either tree.
        self._selected_root_item = QStandardItem("Selected Only")
        self._selected_root_item.setData(_SELECTED_ROOT_MARKER, Qt.ItemDataRole.UserRole)
        self._selected_root_item.setEditable(False)
        self._selected_root_item.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        self._selected_root_item.setFlags(
            self._selected_root_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.tree_model.invisibleRootItem().appendRow(self._selected_root_item)
        # "Recursive" checkbox, embedded directly on this row — moved here
        # 2026-10-03 from a separate toolbar checkbox, direct follow-up
        # ("i want the recursive check box to be on the root selected
        # only item... it would look nicer"). A real QCheckBox via
        # setIndexWidget, not the item's own (unused) checkbox machinery
        # — that machinery already means something very different for an
        # ordinary folder item (the 2/3-click tick cycle), and this root
        # is deliberately kept non-checkable to stay out of that system
        # entirely. The widget covers the whole cell, so it carries its
        # own "Selected Only" label (matching the item's own text/font)
        # rather than leaving the underlying item's text to show through.
        # Rebuilt fresh on every full tree reload (this method), same
        # lifecycle as the root item itself; _rebuild_selected_only_
        # children only touches this item's CHILDREN, never this row, so
        # the widget survives every scope change untouched in between.
        #
        # Both the label AND the checkbox need an explicit Fixed size
        # policy, with addStretch() moved to AFTER them (not between) —
        # found by direct visual inspection (two real screenshots), not
        # assumed correct from the geometry alone. setIndexWidget always
        # stretches the container to fill the ENTIRE cell rect, which for
        # this tree's own column can be far wider than the actually-
        # visible left panel (column 0 is kept at least viewport-width
        # wide even when most of that width is blank, to support
        # deep-nesting horizontal scroll — see _update_tree_column). A
        # trailing addStretch() alone wasn't enough: with no stretch
        # AFTER it, QCheckBox's own default size policy let Qt expand
        # ITS width to absorb the leftover space (88px -> 482px) instead
        # of leaving it blank, pushing the box's own glyph far to the
        # right of its label — invisible without horizontal scrolling,
        # same end symptom as the original addStretch()-before-it
        # attempt (which instead pushed the whole checkbox, correctly
        # sized, off to the column's far edge). Pinning both widgets
        # Fixed and only then consuming the real leftover space with a
        # trailing stretch keeps everything snug, immediately after the
        # label, regardless of how wide the underlying column is.
        _sel_row = QWidget()
        _sel_layout = QHBoxLayout(_sel_row)
        _sel_layout.setContentsMargins(4, 1, 4, 1)
        _sel_layout.setSpacing(8)
        _sel_label = QLabel("Selected Only")
        _sel_label.setFont(QFont("Arial", weight=QFont.Weight.Bold))
        _sel_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        _sel_layout.addWidget(_sel_label)
        self._selected_only_recursive_chk = QCheckBox("Recursive")
        self._selected_only_recursive_chk.setChecked(True)
        self._selected_only_recursive_chk.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._selected_only_recursive_chk.setToolTip(
            "When checked (the default), clicking a folder in this tree "
            "shows every file in that folder and all of its subfolders. "
            "Unchecked shows only that folder's own direct files, same "
            "as the full-filesystem tree always does.")
        self._selected_only_recursive_chk.toggled.connect(
            self._on_selected_only_recursive_toggled)
        _sel_layout.addWidget(self._selected_only_recursive_chk)
        # "Only Show Selected" — added 2026-10-08, direct request: a
        # folder opened via this tree can hold many files besides the
        # ones actually bookmarked/ticked (e.g. a photos folder with a
        # handful of bookmarked images among hundreds of others),
        # making the bookmarked ones hard to spot. Unchecked by default
        # (unchanged "show everything in this folder" behavior) — see
        # _show_bookmark_group/_show_view_files for where the
        # default is forced differently per entry point (a view
        # defaults to checked, since its whole point is showing only
        # the relevant media, not everything in whatever folder it
        # happens to sit in).
        self._selected_only_filter_chk = QCheckBox("Only Show Selected")
        self._selected_only_filter_chk.setChecked(False)
        self._selected_only_filter_chk.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._selected_only_filter_chk.setToolTip(
            "When checked, a folder opened in this tree shows only the "
            "files that are actually part of the current selection "
            "(ticked, or bookmarked in this group), hiding everything "
            "else in that folder. Unchecked (the default) shows every "
            "file in the folder, same as before this existed.")
        self._selected_only_filter_chk.toggled.connect(
            self._on_selected_only_filter_toggled)
        _sel_layout.addWidget(self._selected_only_filter_chk)
        _sel_layout.addStretch()
        self.tree_view.setIndexWidget(
            self.tree_model.indexFromItem(self._selected_root_item), _sel_row)
        self._rebuild_selected_only_children()
        self._apply_selected_only_visibility()

        self._populate_tree_children_batched(root_item, "", on_done=lambda: self._on_tree_loaded(root_item))

    def _populate_tree_children_batched(self, parent_item, parent_path,
                                        on_done=None, synchronous=False):
        """Add immediate folder children of parent_path to parent_item.

        The only up-front work is a plain string sort — all filtering happens
        inside the frame-budgeted loop (the empty-folder check resolves each
        entry, which is too slow to run for 50k children before the first
        frame).  Batches abort if the tree model is replaced (_tree_gen), and
        a synchronous drain is registered in _tree_pending_jobs so
        _ensure_children_loaded callers can finish an in-flight population
        on demand.  With synchronous=True the whole population runs before
        returning."""
        children = sorted(self.folder_map.get(parent_path, []))
        state = {'idx': 0, 'done': False}
        my_gen = self._tree_gen

        def _step(deadline):
            """Add children until done (returns True) or deadline hit.

            Guards against a real, confirmed reentrancy crash (found
            2026-10-01 while testing the selection/checkbox system):
            Qt can synchronously re-enter the event queue from inside an
            unrelated widget-geometry read (e.g. QWidget.height() forcing
            a pending layout flush) and fire this job's own queued
            QTimer.singleShot(0, _batch) callback from a nested call —
            by which point a LATER tick's own tree rebuild may have
            already deleted parent_item. my_gen != self._tree_gen catches
            a full tree reset, but not every item deletion goes through
            that counter (e.g. a tri-state refresh replacing a branch).
            Same defensive shape as SqlHitInterpretWorker's own
            try/except RuntimeError backstop for the identical stale-C++-
            object failure mode — bail out quietly rather than crash."""
            while state['idx'] < len(children):
                p = children[state['idx']]
                state['idx'] += 1
                in_fm = p in self.folder_map
                is_empty_dir = not in_fm and self._is_empty_folder_entry(p)
                if not in_fm and not is_empty_dir:
                    continue  # genuine file — not a directory
                if in_fm and self._should_hide_folder(p):
                    continue
                if is_empty_dir and self._hide_empty_folders:
                    continue
                item = QStandardItem(self._tree_label(p))
                item.setData(p, Qt.ItemDataRole.UserRole)
                item.setEditable(False)
                item.setCheckable(True)
                item.setCheckState(self._tree_check_state_for(p))
                self._research_tree_style(item, p)
                try:
                    parent_item.appendRow(item)
                    if self.folder_map.get(p):
                        placeholder = QStandardItem()
                        placeholder.setData(_TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
                        placeholder.setEditable(False)
                        item.appendRow(placeholder)
                except RuntimeError:
                    # parent_item's own underlying C++ object was deleted
                    # out from under this job by a later tree rebuild —
                    # see this function's own docstring. Nothing left to
                    # populate; stop this job for good rather than retry
                    # a target that no longer exists.
                    state['idx'] = len(children)
                    return True
                if deadline is not None and time.monotonic() >= deadline:
                    return False
            return True

        def _finish():
            if state['done']:
                return
            state['done'] = True
            self._tree_pending_jobs.pop(parent_path, None)
            if on_done:
                on_done()

        def _drain():
            if state['done'] or my_gen != self._tree_gen:
                return
            if _step(None):
                _finish()

        def _batch():
            if state['done'] or my_gen != self._tree_gen:
                return
            if _step(time.monotonic() + FRAME_BUDGET_SECS):
                _finish()
            else:
                QTimer.singleShot(0, _batch)

        self._tree_pending_jobs[parent_path] = _drain
        if synchronous:
            _drain()
        else:
            QTimer.singleShot(0, _batch)

    def _fit_splitter_to_tree(self):
        """Resize the splitter so the tree panel is wide enough to show its
        top-level content.  The user can drag it smaller or larger."""
        # Measure natural content width (only top-level rows are loaded due to
        # lazy expansion).  resizeColumnToContents sets the column to content
        # width, but _update_tree_column will immediately restore it to the
        # correct 1000 px minimum — so we read the value first, then restore.
        self.tree_view.resizeColumnToContents(0)
        content_w = self.tree_view.columnWidth(0)
        self._update_tree_column()   # restore to max(viewport, _TREE_COL_MIN)
        tree_w = max(content_w, 280) + self.tree_view.verticalScrollBar().sizeHint().width() + 12
        total = self.splitter.width()
        if total > 0:
            self.splitter.setSizes([tree_w, max(total - tree_w, 200)])
