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
