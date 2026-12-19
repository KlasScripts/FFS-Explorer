"""selection_ticks.py — ticking files and folders in the tree and the File
Browser, and the "Selected only" tree: tick and untick (whole branches,
full-folder collapse, exclusions under a ticked folder), the tick state
shown on folders, the Selected Files count, the File Browser's checkbox
column, and the dual-root "Selected only" branch built off the window.
Moved verbatim from ffs-explorer.py (step 2g, 2026-12-19); FastZipBrowser
inherits SelectionTicksMixin. The selection itself is selection_state.py."""
import off_window
import selection_state
import startup_log
from PySide6.QtCore import QModelIndex, Qt, QTimer
from PySide6.QtGui import QStandardItem
from file_table_model import FileTableModel
from functools import partial
from itertools import chain, islice
from lazy_selection_model import _run_in_slices, _SLICE, _sorted_in_slices
from selection_state import (
    _count_selected_files_steps, _selected_only_plan, _SELECTED_ROOT_MARKER,
    _top_scope_paths, _TREE_PLACEHOLDER)


class SelectionTicksMixin:
    def on_tree_item_changed(self, item):
        if self._tree_populating:
            return
        if not item.isCheckable():
            # Qt's itemChanged fires for ANY data-role change on an
            # item, not just CheckStateRole — a non-checkable item
            # (the synthetic "Selected Only" root marker, or anything
            # else that never carries a real checkbox) has nothing to
            # do with selection regardless of what just changed on it.
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is None or path == _TREE_PLACEHOLDER:
            return
        # Compare against MY OWN authoritative state, not a binary
        # Checked/Unchecked read of Qt's own click outcome — updated
        # 2026-10-02 alongside the folder-checkbox 2/3-click cycle
        # below. This still correctly catches the real, confirmed bug
        # found 2026-10-01 (any unrelated data-role change — e.g.
        # _refresh_research_styling restyling the synthetic "Selected
        # Only" root item — fires itemChanged too, not just a real
        # click): if Qt's reported checkState already matches what
        # _tree_check_state_for says it should be, nothing real
        # changed, so there's nothing to do. Any genuine disagreement
        # (a real click landed, in ANY direction Qt's own non-tristate
        # delegate happened to toggle it to) means it's time to advance
        # the cycle — see _advance_folder_tick_state's own docstring for
        # why the SPECIFIC raw value Qt computed is never trusted, only
        # used as a "something happened" signal.
        if item.checkState() == self._tree_check_state_for(path):
            return
        self._advance_folder_tick_state(path)
        if path in self._checked_folders or path in self._partial_folders:
            # Moved to a MORE-checked state — expand to show what's
            # newly included, same as the old single-click behavior.
            self.tree_view.expand(self.tree_model.indexFromItem(item))
        self.tree_view.viewport().update()
        if not self._rebuild_pending:
            self._rebuild_pending = True
            QTimer.singleShot(0, self._deferred_rebuild)

    def _folder_has_subfolders(self, path: str) -> bool:
        """True if path has at least one real child that's itself a
        folder — added 2026-10-02 alongside the refined folder-tick
        cycle (see _advance_folder_tick_state's own docstring for why
        this distinction matters)."""
        return any(c in self.folder_map for c in self.folder_map.get(path, []))

    def _folder_has_direct_files(self, path: str) -> bool:
        """True if path has at least one real child that's a plain
        FILE (not a subfolder) — added 2026-10-02, a real gap found by
        direct testing: a folder that's a pure CONTAINER of subfolders
        (every direct child is itself a folder, no files of its own —
        a real, not-uncommon shape, e.g. an app's bare data/ directory)
        has nothing for the 'half' step (_checked_files gains this
        folder's own direct files) to actually tick — clicking such a
        folder was a silent, total no-op, since _partial_folders' own
        ancestor walk had nothing new to mark it half FROM. See
        _advance_folder_tick_state's own docstring for how this and
        _folder_has_subfolders together decide whether the 3-state
        cycle even applies."""
        return any(c not in self.folder_map for c in self.folder_map.get(path, []))

    def _tick_folder_full(self, path: str) -> None:
        """path and every descendant folder (_descendant_folders — the
        SAME mechanism the pre-existing right-click 'Tick folder and
        all descendants' already uses) go into _checked_folders,
        covering every file at every depth once the aggregate view
        renders each checked folder's own direct children. Clears any
        shallow-tick leftovers (_checked_files) at every level under
        path — redundant once the folder membership already covers
        them. Shared by the normal cycle's half->full step and the
        leaf-folder none->full direct jump (see
        _advance_folder_tick_state).

        Also tries to COLLAPSE path's own ancestors back to 'full' —
        added 2026-10-02, direct bug report: excluding one child of a
        fully-checked folder correctly demotes it to half
        (_exclude_from_full_ancestor), but re-ticking that SAME child
        back to full again never restored the parent to full, only
        clearing the whole branch down to nothing did. That's because
        _exclude_from_full_ancestor's own 'explode' leaves every
        OTHER sibling individually checked with no record that they
        collectively still add up to 'the whole folder' — re-adding
        the one missing piece needs to actively notice that and
        collapse back, it doesn't happen for free. See
        _try_collapse_full_ancestors for the actual bubble-up check."""
        descendants = self._descendant_folders(path)
        self._checked_folders.update(descendants)
        # Skipped when no file is ticked on its own (nothing to discard):
        # for the root this loop visited all 830k IOS17 entries, ~0.25 s.
        self._drop_ticked_files_under(path)
        self._try_collapse_full_ancestors(path)

    def _drop_ticked_files_under(self, path: str) -> None:
        """Remove every individually ticked file under *path* from
        _checked_files (a full tick or untick of *path* covers them). Goes
        through the ticked files, never the folders' child lists: those
        loops looked at every file under the root, 8.2 s of frozen window
        on 2.19 million entries (2026-11-21)."""
        files = self._checked_files
        if not files:
            return
        if path == '':
            files.clear()
            return
        pre = path + '/'
        files.difference_update([f for f in files if f.startswith(pre)])

    def _try_collapse_full_ancestors(self, path: str) -> None:
        """The reverse of _exclude_from_full_ancestor's own 'explode':
        after *path* (a file or folder) just became fully selected,
        walk UP from its parent and, for each ancestor whose every
        direct child is now itself fully selected (a subfolder in
        _checked_folders, or a file in _checked_files), collapse that
        ancestor back into one compact _checked_folders entry — same
        representation _tick_folder_full itself would have produced
        directly — then keep bubbling to the NEXT ancestor up, since
        completing one level can in turn complete its own parent.
        Added 2026-10-02 to fix the exact gap described above; a no-op
        whenever some sibling is still missing, which is the ordinary
        case for every call site below.

        Direct FILE children are discarded from _checked_files once
        their folder collapses (redundant the instant the folder
        itself is the compact 'full' record — same convention
        _tick_folder_full already follows). A subfolder child is left
        exactly as it is in _checked_folders — every descendant folder
        of a full folder is always separately present there too, by
        this project's own standing convention, so there's nothing to
        remove for it."""
        current = path
        while True:
            parent = current.rsplit('/', 1)[0] if '/' in current else ''
            if not parent or parent not in self.folder_map:
                break
            if parent in self._checked_folders:
                break  # already compact-full; nothing left to bubble into
            children = self.folder_map.get(parent, [])
            if not children:
                break
            complete = True
            for c in children:
                if c in self.folder_map:
                    if c not in self._checked_folders:
                        complete = False
                        break
                elif c not in self._checked_files:
                    complete = False
                    break
            if not complete:
                break
            for c in children:
                if c not in self.folder_map:
                    self._checked_files.discard(c)
            self._checked_folders.add(parent)
            current = parent

    def _untick_folder_entirely(self, path: str) -> None:
        """path and every descendant folder come back out of
        _checked_folders; every direct file under path or any
        descendant comes back out of _checked_files too, so nothing is
        left half-selected underneath path itself. ALSO demotes any
        still-fully-checked ANCESTOR of path (see
        _exclude_from_full_ancestor) — added 2026-10-02, direct
        instruction: excluding path must correctly read as 'half' all
        the way up the tree, not leave an ancestor falsely showing full
        just because ITS OWN _checked_folders membership was never
        touched by this specific removal."""
        descendants = self._descendant_folders(path)
        self._checked_folders.difference_update(descendants)
        # Skipped when no file is ticked on its own (nothing to discard):
        # for the root this loop visited all 830k IOS17 entries, ~0.25 s.
        self._drop_ticked_files_under(path)
        self._exclude_from_full_ancestor(path)

    def _exclude_from_full_ancestor(self, target_path: str) -> None:
        """If some ANCESTOR of target_path is currently fully checked
        (_checked_folders), surgically demote it — and every
        intermediate folder between it and target_path's own parent —
        from a single compact 'full' entry into an expanded,
        per-child representation that excludes ONLY target_path,
        leaving every sibling (file or folder) exactly as selected as
        it was before. Added 2026-10-02, direct instruction: "if a file
        in one of the subfolder is deticked in the file browser view
        then all the folder is that br[a]nch going up the tree will be
        half ticked[;] this would also go if one of the folders [is
        deselected]." target_path itself may be a file (unticked via
        its own File Browser row) or a folder (unticked via its own
        checkbox while a PARENT is independently still full — e.g. a
        descendant folder individually clicked back to 'none' per
        _untick_folder_entirely above).

        A no-op when nothing above target_path is fully checked (the
        ordinary case — most exclusions happen with no full ancestor at
        all) and a no-op when target_path IS itself the fully-checked
        root being unticked directly (that's _untick_folder_entirely's
        own job, not this).

        Once this runs, _recompute_partial_folders' own pre-existing
        ancestor walk (unchanged) correctly renders every demoted
        folder as half — including, if the demoted root itself isn't
        independently checked by anything else, its OWN ancestors
        further up, with no extra code needed here: the walk already
        continues past a removed _checked_folders entry on its own."""
        parts = target_path.split('/')
        ancestors = []
        cur = ''
        for part in parts[:-1]:
            cur = f"{cur}/{part}" if cur else part
            ancestors.append(cur)
        # The TOPMOST (shallowest) checked ancestor, not the nearest —
        # a real bug found by direct testing before this shipped:
        # _tick_folder_full cascades EVERY descendant folder
        # individually into _checked_folders (not just the top node),
        # so target_path's immediate parent AND its grandparent (and so
        # on) can all independently be "full" members at once. Scanning
        # from the nearest ancestor and stopping at the first match
        # (the original draft) only ever demoted the immediate parent,
        # silently leaving a still-independently-full grandparent
        # behind — confirmed wrong against a real archive, where
        # excluding one file left the grandparent falsely showing FULL
        # instead of propagating half all the way up as the user
        # explicitly described.
        full_root = None
        for a in ancestors:
            if a in self._checked_folders:
                full_root = a
                break
        if full_root is None:
            return
        idx = ancestors.index(full_root)
        path_chain = ancestors[idx:] + [target_path]
        for i in range(len(path_chain) - 1):
            node = path_chain[i]
            next_node = path_chain[i + 1]
            self._checked_folders.discard(node)
            for child in self.folder_map.get(node, []):
                if child == next_node:
                    continue  # the branch being excluded INTO — handled by the next iteration (or omitted entirely, at the final step)
                if child in self.folder_map:
                    self._checked_folders.add(child)
                else:
                    self._checked_files.add(child)

    def _ancestor_checked_state(self, path: str) -> "Qt.CheckState":
        """Fallback for the File Browser table's own CheckStateRole
        rendering (FileTableModel._ancestor_check_fn) — called ONLY
        when *path* isn't directly in _checked_folders/_checked_files/
        _partial_folders, to check whether some ANCESTOR folder is
        fully checked, meaning path is covered IMPLICITLY even though
        it was never individually added anywhere. Added 2026-10-02,
        direct instruction: without this, browsing into a fully-ticked
        folder showed every one of its own files as Unchecked, even
        though they're genuinely part of the selection — leaving
        nothing visibly checked for the examiner to click in order to
        exclude one specifically (_exclude_from_full_ancestor)."""
        cur = path
        while '/' in cur:
            cur = cur.rsplit('/', 1)[0]
            if cur in self._checked_folders:
                return Qt.CheckState.Checked
        return Qt.CheckState.Unchecked

    def _deselect_path(self, path: str) -> bool:
        """Removes *path* (a file) from the tick-based selection
        however it's CURRENTLY represented — added 2026-10-03 for the
        Media Browser's "Not Relevant" button, direct follow-up: "can
        you also make it that they become not selected so in [e]ffect
        the selected files number decreases." A plain file can be
        selected two different ways at once (both harmless on their
        own, but both need handling here): a direct _checked_files
        entry (e.g. "Select Bookmarked Files"/"User Media" both add the
        literal file path there), or implicitly via some ANCESTOR
        folder being fully checked (_ancestor_checked_state) — the
        SAME two representations _on_file_row_check_toggled's own file-
        untick branch already has to handle. _exclude_from_full_ancestor
        is a no-op when no ancestor is fully checked, so calling it
        unconditionally alongside the discard is safe regardless of
        which representation (or neither) actually applies.

        Returns True only if *path* was genuinely selected by either
        representation before this call — callers use this to track
        exactly which paths in a batch actually need restoring on an
        Undo, rather than blindly re-adding every path regardless of
        whether it was ever selected to begin with."""
        was_selected = (path in self._checked_files
                        or self._ancestor_checked_state(path) == Qt.CheckState.Checked)
        self._checked_files.discard(path)
        self._exclude_from_full_ancestor(path)
        return was_selected

    def _advance_folder_tick_state(self, path: str) -> None:
        """The folder-checkbox tick cycle — added 2026-10-02, direct
        request: "when you click a folder... it half ticks and select[s]
        only the files of the folder[,] and if you click again it ticks
        all the folder and files." Shared by BOTH the tree's own
        checkbox (on_tree_item_changed) and the File Browser table's own
        checkbox column (_set_folder_checked_from_table), so clicking a
        folder behaves identically regardless of which surface it's
        clicked from — one authoritative place, never two copies that
        could drift.

        The 3-state cycle only applies when a folder has BOTH a direct
        file AND a subfolder of its own — that's the only shape where
        "half" (just my own files) and "full" (my own files PLUS every
        subfolder's content) are actually two different things:
            none -> half   _checked_files gains this folder's own DIRECT
                            file children ONLY (not subfolders, not a
                            deep recursive walk) — "select only the
                            files of the folder." The folder itself is
                            never added to _checked_folders at this
                            stage; _partial_folders' own pre-existing
                            ancestor walk (_recompute_partial_folders)
                            already renders it half-ticked purely from
                            having checked FILES as direct children, so
                            no new state/flag was needed for the visual.
            half -> full    _tick_folder_full — this folder AND every
                            descendant folder.
            full -> none    _untick_folder_entirely.

        Two real shapes collapse to a plain none<->full toggle instead,
        both found and fixed by direct testing, not just reasoned from
        the request's own literal wording:
        - A LEAF folder (only files, or empty — no _folder_has_subfolders)
          — direct follow-up instruction: "if a folder only has files
          then it can only be ticked and unticked from the folder
          tree and the half tick is only obtain[ed] by removing one of
          the files from the selection in the file browser." A
          half-tick only makes sense where there's a real distinction
          between "this folder's own files" and "...PLUS its
          subfolders" — a leaf folder has no such distinction. The ONLY
          way such a folder ever shows half is the DERIVED ancestor
          state produced by individually excluding one of its own
          files via the File Browser's own per-file checkbox
          (_on_file_row_check_toggled -> _exclude_from_full_ancestor).
        - A real, NOT originally anticipated gap found testing against
          the real archive: a folder that's a pure CONTAINER of
          subfolders (_folder_has_subfolders True, but
          _folder_has_direct_files False — e.g. a real app's bare
          data/ directory, every one of its own direct children itself
          a folder) has NOTHING for the 'half' step to tick at all —
          clicking it was a silent, total no-op, since _checked_files
          never gained anything and _partial_folders' own ancestor walk
          had nothing new to mark it half FROM, so a second click never
          reached 'full' either (the folder's own computed state never
          left 'none' to begin with). Same fix as the leaf case: skip
          straight to a plain none<->full toggle.

        Keys off the CURRENT state computed from _checked_folders/
        _partial_folders (both already up to date from before this
        call), never off whatever raw 2-state value Qt's own
        non-tristate checkbox delegate just set the clicked widget to —
        that native toggle only ever serves as "something happened,"
        then gets fully overridden once the caller re-syncs every
        visual from _refresh_file_checked_paths afterward."""
        if path in self._checked_folders:
            state = 'full'
        elif path in self._partial_folders:
            state = 'half'
        else:
            state = 'none'

        if not (self._folder_has_subfolders(path) and self._folder_has_direct_files(path)):
            if state == 'full':
                self._untick_folder_entirely(path)
            else:
                self._tick_folder_full(path)
            return

        if state == 'none':
            for child in self.folder_map.get(path, []):
                if child not in self.folder_map:
                    self._checked_files.add(child)
        elif state == 'half':
            self._tick_folder_full(path)
        else:  # 'full'
            self._untick_folder_entirely(path)

    def _deselect_all_files(self):
        """Untick all folders in the tree and clear the file browser."""
        self._user_media_tick_token = None     # User Media ticks on the way: dropped
        self._checked_folders.clear()
        self._checked_files.clear()
        self.tree_model.blockSignals(True)
        root = self.tree_model.invisibleRootItem()
        self._cascade_check(root, Qt.CheckState.Unchecked)
        self.tree_model.blockSignals(False)
        self.tree_view.viewport().update()
        self._view_is_recursive = False
        self._view_folder_recursive = False
        # Show the highlighted folder if one is selected, otherwise clear
        idx = self.tree_view.currentIndex()
        if idx.isValid():
            self.on_folder_selected(idx)
        else:
            self._set_file_model(FileTableModel(self.file_headers))
            self._update_filter_columns(self.file_headers)
            self._refresh_table_status()
        self._selected_only_scope = set()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    def _deferred_rebuild(self):
        self._rebuild_pending = False
        # Fires from on_tree_item_changed's scheduled callback, which
        # happens both for a genuine direct tree click AND for a File
        # Browser table click that got forwarded to the tree's own
        # item.setCheckState(...) (_set_folder_checked_from_table, when
        # the folder is already materialized there) — corrected
        # 2026-10-02, direct follow-up: the "don't yank the view away"
        # rule is about WHICH SURFACE triggered the click, not add vs.
        # remove direction. A genuine tree click (_tick_triggered_by_table
        # still False here) is allowed to jump the File Browser to the
        # aggregate "show what I just selected" view — the original,
        # explicitly wanted behaviour. A table-forwarded click must
        # never change what's currently displayed, so it's skipped (and
        # the flag consumed) instead. _refresh_file_checked_paths below
        # still keeps every checkbox correctly in sync either way.
        if self._tick_triggered_by_table:
            self._tick_triggered_by_table = False
        else:
            self._rebuild_file_view_from_checked()
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    def _compute_selected_only_scope(self) -> set:
        """The full 'Selected only' scope: every checked folder, plus the
        containing folder of every individually-ticked FILE (see
        _checked_files' own docstring) — added 2026-09-26 alongside the
        File Browser table's new far-left tickbox column."""
        # from the folders holding ticked files (FileSelection.parents), not
        # file by file: this ran on every tick (2026-12-05)
        return selection_state.scope_of(self._checked_folders, self._checked_files)

    def _refresh_file_checked_paths(self, mark_dirty: bool = True) -> None:
        """Push the current folder+file selection state into the File
        Browser table model's own checkbox rendering, AND refresh the
        tree's own tri-state ("half tick") checkboxes — added 2026-09-26
        (table push) / 2026-09-27 (tri-state), the one shared choke point
        every _checked_folders/_checked_files mutation already funnels
        through (a tree click, Deselect All, "User Media", or the
        table's own checkbox) so both stay correct regardless of which
        mechanism last changed the selection.

        mark_dirty=False is for the one caller that's REPLACING the
        whole selection from an already-saved source (a bookmark group
        click) — added 2026-10-01 for the Selected-Files/bookmark-group
        warning flow: every OTHER caller is an ordinary tick, which
        marks the live selection as not (yet) matching any saved group
        — see _selection_at_risk()."""
        if mark_dirty:
            self._selection_dirty = True
        prev_checked = self._prev_checked_folders_snapshot
        prev_partial = self._partial_folders
        self._recompute_partial_folders()
        changed = (prev_checked ^ self._checked_folders) | (prev_partial ^ self._partial_folders)
        self._prev_checked_folders_snapshot = set(self._checked_folders)
        if hasattr(self, 'file_model'):
            self.file_model.set_checked_paths(
                self._checked_folders | self._checked_files, self._partial_folders,
                self._ancestor_checked_state)
        self._refresh_tree_check_states(changed)
        self._refresh_selected_files_panel_label()
        self._refresh_active_bookmark_group_highlight()


    def _path_currently_selected(self, path: str) -> bool:
        """True when *path* (a file or folder ui_path) is currently part
        of the live tick-based selection — either directly (in
        _checked_folders/_checked_files) or implicitly, covered by some
        fully-ticked ANCESTOR folder (_ancestor_checked_state; see that
        method's own docstring — _exclude_from_full_ancestor already
        guarantees an individually-excluded file's ancestor chain is
        "exploded" down to exclude it specifically, so this never gives
        a false positive for a file the examiner deliberately unticked
        out of an otherwise-full folder)."""
        if path in self._checked_folders or path in self._checked_files:
            return True
        return self._ancestor_checked_state(path) == Qt.CheckState.Checked

    def _should_apply_selected_only_filter(self) -> bool:
        """True when a folder opened via the "Selected Only" tree should
        have its own FILE list narrowed to just the current selection —
        added 2026-10-08 for the "Only Show Selected" checkbox. Gated on
        self._selected_only_mode (which branch of the tree is currently
        VISIBLE), not on the clicked item's own ancestry — matches the
        "Recursive" checkbox's own scoping, and is correct for the same
        reason: _refresh_folder_view's plain (non-recursive) branch is
        shared by BOTH tree branches, so this must never apply while
        "/ [Full Filesystem]" is what's actually showing, regardless of
        the checkbox's own state."""
        return (self._selected_only_mode
                and getattr(self, '_selected_only_filter_chk', None) is not None
                and self._selected_only_filter_chk.isChecked())

    def _refresh_selected_files_panel_label(self) -> None:
        """Keeps the synthetic 'Selected Files' bookmark-panel row's own
        displayed count (and its "Deselect" button's enabled state) live
        as ticks change — added 2026-10-01, called from
        _refresh_file_checked_paths (the one shared choke point every
        tick already funnels through) rather than a full
        _refresh_bookmark_panel DB round-trip, which would be pure
        waste just to update one label's text.

        Counted in slices when any folder is ticked (_run_in_slices): after
        "Recursively Add All Files" on IOS17's root this count walked all
        830k entries on the GUI thread in one go (1.6 s of frozen window in
        the frozen exe); on _BG_POOL it slowed every tick step after it
        (_count_selected_files_steps). The label reads "counting…" until
        the result lands; a newer refresh stops an older one still
        running."""
        self._selection_count_seq = getattr(self, '_selection_count_seq', 0) + 1
        my_seq = self._selection_count_seq
        if not self._checked_folders:
            self._update_selected_files_row_display(len(self._checked_files))
            return
        folder_map = self.folder_map
        zip_names = self.zip_names
        resolve = self._adapter.resolve

        def _is_folder(p):   # _is_folder_path / _is_empty_folder_entry, inlined
            return p in folder_map or (resolve(p) + "/") in zip_names

        steps = _count_selected_files_steps(set(self._checked_folders),
                                            set(self._checked_files), folder_map, _is_folder)
        btn = getattr(self, '_selected_files_btn', None)
        if btn is not None:
            btn.setText("Selected Files  (counting…)")
        deselect_btn = getattr(self, '_selected_files_deselect_btn', None)
        if deselect_btn is not None:
            deselect_btn.setEnabled(True)   # a folder is ticked

        # In slices on the window thread, not on _BG_POOL: see
        # _count_selected_files_steps. A newer tick stops this one.
        alive = lambda: my_seq == self._selection_count_seq

        def guarded():
            try:
                return (yield from steps)
            except Exception:
                return None              # e.g. tree changed mid-walk

        def done(n):
            if n is None:
                n = self._current_selection_item_count()
            self._update_selected_files_row_display(n)
        _run_in_slices(guarded(), alive, done)

    def _update_selected_files_row_display(self, n_selected: int) -> None:
        """The one place that renders the 'Selected Files' row's own
        count button text and gates its 'Deselect' button — added
        2026-10-01 alongside that button, direct request: "can we have
        a button that sa[y]s deselect[ed] that if pressed will deselect
        the files and change the value to zero." Deselecting with
        nothing selected would be a no-op, so the button is disabled
        rather than left clickable for no reason. A no-op before the
        panel's own widgets exist yet (case not loaded, or mid-rebuild
        between _apply_bookmark_groups calls)."""
        btn = getattr(self, '_selected_files_btn', None)
        if btn is not None:
            btn.setText(f"Selected Files  ({n_selected:,})")
        deselect_btn = getattr(self, '_selected_files_deselect_btn', None)
        if deselect_btn is not None:
            deselect_btn.setEnabled(n_selected > 0)

    def _recompute_partial_folders(self) -> None:
        """Rebuilds self._partial_folders — every folder that ISN'T
        itself fully checked but has, at any depth, a checked descendant
        folder or an individually-ticked file underneath it. Added
        2026-09-27, direct request: "can we have half tick to show that
        something is tick[ed] in the below tree?"

        For each checked/ticked leaf, walks strictly upward from its own
        parent to the root ("", the whole-filesystem level), adding each
        ancestor — stopping early the moment an ancestor is ALREADY in
        _checked_folders, since that ancestor's own ancestors will be
        covered independently when the outer loop reaches IT as its own
        entry in _checked_folders. O(path depth) per leaf — cheap even
        for the "User Media" filter's own real 10,000+-file scale."""
        # Only the top ticked folders (every ticked folder under one of them
        # has the same folders above it: walking up from all 475,533 ticked
        # folders under the root took 1 s, 2026-11-21), and the folders
        # holding ticked files, not each file (12,893 User Media files each
        # walked took 0.2 s; FileSelection.parents, 2026-12-05). Each folder
        # is walked once.
        checked = self._checked_folders
        partial = selection_state.partial_folders_of(
            checked, self._checked_files, _top_scope_paths(checked))
        self._partial_folders = partial

    def _tree_check_state_for(self, path: str) -> "Qt.CheckState":
        """The correct tree checkbox state for *path* — Checked (in
        self._checked_folders), PartiallyChecked (in self._partial_folders
        — see _recompute_partial_folders), or Unchecked. The one shared
        rule every tree-item-creation site and _refresh_tree_check_states
        both use, so they can never silently compute this two different
        ways."""
        if path in self._checked_folders:
            return Qt.CheckState.Checked
        if path in self._partial_folders:
            return Qt.CheckState.PartiallyChecked
        return Qt.CheckState.Unchecked

    def _refresh_tree_check_states(self, paths) -> None:
        """Re-applies the correct Checked/PartiallyChecked/Unchecked
        state to every ALREADY-MATERIALIZED tree item (checked in BOTH
        "/ [Full Filesystem]" and "Selected Only" — the same logical
        folder can have a separate item in each) for each path in
        *paths* — added 2026-09-27 alongside tri-state support. Never
        triggers lazy loading (_find_tree_item only reads what's already
        there) — a folder not yet materialized simply gets the correct
        state at creation time instead, via _tree_check_state_for's other
        callers. A resulting Checked/PartiallyChecked->Unchecked (etc.)
        transition on an item that was never itself in _checked_folders
        still fires on_tree_item_changed, which harmlessly no-ops for it
        (its own `_checked_folders.discard(path)` on a path that's
        already absent) — cheap and safe, not worth adding blockSignals
        complexity to avoid.

        Many paths (ticking the root: every folder, 179,351 on IOS17) are
        matched in one walk over the items the tree has actually loaded,
        instead of one walk from the root per path and root (1.9 s of
        frozen window there). Same items, same states."""
        if len(paths) > 64:
            wanted = paths if isinstance(paths, (set, frozenset)) else set(paths)
            for root in (self._fs_root_item, self._selected_root_item):
                if root is None:
                    continue
                stack = [root]
                while stack:
                    item = stack.pop()
                    p = item.data(Qt.ItemDataRole.UserRole)
                    if p in wanted and item.isCheckable():
                        item.setCheckState(self._tree_check_state_for(p))
                    stack.extend(item.child(r) for r in range(item.rowCount()))
            return
        for p in paths:
            state = self._tree_check_state_for(p)
            for root in (self._fs_root_item, self._selected_root_item):
                if root is None:
                    continue
                item = self._find_tree_item(p, root_item=root)
                if item is not None and item.isCheckable():
                    item.setCheckState(state)

    def _set_folder_checked_from_table(self, path: str, checked: bool) -> None:
        """Tick/untick a FOLDER row's checkbox from the File Browser
        table's own far-left tickbox column — added 2026-09-26, wired
        into the same 2/3-click cycle as the tree 2026-10-02 (see
        _advance_folder_tick_state's own docstring for the full
        none->half->full->none design).

        *checked* is only ever used as a "something happened" signal,
        same reasoning as on_tree_item_changed's own guard — the REAL
        next state is always recomputed from _checked_folders/
        _partial_folders, never trusted from this raw bool (Qt's own
        non-tristate table checkbox delegate only ever reports a binary
        Checked/Unchecked click outcome, which can't by itself express
        "go to half" — only the authoritative cycle logic can).

        Reuses the tree's own checkbox machinery when the folder is
        already materialized there (so the tree's visual state and
        "Selected only" scope sync happen exactly as an ordinary tree
        click would — setting ANY binary state here reliably disagrees
        with whatever _tree_check_state_for currently reports, which is
        all on_tree_item_changed's own guard needs to pick it up and
        run the real cycle), falling back to the same lazy-materializing
        walk _tick_single_path already uses for a folder not yet
        expanded/visible in the tree.

        Either way, this is a FILE BROWSER TABLE click — corrected
        2026-10-02, direct follow-up: a click originating here must
        NEVER change what's currently displayed in the File Browser,
        regardless of whether it's ticking or unticking (the earlier,
        direction-only version of this rule is wrong — see
        _deferred_rebuild's own docstring for the surface-based
        correction). self._tick_triggered_by_table, set right before
        forwarding to the tree, tells _deferred_rebuild to skip its own
        rebuild for the materialized-item branch below; the fallback
        branch never calls _rebuild_file_view_from_checked() at all,
        since it bypasses on_tree_item_changed/_deferred_rebuild
        entirely and is unambiguously table-sourced either way."""
        item = self._find_tree_item(path)
        if item is not None and item.isCheckable():
            self._tick_triggered_by_table = True
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            return  # on_tree_item_changed -> _deferred_rebuild does the rest
        self._advance_folder_tick_state(path)
        self._tick_single_path(path)
        self.tree_view.viewport().update()
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    def _on_file_row_check_toggled(self, ui_path: str, is_folder: bool, checked: bool) -> None:
        """FileTableModel.check_toggled's one connected slot (see
        _set_file_model) — added 2026-09-26. A FOLDER row's tick reuses
        the existing tree-checkbox mechanism (_checked_folders, the same
        as ticking it in the tree); a FILE row's tick is tracked
        separately (_checked_files) and only ever feeds "Selected only"
        tree scope, mirroring "Select Bookmarked Files" but for an ad hoc
        pick instead of a saved bookmark.

        Unticking a file that ISN'T directly in _checked_files (it only
        reads as checked because some ANCESTOR folder is fully ticked —
        e.g. browsing into a folder that was promoted to 'full' via the
        tree) now surgically excludes just this one file via
        _exclude_from_full_ancestor — added 2026-10-02, direct
        instruction: "if a file in one of the subfolder is deticked in
        the file browser view then all the folder[s] in that branch
        going up the tree will be half ticked." A plain discard() would
        silently no-op here (the file was never an individual member to
        begin with), leaving the file looking checked forever with no
        way to exclude it specifically.

        Re-ticking a file tries to collapse its ancestors back to
        'full' (_try_collapse_full_ancestors) — added 2026-10-02, the
        other half of the same bug report: a file excluded from a
        fully-checked folder correctly demoted it to half, but
        re-ticking that exact file back never restored the folder to
        full on its own; see that method's own docstring."""
        if is_folder:
            self._set_folder_checked_from_table(ui_path, checked)
            return
        if checked:
            self._checked_files.add(ui_path)
            self._try_collapse_full_ancestors(ui_path)
        elif ui_path in self._checked_files:
            self._checked_files.discard(ui_path)
        else:
            self._exclude_from_full_ancestor(ui_path)
        self._selected_only_scope = self._compute_selected_only_scope()
        self._sync_selected_only_after_scope_change()
        self._refresh_file_checked_paths()

    # ── "Selected only" tree — dual-root, instant-switch design ─────────── #
    # Added 2026-09-26, direct request: "i rec[u]rsively look at one folder
    # and then another but forget to de[s]elect the previous one and then i
    # do not rea[l]ise i am looking at both[,] this is [especially] a
    # problem when looking at the gallery. how about an option to show
    # only the folder tree that you have got file[s] selected to show in
    # the viewer?"
    #
    # REDESIGNED the same day, direct follow-up, after the first version
    # (which filtered/rebuilt the real "/ [Full Filesystem]" tree itself on
    # every toggle via reload_tree_entirely) turned out to have a real,
    # noticeable delay: "there is a pregnant pause as the filter happens[.]
    # can we instead have two list[s] and as the files are s[e]lected they
    # are added to the other list and therefore it is just a qu[i]ck
    # switch? maybe there is a common root and when the file[s] are
    # s[e]lected from the main full filesystem[,] then in the selected
    # file[s] root they are copied there and... [switching] is [just]
    # hiding and showing that branch of the tree?" — exactly what's built
    # below. The real cost in the first version was walking down to each
    # scope path through the SAME lazy population every ordinary folder
    # expand uses — synchronously checking and rejecting every OTHER
    # sibling at each ancestor level (a real folder can have thousands of
    # children — iOS's mobile/Containers/Data/Application/ especially) —
    # repeated once per scope path with no event-loop yield in between,
    # AND destroying/losing whatever the examiner had already expanded in
    # the real tree on every single toggle.
    #
    # Now: "/ [Full Filesystem]" (self._fs_root_item) and "Selected Only"
    # (self._selected_root_item) are TWO permanent, always-present
    # top-level items built once by reload_tree_entirely — the real tree
    # is NEVER rebuilt or filtered by this feature at all any more, so its
    # own expansion state survives every toggle untouched. "Selected Only"
    # is rebuilt (cheaply — see _rebuild_selected_only_children) only when
    # the SCOPE itself changes; switching which one is visible
    # (_apply_selected_only_visibility) is a plain QTreeView.setRowHidden
    # flip — no rebuild, no walk, no per-candidate filtering, genuinely
    # instant regardless of overall archive size.

    def _on_selected_only_toggled(self, checked: bool) -> None:
        """The manual checkbox — always available, at any time, per direct
        request ('the user can switch at any time'), overriding whatever
        the automatic Gallery/File-Browser tab-switch behavior last set."""
        self._apply_selected_only(checked)

    def _on_selected_only_recursive_toggled(self, checked: bool) -> None:
        """Re-renders the currently selected tree folder (if any) so the
        "Recursive" checkbox's effect is visible immediately, rather than
        only on the NEXT folder click — added 2026-10-03. Only re-triggers
        for a real folder selection, never for a placeholder/synthetic
        root marker — on_folder_selected itself decides whether the new
        state actually changes anything (it only matters within "Selected
        Only", regardless of which branch happens to be visible right
        now)."""
        idx = self.tree_view.currentIndex()
        if not idx.isValid():
            return
        item = self.tree_model.itemFromIndex(idx)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is None or data in (_TREE_PLACEHOLDER, _SELECTED_ROOT_MARKER):
            return
        self.on_folder_selected(idx)

    def _on_selected_only_filter_toggled(self, checked: bool) -> None:
        """Re-renders the currently selected tree folder so "Only Show
        Selected"'s effect is visible immediately — identical pattern to
        _on_selected_only_recursive_toggled just above (added alongside
        it, same reasoning: only matters within "Selected Only", so a
        no-op for a placeholder/root-marker selection is correct here
        too)."""
        idx = self.tree_view.currentIndex()
        if not idx.isValid():
            return
        item = self.tree_model.itemFromIndex(idx)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is None or data in (_TREE_PLACEHOLDER, _SELECTED_ROOT_MARKER):
            return
        self.on_folder_selected(idx)

    def _sync_selected_only_after_scope_change(self) -> None:
        """Call right after self._selected_only_scope has just been
        updated (a checkbox ticked/unticked, or Deselect All) — rebuilds
        the (cheap, small) 'Selected Only' tree to match, regardless of
        whether it's currently the visible one, then keeps the mode
        itself honest:
          - turns it OFF automatically the moment the scope becomes empty
            (an empty 'Selected only' view is never useful — nothing left
            to disambiguate);
          - turns it ON automatically while the Media Browser tab is
            already active and the scope just became non-empty — the
            same 'switches to this view automatically' behavior
            _on_center_tab_changed applies on an actual tab switch, here
            covering ticking the FIRST checkbox while already sitting on
            that tab;
          - otherwise leaves the mode as it currently is (just refreshed,
            if it's already on — a plain instant visibility flip either
            way, never a rebuild of the real tree).

        The rebuild itself waits until the branch is shown: while it's
        hidden it's only marked stale, and _apply_selected_only rebuilds
        it before showing it (0.17 s of every root tick on IOS17 went on
        rebuilding a branch nobody was looking at)."""
        if self._selected_only_mode:
            self._rebuild_selected_only_children()
        else:
            self._selected_only_tree_stale = True
        if not self._selected_only_scope:
            if self._selected_only_mode:
                self._apply_selected_only(False)
            return
        if self.center_tabs.currentIndex() == 1 or self._selected_only_mode:
            self._apply_selected_only(True)

    def _selected_only_landmark_sets(self) -> tuple[set[str], set[str]]:
        """Return (container_paths, media_only_paths) — the two landmark
        sets _rebuild_selected_only_children's own auto-expand loop stops
        at, added 2026-10-03, direct request: "by default the tree is
        fold[ed] to the level of the application [string] and the media
        folders so it is easy to navigate the selected files" — i.e. an
        ancestor chain built for a deeply-nested selected file should
        auto-open only down to a meaningful landmark (the app-identifying
        folder, or a recognized media folder), not the full staircase
        down to the file's own parent.

        Both reuse EXISTING canonical location lists rather than a third,
        possibly-drifting copy of these same paths: container_paths is
        exactly FfsAdapter.container_parents() (Data/Application,
        Data/PluginKitPlugin, Shared/AppGroup on iOS; data/data on
        Android) — cur_path one level below one of these IS the app-
        identifying (GUID/bundle-id, or Android package name) folder.
        media_only_paths is FfsAdapter.media_folders() (the scan rules'
        "media_folder" rows: DCIM/PhotoData on iOS, data/media on Android;
        the User Media folder list until it became every scan folder,
        2026-12-12) — cur_path EQUAL to one of these IS the landmark
        itself, not one level below it."""
        container_paths = set(
            self._adapter.container_parents(self.folder_map)) if self._adapter else set()
        media_only_paths = ({p.rstrip('/') for p in self._adapter.media_folders()}
                            - container_paths) if self._adapter else set()
        return container_paths, media_only_paths

    def _rebuild_selected_only_children(self, then=None) -> None:
        """Rebuilds the 'Selected Only' root's own children directly from
        self._selected_only_scope's own path COMPONENTS — never
        enumerates folder_map's other children at ancestor levels (see
        this section's own header comment for the real, measured cost
        that avoids). Cost is proportional only to the scope's own total
        path depth, never overall archive size. Called whenever the
        scope changes, regardless of whether 'Selected Only' is currently
        the visible root, so it's always ready the instant the mode is
        switched on — never touches or rebuilds "/ [Full Filesystem]" at
        all.

        Each ancestor segment on the way to a scope folder gets an item
        whose children are only the ones continuing toward scope folders,
        never its unrelated real siblings (that would defeat the whole
        point of this view). Since 2026-12-05 those items are created only
        where the branch is shown open; a collapsed one holds a placeholder
        that _selected_chain_expand replaces with its chain children (never
        the real folder's), so the cost is what is shown, not the scope. The
        scope folder itself DOES get a real, ordinary lazy-placeholder,
        so its own actual subtree stays fully browsable — matching
        _rebuild_file_view_from_checked's own recursive aggregation. A
        scope folder that happens to be an ANCESTOR of another (rare —
        both explicitly checked independently, checking doesn't cascade
        to descendants by default) gets the real placeholder instead of a
        synthetic child for the deeper one, since it's already reachable
        by ordinary expansion once that placeholder is opened.

        Auto-expansion itself stops at a landmark level (see
        _selected_only_landmark_sets) — every item down to and including
        the scope folder is still reachable (made on opening, or by
        _selected_chain_item for navigation), only whether each one starts
        OPEN is affected. past_landmark tracks
        every path at or below a landmark, independent of creation order
        or whether a given ancestor item was shared with an earlier scope
        path in this same pass (an already-created item still needs its
        own landmark check — it just skips the create step).

        Preserves expand state and the tree's own current selection
        across the rebuild — added 2026-10-05, direct report: every
        tick/untick ANYWHERE in the tree rebuilds this WHOLE branch
        (root.removeRows destroys every existing item), which previously
        reset every ancestor segment back to its bare landmark-folding
        default — discarding any manual expansion the examiner had done
        beyond it, even for a folder completely unrelated to whatever
        was just (un)ticked, and leaving the tree's own selection
        highlight on a now-destroyed item with nothing visibly selected.
        Two fixes, both scoped to the SYNTHETIC ancestor-chain items this
        method itself builds (self._sel_items) — never the real
        content lazily loaded under an already-expanded scope-folder
        leaf, which this same `removeRows` also wipes: restoring THAT
        would mean re-triggering an arbitrarily deep async re-population,
        a materially bigger feature than what was reported. A real,
        already-ticked-but-currently-browsed-deeper folder degrades
        gracefully anyway — the walk below naturally redirects back to
        that scope folder's own top level (still real, still ticked),
        which the examiner can simply re-expand, rather than anything
        crashing or silently vanishing.
        (1) previously_expanded, captured from the OLD tree before it's
        destroyed, re-opens every ancestor item that was manually
        expanded, on top of (never instead of) the landmark-folding
        defaults — except a full_expand leaf, which must never be
        force-expanded here regardless of its prior state (see that
        set's own crash-risk comment below — expanding it schedules an
        async job that can't survive a second rebuild landing before it
        finishes).
        (2) if the tree's own current selection was somewhere under this
        branch, it's restored by path after rebuilding; if that exact
        path no longer exists (it — or an ancestor of it — was the thing
        just removed from scope), walks up to the nearest surviving
        ancestor and navigates there (on_folder_selected), so the
        examiner lands one level up rather than on a stale, orphaned
        view. Never redirects to the synthetic root itself (not a real,
        navigable folder) — if not even the top-level single-segment
        ancestor survives, nothing further happens here; the caller's
        own existing empty-scope handling (turning "Selected only" off)
        takes over in that case."""
        self._selected_only_tree_stale = False
        root = self._selected_root_item
        if then is not None:
            self._sel_plan_then = getattr(self, '_sel_plan_then', []) + [then]
        if root is None:
            self._selected_only_run_then()
            return
        container_paths, media_only_paths = self._selected_only_landmark_sets()
        # The plan (which chain items exist, which scope folders get a real
        # placeholder, what is past a landmark) is worked out off the window
        # (_selected_only_plan): it covers every scope folder, ~100,000 on a
        # phone with 300,000 pictures (1.07 s of frozen window, 2026-12-05).
        # Items are made on the window when it lands, only where the branch
        # is shown open; *then* runs after (e.g. carrying the selection
        # over). Only the newest request lands.
        self._sel_plan_pending = True

        def failed(msg):
            self._sel_plan_pending = False
            startup_log.message('error', f"Selected Only tree could not be built: {msg}")
            self._selected_only_run_then()
        off_window.run('selected only tree', _selected_only_plan, self._selected_only_scope,
                       self.folder_map, container_paths, media_only_paths,
                       done=self._selected_only_apply, failed=failed,
                       still_valid=lambda: self._selected_root_item is root)

    def _selected_only_run_then(self) -> None:
        thens, self._sel_plan_then = getattr(self, '_sel_plan_then', []), []
        for fn in thens:
            fn()

    def _selected_only_apply(self, plan) -> None:
        """Build the "Selected Only" branch from its plan (_selected_only_plan,
        made off the window): see _rebuild_selected_only_children."""
        self._sel_plan_pending = False
        root = self._selected_root_item
        top, chain, full_expand, past_landmark = plan

        # Capture "before" state — the old tree is about to be destroyed.
        previously_expanded: set[str] = set()
        _stack = [root]
        while _stack:
            _item = _stack.pop()
            if _item is not root:
                _p = _item.data(Qt.ItemDataRole.UserRole)
                if (_p and _p != _TREE_PLACEHOLDER
                        and self.tree_view.isExpanded(self.tree_model.indexFromItem(_item))):
                    previously_expanded.add(_p)
            for _row in range(_item.rowCount()):
                _stack.append(_item.child(_row))

        current_path = None
        _cur_idx = self.tree_view.currentIndex()
        if _cur_idx.isValid():
            _cur_item = self.tree_model.itemFromIndex(_cur_idx)
            if _cur_item is not None and self._tree_item_root_is_selected_only(_cur_item):
                _data = _cur_item.data(Qt.ItemDataRole.UserRole)
                if _data and _data != _TREE_PLACEHOLDER:
                    current_path = _data

        self._sel_chain = chain
        self._sel_full_expand = full_expand
        self._sel_items = {'': root}
        to_expand: list = []

        def opens(path: str) -> bool:
            # full_expand leaves are never opened here (see below)
            return path in chain and (path not in past_landmark
                                      or path in previously_expanded)

        self.tree_model.blockSignals(True)
        try:
            root.removeRows(0, root.rowCount())
            if top == ['']:
                # The root itself is ticked: show its real top-level
                # folders under "Selected Only", each loading on expand
                # like the full tree. A placeholder here would hang off
                # the "Selected Only" header itself, whose UserRole is
                # _SELECTED_ROOT_MARKER, not a folder, so expanding it
                # found no children: the branch showed one blank row.
                pending_root_job = self._tree_pending_jobs.get('')
                self._populate_tree_children_batched(root, '', synchronous=True)
                if pending_root_job is not None:
                    # The full tree's own '' job, if one was mid-flight.
                    self._tree_pending_jobs.setdefault('', pending_root_job)
                # Known to the selection restore below, and left
                # collapsed (they load on expand, like the full tree).
                for _r in range(root.rowCount()):
                    _top = root.child(_r)
                    _top_path = _top.data(Qt.ItemDataRole.UserRole)
                    if _top_path:
                        self._sel_items[_top_path] = _top
                        full_expand.add(_top_path)
            else:
                stack = ['']
                while stack:
                    path = stack.pop()
                    for child_path, child in self._selected_chain_make_children(
                            self._sel_items[path], path, opens):
                        if opens(child_path):
                            to_expand.append(child)
                            stack.append(child_path)
        finally:
            self.tree_model.blockSignals(False)
        # A real, confirmed Qt quirk, found 2026-10-05 while testing expand-
        # state restoration specifically against a SECOND (or later) call to
        # this method in the same session — not something the original
        # landmark-folding feature's own first-build-only testing had ever
        # exercised: blockSignals above suppresses the rowsRemoved/
        # rowsInserted notifications QTreeView normally relies on to keep
        # its own internal layout/geometry cache in sync, so after a
        # destroy-and-rebuild, every expand() call below silently fails to
        # register (isExpanded() immediately reads back False) until the
        # view is told to recompute its layout. doItemsLayout() forces
        # exactly that, confirmed directly to fix it — without this call,
        # isExpanded() comes back False for 'data' then 'data/data' then
        # the landmark item (data/data/ch.protonmail.android) in a real
        # second-rebuild test; with it, all three correctly stick.
        self.tree_view.doItemsLayout()
        self.tree_view.expand(self.tree_model.indexFromItem(root))
        # Only chain items are opened here, never a scope folder's own leaf
        # item (full_expand): it carries a REAL, ordinary lazy placeholder,
        # and expanding it here would fire Qt's own `expanded` signal
        # straight into _on_tree_item_expanded, which schedules an ASYNC
        # _populate_tree_children_batched call for THIS item. A real,
        # confirmed crash risk: if the scope changes again (a further
        # checkbox click) before that async job runs, this whole 'Selected
        # Only' subtree gets torn down by this same method's own
        # root.removeRows() above, and the stale job then tries to append a
        # row to an already-deleted QStandardItem ("Internal C++ object
        # (QStandardItem) already deleted", reproduced before that fix).
        # Left collapsed instead — expanding it later by an ordinary user
        # click is completely safe. Deliberately unconditional — NEVER
        # force-expanded here even if it was previously_expanded. An item
        # at or below the app-id/media-folder landmark (past_landmark,
        # 2026-10-03) is left collapsed too, unless the examiner had opened
        # it before (previously_expanded, 2026-10-05).
        for item in to_expand:
            self.tree_view.expand(self.tree_model.indexFromItem(item))

        # Restore or redirect the tree's own current selection — see
        # this method's own docstring, point (2).
        if current_path is not None:
            _item = self._selected_chain_item(current_path)
            if _item is not None:
                self.tree_view.setCurrentIndex(self.tree_model.indexFromItem(_item))
            else:
                _parts = [p for p in current_path.split('/') if p]
                while len(_parts) > 1:
                    _parts.pop()
                    _ancestor_item = self._selected_chain_item('/'.join(_parts))
                    if _ancestor_item is not None:
                        _idx = self.tree_model.indexFromItem(_ancestor_item)
                        self.tree_view.setCurrentIndex(_idx)
                        self.on_folder_selected(_idx)
                        break
        self._selected_only_run_then()

    def _selected_chain_make_children(self, item, path: str, opens=None) -> list:
        """Create *item*'s chain children in the "Selected Only" branch (from
        the plan _rebuild_selected_only_children made): [(path, item)]. A
        child that is a scope folder with subfolders gets the real lazy
        placeholder (its own subtree is browsable); a chain child gets a
        placeholder for its own chain children unless *opens* says it is
        built open now (the caller then builds it)."""
        made = []
        chain, full_expand = self._sel_chain, self._sel_full_expand
        for child_path in chain.get(path, ()):
            child = QStandardItem(self._tree_label(child_path))
            child.setData(child_path, Qt.ItemDataRole.UserRole)
            child.setEditable(False)
            if child_path in self.folder_map:
                child.setCheckable(True)
                child.setCheckState(self._tree_check_state_for(child_path))
                self._research_tree_style(child, child_path)
            if child_path in full_expand or (
                    child_path in chain and not (opens and opens(child_path))):
                placeholder = QStandardItem()
                placeholder.setData(_TREE_PLACEHOLDER, Qt.ItemDataRole.UserRole)
                placeholder.setEditable(False)
                child.appendRow(placeholder)
            item.appendRow(child)
            self._sel_items[child_path] = child
            made.append((child_path, child))
        return made

    def _selected_chain_expand(self, item) -> bool:
        """If *item* is a collapsed chain item of the current "Selected
        Only" branch holding only its placeholder, replace that with its
        chain children (never the real folder's other children) and return
        True; False for any other item (the caller loads real children)."""
        path = item.data(Qt.ItemDataRole.UserRole)
        if (not isinstance(path, str) or path not in getattr(self, '_sel_chain', {})
                or self._sel_items.get(path) is not item):
            return False
        if item.rowCount() == 1 and item.child(0).data(Qt.ItemDataRole.UserRole) == _TREE_PLACEHOLDER:
            item.removeRow(0)
            self._selected_chain_make_children(item, path)
        return True

    def _selected_chain_item(self, path: str):
        """The "Selected Only" item for *path*, creating the collapsed chain
        items on the way to it if needed (not expanded); None if *path* is
        not in the branch."""
        items = getattr(self, '_sel_items', {})
        if path in items:
            return items[path]
        parts = [p for p in path.split('/') if p]
        cur = ''
        for part in parts:
            parent = cur
            cur = f"{cur}/{part}" if cur else part
            if cur not in items:
                parent_item = items.get(parent)
                if parent_item is None or not self._selected_chain_expand(parent_item):
                    return None
                if cur not in items:
                    return None
        return items.get(path)

    def _apply_selected_only_visibility(self) -> None:
        """Instantly switches which of the two top-level tree roots is
        shown — via QTreeView.setRowHidden, never a rebuild of either
        one. Both rows always exist in the model once an archive is
        loaded (see reload_tree_entirely/_rebuild_selected_only_children)
        — this only ever changes which is VISIBLE."""
        if self._fs_root_item is None or self._selected_root_item is None:
            return
        self.tree_view.setRowHidden(self._fs_root_item.row(), QModelIndex(),
                                    self._selected_only_mode)
        self.tree_view.setRowHidden(self._selected_root_item.row(), QModelIndex(),
                                    not self._selected_only_mode)

    def _apply_selected_only(self, enabled: bool) -> None:
        """Flips 'Selected only' mode and instantly swaps which tree root
        is visible — the one place every trigger (the manual checkbox,
        automatic tab-switch behavior, and scope changes while already
        on) funnels through, so the checkbox's own visual state and
        what's actually shown can never drift apart.

        Carries the currently-selected item across every REAL transition
        — see _carry_over_tree_selection's own docstring for the exact
        "same path if it exists there, else nothing" rule. Not a
        transition (enabled already matches the current mode, e.g.
        _sync_selected_only_after_scope_change's own "just refresh"
        calls) skips this entirely, so a redundant call never disturbs
        whatever's already correctly selected."""
        transitioning = enabled != self._selected_only_mode
        if transitioning:
            self._save_tree_selection_for_carryover()
        self._selected_only_mode = enabled
        self._selected_only_chk.blockSignals(True)
        self._selected_only_chk.setChecked(enabled)
        self._selected_only_chk.blockSignals(False)
        self._apply_selected_only_visibility()
        carry = (lambda: self._carry_over_tree_selection(enabled)) if transitioning else None
        if enabled and getattr(self, '_selected_only_tree_stale', False):
            # Deferred by _sync_selected_only_after_scope_change while hidden;
            # built now (off the window), the selection carried over once
            # it is in.
            self._rebuild_selected_only_children(then=carry)
        elif carry is not None:
            if enabled and getattr(self, '_sel_plan_pending', False):
                self._sel_plan_then = getattr(self, '_sel_plan_then', []) + [carry]
            else:
                carry()

    def _save_tree_selection_for_carryover(self) -> None:
        """Records whichever real folder path is currently selected (if
        any — filtering out the placeholder/root-marker sentinels), right
        BEFORE a real 'Selected only' transition — the first half of the
        carry-over rule described in _carry_over_tree_selection's own
        docstring. Originally (2026-09-26) a single shared "what was just
        selected" value, deliberately simplifying away an earlier same-
        day per-branch-memory design — also ALSO records it into
        self._tree_last_selected_path_by_branch, keyed by
        self._selected_only_mode's CURRENT value (the branch being left,
        since this runs before that flag flips) — re-added 2026-10-09,
        direct request, as a fallback for when a straight carry-over
        isn't possible: "if no folder was selected in the other view or
        that folder does not exist in the folder you are going to[,] it
        will go back to the previously selected folder." Both values
        updated together from the exact same read, so they can never
        drift apart."""
        idx = self.tree_view.currentIndex()
        path = None
        if idx.isValid():
            item = self.tree_model.itemFromIndex(idx)
            if item is not None:
                data = item.data(Qt.ItemDataRole.UserRole)
                if data is not None and data not in (_TREE_PLACEHOLDER, _SELECTED_ROOT_MARKER):
                    path = data
        self._tree_last_selected_path = path
        if path is not None:
            self._tree_last_selected_path_by_branch[self._selected_only_mode] = path

    def _carry_over_tree_selection(self, now_selected_only: bool) -> None:
        """Called right after the OTHER branch becomes visible. Tries, in
        order:
          1. The SAME path that was selected just before the switch
             (self._tree_last_selected_path), if it exists in the branch
             now shown — e.g. switching into 'Selected only' with a
             folder that's genuinely still part of the current scope.
          2. Failing that (nothing was selected before the switch, or
             that exact path isn't part of this branch), THIS branch's
             own independently-remembered last selection
             (self._tree_last_selected_path_by_branch), if it's still
             valid — added 2026-10-09, direct request, so switching back
             to a branch lands where the examiner last actually was in
             IT specifically, rather than always landing on nothing just
             because the carry-over candidate didn't apply here.
          3. Selects NOTHING — the original rule's own final fallback,
             unchanged.
        Deliberately does NOT call on_folder_selected/navigate_tree_to_
        path's own tail: this only restores the TREE's own selection, it
        never re-triggers a file-table reload — self._view_path (and
        what the File Browser actually shows) was never changed by this
        toggle in the first place."""
        root_item = self._selected_root_item if now_selected_only else None

        def _try_select(path: str | None) -> bool:
            if not path:
                return False
            item = self._expand_walk_to_path(path, root_item=root_item)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == path:
                idx = self.tree_model.indexFromItem(item)
                # setCurrentIndex alone drives scrolling — see
                # _on_tree_current_changed.
                self.tree_view.setCurrentIndex(idx)
                self._tree_last_selected_path_by_branch[now_selected_only] = path
                return True
            return False

        if _try_select(self._tree_last_selected_path):
            return
        if _try_select(self._tree_last_selected_path_by_branch.get(now_selected_only)):
            return
        self.tree_view.setCurrentIndex(QModelIndex())

    def _set_branch_checked(self, index, checked: bool):
        """Tick/untick a folder and all its descendants.

        _checked_folders (the source of truth) is updated from folder_map
        directly; only already-loaded tree items get their visual state set.
        Lazily-loaded children pick their state up from the set when populated
        — the tree is never force-materialised (which used to create ~100k
        QStandardItems and freeze the UI on large archives).
        """
        item = self.tree_model.itemFromIndex(index)
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path is None:
            return
        # This is a TREE action (right-click context menu), so
        # _deferred_rebuild (scheduled a few lines below) is always
        # allowed to update the File Browser view afterward, same as an
        # ordinary tree checkbox click — no _tick_triggered_by_table
        # flag needed here; that flag only ever matters for a click
        # originating from the File Browser table's own tickbox column.
        descendants = self._descendant_folders(path)
        if checked:
            self._checked_folders.update(descendants)
            state = Qt.CheckState.Checked
            # Re-ticking a branch that was previously excluded from a
            # still-fully-checked ancestor must be able to collapse
            # that ancestor back to full too — added 2026-10-02, same
            # bug/fix as _tick_folder_full's own identical call.
            self._try_collapse_full_ancestors(path)
        else:
            self._checked_folders.difference_update(descendants)
            state = Qt.CheckState.Unchecked
        # Clear any stray shallow-tick files under this branch either
        # way — added 2026-10-02 alongside the folder-checkbox 2/3-click
        # cycle (_advance_folder_tick_state), whose own half-tick step
        # populates _checked_files with a folder's own direct files;
        # without this, this action could leave orphaned _checked_files
        # entries now redundant with (tick) or inconsistent with
        # (untick) the branch's own new _checked_folders membership.
        # Skipped when no file is ticked on its own (nothing to discard):
        # for the root this loop visited all 830k IOS17 entries, ~0.25 s.
        self._drop_ticked_files_under(path)
        if not checked:
            # Demote a still-fully-checked ANCESTOR of path too, if any
            # — added 2026-10-02, same reasoning as
            # _untick_folder_entirely: excluding this whole branch must
            # correctly read as half all the way up the tree, not leave
            # a parent falsely showing full.
            self._exclude_from_full_ancestor(path)
        self.tree_model.blockSignals(True)
        if item.isCheckable():
            item.setCheckState(state)
        self._cascade_check(item, state)   # loaded descendants only
        self.tree_model.blockSignals(False)
        self.tree_view.viewport().update()
        if not self._rebuild_pending:
            self._rebuild_pending = True
            QTimer.singleShot(0, self._deferred_rebuild)

    def _recursive_tick_folder(self, index):
        self._set_branch_checked(index, True)

    def _recursive_untick_folder(self, index):
        self._set_branch_checked(index, False)

    def _branch_has_checked(self, path: str) -> bool:
        """True when *path* or any folder beneath it is ticked."""
        if not self._checked_folders:
            return False
        if not path:
            return True   # root — any ticked folder is beneath it
        prefix = path + '/'
        return (path in self._checked_folders
                or any(p.startswith(prefix) for p in self._checked_folders))

    def _collect_direct_files(self, folder_path: str) -> list[str]:
        """Direct FILE children of folder_path only — no subfolder
        descent. The "Just This Folder" half of
        _resolve_bookmark_file_paths; _collect_files_recursive is the
        "Include Subfolders" half."""
        return [c for c in self.folder_map.get(folder_path, [])
                if c not in self.folder_map]

    def _cascade_check(self, parent_item, state):
        """Propagate check state to all descendants of parent_item."""
        for row in range(parent_item.rowCount()):
            child = parent_item.child(row)
            if child is None:
                continue
            if child.isCheckable():
                child.setCheckState(state)
            self._cascade_check(child, state)

    def _selection_paths(self, folders, extra_files, first_page=None, path_flag=None,
                         progress=None):
        """Generator (run by _run_in_slices) returning every path the
        recursive view shows, in its order before any sort: each ticked
        folder's children (folders sorted), then the
        individually ticked files, less what _build_entry_row hides
        (_classify_entry's skip), as (paths, is_folder list, media flag
        list); the flags from path_flag(path, is_folder), or None.
        first_page(paths, dirs, flags) is called once with the first
        _LAZY_FIRST_PAGE; progress(folders listed, folders, paths so far)
        now and then (B-80)."""
        # both sorted a slice at a time (_sorted_in_slices): one sort of the
        # 312,783 files User Media ticks was a single call on the window
        folders = yield from _sorted_in_slices(folders)
        extra_files = yield from _sorted_in_slices(extra_files)
        fm, meta = self.folder_map, self.full_metadata
        classify = self._classify_entry
        empty_entries = self._empty_folder_entries
        out, dirs, flags, page_sent = [], [], [], first_page is None
        pf = path_flag or (lambda p, isf: False)

        def add(kids):
            for p in kids:
                isf = p in fm
                if isf or empty_entries is None:
                    size = meta.get(p, {}).get('size', 0) if not isf else 1
                    if classify(p, p.rsplit('/', 1)[-1], isf, size_hint=size)[2]:
                        continue
                elif self._hide_empty_folders and p in empty_entries and p not in self._nested_virtual_paths:
                    continue
                out.append(p)
                dirs.append(isf)
                flags.append(pf(p, isf))

        children = getattr(fm, 'iter_children', lambda folder: fm.get(folder, ()))
        n_folders = [0]

        def counted(folder):
            n_folders[0] += 1
            return children(folder)
        groups = chain(map(counted, folders), (extra_files,))
        candidates = chain.from_iterable(groups)
        n_batches = 0
        # small batches: the frame deadline is checked between batches, and
        # beside busy worker threads one batch of _SLICE (2,048) files took
        # ~1 s of frozen window in the exe on 312,783 ticked files
        # (2026-12-05); progress every 16 of the old batch size
        while batch := list(islice(candidates, _SLICE // 8)):
            add(batch)
            if not page_sent and len(out) >= self._LAZY_FIRST_PAGE:
                n = self._LAZY_FIRST_PAGE
                first_page(out[:n], dirs[:n], flags[:n])
                page_sent = True
            n_batches += 1
            if progress is not None and n_batches % 128 == 0:
                progress(n_folders[0], len(folders), len(out))
            yield
        return out, dirs, (flags if path_flag is not None else None)

    def _tick_single_path(self, target_path):
        """Navigate to target_path in the tree, loading lazily, and
        visually sync its checkbox to its CURRENT authoritative state
        (_tree_check_state_for — Checked/PartiallyChecked/Unchecked, not
        hardcoded Checked, since 2026-10-02's folder-tick cycle can
        leave a path half-ticked after this runs)."""
        invisible_root = self.tree_model.invisibleRootItem()
        if invisible_root.rowCount() == 0:
            return
        current = invisible_root.child(0)  # "/ [Full Filesystem]"
        self._ensure_children_loaded(current)
        parts = [p for p in target_path.split('/') if p]
        for part in parts:
            found = False
            for row in range(current.rowCount()):
                child = current.child(row)
                child_path = child.data(Qt.ItemDataRole.UserRole)
                if child_path is not None and child_path.split('/')[-1] == part:
                    self._ensure_children_loaded(child)
                    current = child
                    found = True
                    break
            if not found:
                return
        if current.isCheckable():
            current.setCheckState(self._tree_check_state_for(target_path))
