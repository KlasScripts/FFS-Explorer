"""selection_state.py — the ticked files, with their folders kept counted.

FastZipBrowser._checked_files is a FileSelection: a set of the files ticked
on their own, which also keeps ``parents`` — each folder holding ticked
files and how many — up to date on every change. The tick state derived
from it (the "Selected Only" scope, the half-ticked folders, which ticked
files sit outside every ticked folder) then needs the folders, a few
hundred, not every file: on each tick those were walked file by file on the
window thread, which grows with the selection (0.1 s for IOS17's 12,893
User Media files, seconds for a phone with 300,000 pictures; 2026-12-05).

Bulk changes count in C (Counter over mapped functions), not a Python loop
per file. Every set operation that changes the set in place is covered;
operators that make a NEW set (``a | b``, ``copy()``) give a plain set.
Qt-free.
"""
from __future__ import annotations

from collections import Counter
from operator import itemgetter, methodcaller

_split = methodcaller('rpartition', '/')
_head = itemgetter(0)


def parent_of(path: str) -> str:
    """The folder holding *path* ('' for a top-level path)."""
    return path.rpartition('/')[0]


def _parents(paths) -> Counter:
    return Counter(map(_head, map(_split, paths)))


class FileSelection(set):
    """A set of file paths that keeps ``parents`` (folder -> number of its
    files in the set) correct through every in-place change."""

    def __init__(self, items=()):
        super().__init__(items)
        self.parents: Counter = _parents(self)

    # ── bookkeeping ───────────────────────────────────────────────────────
    def _gained(self, paths) -> None:
        self.parents.update(_parents(paths))

    def _lost(self, paths) -> None:
        lost = _parents(paths)
        parents = self.parents
        parents.subtract(lost)
        for folder in lost:
            if parents[folder] <= 0:
                del parents[folder]

    # ── single items ──────────────────────────────────────────────────────
    def add(self, path) -> None:
        if path not in self:
            super().add(path)
            self.parents[parent_of(path)] += 1

    def discard(self, path) -> None:
        if path in self:
            super().discard(path)
            self._lost((path,))

    def remove(self, path) -> None:
        if path not in self:
            raise KeyError(path)
        self.discard(path)

    def pop(self):
        path = super().pop()
        self._lost((path,))
        return path

    def clear(self) -> None:
        super().clear()
        self.parents = Counter()

    # ── many at once ──────────────────────────────────────────────────────
    def update(self, *others) -> None:
        for other in others:
            new = (other if isinstance(other, (set, frozenset)) else set(other)) - self
            super().update(new)
            self._gained(new)

    def difference_update(self, *others) -> None:
        for other in others:
            gone = self & (other if isinstance(other, (set, frozenset)) else set(other))
            super().difference_update(gone)
            self._lost(gone)

    def intersection_update(self, *others) -> None:
        keep = set(self)
        for other in others:
            keep &= other if isinstance(other, (set, frozenset)) else set(other)
        self.difference_update(set(self) - keep)

    def symmetric_difference_update(self, other) -> None:
        other = other if isinstance(other, (set, frozenset)) else set(other)
        gone, new = self & other, other - self
        self.difference_update(gone)
        self.update(new)

    def __ior__(self, other):
        self.update(other)
        return self

    def __isub__(self, other):
        self.difference_update(other)
        return self

    def __iand__(self, other):
        self.intersection_update(other)
        return self

    def __ixor__(self, other):
        self.symmetric_difference_update(other)
        return self

    def __reduce__(self):
        return (FileSelection, (list(self),))


def scope_of(checked_folders, files: FileSelection) -> set:
    """The "Selected Only" scope: every ticked folder plus every folder
    holding a file ticked on its own."""
    scope = set(checked_folders)
    scope.update(files.parents)
    return scope


def partial_folders_of(checked_folders, files: FileSelection, top_scope_paths) -> set:
    """Every folder that is not ticked itself but has a ticked folder or file
    somewhere under it (the tree's half ticks): walked up from each top
    ticked folder's parent and from each folder holding ticked files, until
    a ticked folder (whose own ancestors its own walk covers) or a folder
    already reached. *top_scope_paths*: the ticked folders with no ticked
    folder above them (ffs-explorer._top_scope_paths)."""
    partial: set = set()
    checked = checked_folders

    def walk_from(cur: str) -> None:
        while True:
            if cur in checked or cur in partial:
                return
            partial.add(cur)
            if cur == '':
                return
            cur = cur.rpartition('/')[0]

    for p in top_scope_paths:
        if p != '':
            walk_from(p.rpartition('/')[0])
    for folder in files.parents:
        walk_from(folder)
    return partial


def _selected_only_plan(scope, folder_map, container_paths, media_only_paths):
    """(top scope paths, chain, full_expand, past_landmark) for the "Selected
    Only" branch, off the window (FastZipBrowser._rebuild_selected_only_
    children): *chain* maps each synthetic ancestor to its chain children in
    order; *full_expand* holds the scope folders that get a real lazy
    placeholder (they have subfolders); *past_landmark* every path at or
    below an app-id or media-folder landmark (left collapsed)."""
    chain: dict = {}
    full_expand: set = set()
    past_landmark: set = set()
    seen_paths: set = {''}
    top = _top_scope_paths(scope)
    if top == ['']:
        return top, chain, full_expand, past_landmark
    has_children = getattr(folder_map, 'has_children', None) or (
        lambda p: bool(folder_map.get(p)))
    for scope_path in sorted(top, key=lambda p: p.count('/')):
        parts = [p for p in scope_path.split('/') if p]
        cur_path = ''
        skip_rest = False
        for part in parts:
            parent_path = cur_path
            cur_path = f"{cur_path}/{part}" if cur_path else part
            if parent_path in full_expand:
                # An ancestor already has a real placeholder — this and
                # everything below it is reachable by ordinary expansion.
                skip_rest = True
                break
            if cur_path not in seen_paths:
                seen_paths.add(cur_path)
                chain.setdefault(parent_path, []).append(cur_path)
            if (parent_path in past_landmark
                    or cur_path in media_only_paths
                    or parent_path in container_paths):
                past_landmark.add(cur_path)
        if not skip_rest and has_children(scope_path):
            full_expand.add(scope_path)
    return top, chain, full_expand, past_landmark


def _top_scope_paths(scope) -> list:
    """The paths of *scope* with no other scope path above them. The
    "Selected Only" tree rebuild (_rebuild_selected_only_children) skips
    every path under one it has already expanded, so these give the same
    tree; ticking a folder puts every folder under it in the scope too,
    and sorting and splitting all 475,533 of them for the root took
    1.5-1.9 s of frozen window (2026-11-21). Each folder above a path is
    looked at once (memo)."""
    if '' in scope:
        return ['']
    covered: dict = {}

    def is_covered(p):
        stack = []
        while True:
            parent = p.rsplit('/', 1)[0] if '/' in p else ''
            if parent in covered:
                ans = covered[parent] or parent in scope
                break
            if parent in scope:
                ans = True
                break
            if parent == '':
                ans = False
                break
            stack.append(parent)
            p = parent
        # every folder walked through has the same answer for what is under it
        for q in stack:
            covered[q] = ans
        return ans
    return [p for p in scope if not is_covered(p)]


def _count_selected_files(checked_folders, checked_files, folder_map: dict,
                          is_folder) -> int:
    """How many distinct real files a tick selection resolves to: every
    file at any depth under each ticked folder, plus each ticked file.
    Reads folder_map only through .get() (no dict iteration). The work is
    _count_selected_files_steps, run here to the end."""
    steps = _count_selected_files_steps(checked_folders, checked_files, folder_map, is_folder)
    while True:
        try:
            next(steps)
        except StopIteration as stop:
            return stop.value


def _count_selected_files_steps(checked_folders, checked_files, folder_map: dict,
                                is_folder):
    """Generator form of _count_selected_files, for _run_in_slices on the
    window thread (FastZipBrowser._refresh_selected_files_panel_label):
    yields every few thousand entries, returns the count. On a worker
    thread the count competed with the window for Python's lock and
    doubled every tick step's time: untick pauses 0.24 -> 0.48 s with
    340,485 ticked folders (2026-11-29)."""
    seen: set[str] = set()
    work = 0
    # Only folders with no ticked folder above them: every other ticked
    # folder lies inside one of these, so its files are already found.
    # Walking all of them counted each file once per ticked folder above
    # it — a 16 s frozen window after ticking the root of IOS17
    # (179,351 folders, 830,298 entries).
    for folder in checked_folders:
        p = folder
        while p:
            p = p.rsplit('/', 1)[0] if '/' in p else ''
            if p in checked_folders:
                break
        else:
            visited = {folder}
            stack = [folder]
            while stack:
                kids = folder_map.get(stack.pop(), [])
                for child in kids:
                    if child in visited:
                        continue
                    visited.add(child)
                    if is_folder(child):
                        stack.append(child)
                    else:
                        seen.add(child)
                work += len(kids) + 1
                if work >= 2048:
                    work = 0
                    yield
        work += 1
        if work >= 2048:
            work = 0
            yield
    seen.update(checked_files)
    return len(seen)


# The folder tree's marker values (UserRole data), moved from ffs-explorer.py
# (step 2g) and imported back there under the same names.
_TREE_PLACEHOLDER  = "__placeholder__"
_BM_ROOT           = "__bookmarks__"
_SELECTED_ROOT_MARKER = "__selected_only_root__"   # UserRole data for the "Selected Only" synthetic tree root
# Minimum tree column width (px).  The column always fills the panel, but never
# shrinks below this so deeply-indented items can be reached via horizontal scroll.
_TREE_COL_MIN = 1000
