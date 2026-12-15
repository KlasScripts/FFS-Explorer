"""Exporting files from the archive (ExtractorWorker), with the Windows-safe export path helpers. Moved from ffs-explorer.py."""
import off_window
import os
import re
import sys
import zipfile
from zip_cd_cache import CachedZipView, compute_data_offsets as _compute_data_offsets, load as _cd_cache_load
from PySide6.QtCore import QThread, Signal


# Characters NTFS rejects in a path segment (plus control bytes), and the
# reserved DOS device names Windows refuses regardless of extension.
_WIN_BAD_CHARS = re.compile(r'[<>:"|?*\x00-\x1f]')


_WIN_RESERVED  = frozenset(
    ['CON', 'PRN', 'AUX', 'NUL']
    + [f'COM{i}' for i in range(1, 10)]
    + [f'LPT{i}' for i in range(1, 10)])


def _sanitize_export_rel(rel_path: str) -> str:
    """Make an archive-relative path safe to create on the local filesystem.

    The filename keeps the leading-dot rename (exports must not produce
    hidden files).  On Windows, every segment also gets illegal characters
    replaced with '_', trailing dots/spaces trimmed (Windows strips them
    silently, causing collisions), and reserved device names prefixed —
    iOS paths regularly contain segments NTFS would otherwise reject.
    """
    segments = [s for s in re.split(r'[\\/]+', rel_path) if s not in ('', '.', '..')]
    if not segments:
        return '_'
    if segments[-1].startswith('.'):
        segments[-1] = '_' + segments[-1][1:]
    if sys.platform == 'win32':
        segments = [
            ('_' + s if s.split('.', 1)[0].upper() in _WIN_RESERVED else s) or '_'
            for s in (_WIN_BAD_CHARS.sub('_', seg).rstrip(' .') for seg in segments)
        ]
    return os.path.join(*segments)


def _fs_path(path: str) -> str:
    r"""Long-path-safe form of *path* for open()/makedirs() on Windows.

    Deep iOS container paths + a destination folder easily exceed MAX_PATH
    (260); the \\?\ prefix lifts the limit without requiring the registry
    long-path opt-in.  Returns *path* unchanged elsewhere."""
    if sys.platform != 'win32':
        return path
    path = os.path.abspath(path)
    if path.startswith('\\\\?\\'):
        return path
    if path.startswith('\\\\'):          # UNC share → \\?\UNC\server\share\…
        return '\\\\?\\UNC' + path[1:]
    return '\\\\?\\' + path


class ExtractorWorker(QThread):
    file_count = Signal(int)          # total files, emitted once before loop
    progress   = Signal(int, int)     # (current, total)
    status     = Signal(str)
    finished   = Signal(bool, str, str)

    def __init__(self, zip_path, export_tasks, dest_dir, folder_map, path_resolver,
                 case_dir=None):
        super().__init__()
        self.zip_path = zip_path
        self.export_tasks = export_tasks
        self.dest_dir = dest_dir
        self.folder_map = folder_map
        self.path_resolver = path_resolver
        self.case_dir = case_dir
        self._cancelled = False
        self._used_dest_paths: set[str] = set()
        self._collision_count = 0

    def cancel(self):
        self._cancelled = True

    def _dedupe_dest(self, dest_path: str) -> str:
        """Guarantee dest_path is unique within this export run.

        _sanitize_export_rel can map distinct source names to the same
        sanitized name (hidden-file rename, illegal-char substitution, case
        folding on case-insensitive filesystems) — without this, the second
        file silently overwrites the first with no warning. On collision,
        append ' (2)', ' (3)', … before the extension instead.
        """
        if dest_path not in self._used_dest_paths:
            self._used_dest_paths.add(dest_path)
            return dest_path
        self._collision_count += 1
        base, ext = os.path.splitext(dest_path)
        n = 2
        while True:
            candidate = f"{base} ({n}){ext}"
            if candidate not in self._used_dest_paths:
                self._used_dest_paths.add(candidate)
                return candidate
            n += 1

    def run(self):
        _CHUNK = 1024 * 1024  # 1 MB copy buffer
        try:
            self.status.emit("Initializing extraction...")

            # ZipInfo for every real entry comes from the local .zcd
            # central-directory cache ONLY — never a raw zipfile.ZipFile
            # on the main archive (this project's own standing Convention
            # has no exception for this case). Raises (caught by this
            # method's own outer except, producing the normal "Export
            # Failed: ..." message) rather than falling back to a network
            # central-directory read when the cache isn't available — an
            # export only ever runs on an already-loaded case, so .zcd is
            # already guaranteed present by then in practice.
            infos = _cd_cache_load(self.zip_path, self.case_dir) if self.case_dir else None
            if infos is None:
                raise RuntimeError("Local .zcd cache not available for export")
            info_by_name = {i.filename: i for i in infos}

            final_queue = []
            for ui_logical_path, base_parent in self.export_tasks:
                if ui_logical_path in self.folder_map:
                    children = self._get_all_children(ui_logical_path)
                    for child in children:
                        rel = os.path.relpath(child, start=base_parent)
                        final_queue.append((child, rel))
                else:
                    rel = os.path.basename(ui_logical_path)
                    final_queue.append((ui_logical_path, rel))

            total = len(final_queue)
            if total == 0:
                self.finished.emit(False, "No files found to export.", "")
                return

            zip_infos = {}
            for ui_path, _ in final_queue:
                phys = self.path_resolver(ui_path)
                info = info_by_name.get(phys)
                if info is not None:
                    zip_infos[phys] = info

            self.file_count.emit(total)

            # Data offsets for every STORED entry in this export, resolved
            # in ONE batched pass (zip_cd_cache.compute_data_offsets) --
            # the exact same offset math ZipEntry itself uses (seek to the
            # local-header's own filename/extra lengths, add them to
            # header_offset+30), written once rather than hand-rolled
            # again here per file.
            stored_infos = [i for i in zip_infos.values()
                            if i.compress_type == zipfile.ZIP_STORED]
            data_offsets = _compute_data_offsets(self.zip_path, stored_infos) if stored_infos else {}

            # CachedZipView (backed by the SAME infos already loaded above)
            # only for the rare compressed-entry fallback -- STORED entries
            # (confirmed the overwhelming majority in real FFS archives)
            # never touch it at all, going straight through raw_f below.
            # infos is guaranteed non-None here (the raise above already
            # returned otherwise), so this is never None either -- no
            # raw-zipfile fallback object needed or created.
            cached_view = CachedZipView(self.zip_path, infos)
            pace = off_window.Pace()

            try:
                with open(self.zip_path, 'rb') as raw_f:
                    for i, (ui_path, rel_path) in enumerate(final_queue):
                        if self._cancelled:
                            self.finished.emit(False, "Export cancelled.", "")
                            return

                        physical_path = self.path_resolver(ui_path)
                        sanitized_rel = _sanitize_export_rel(rel_path)
                        dest_path = _fs_path(os.path.join(self.dest_dir, sanitized_rel))
                        dest_path = self._dedupe_dest(dest_path)
                        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

                        if i % 50 == 0 or i == total - 1:
                            self.status.emit(sanitized_rel)

                        zinfo = zip_infos.get(physical_path)
                        if zinfo is None:
                            continue

                        try:
                            if zinfo.compress_type == zipfile.ZIP_STORED:
                                raw_f.seek(data_offsets[physical_path])
                                remaining = zinfo.file_size
                                with open(dest_path, 'wb') as target:
                                    while remaining > 0:
                                        chunk = raw_f.read(min(_CHUNK, remaining))
                                        if not chunk:
                                            break
                                        target.write(chunk)
                                        remaining -= len(chunk)
                            else:
                                with cached_view.open(physical_path) as source, \
                                     open(dest_path, 'wb') as target:
                                    while chunk := source.read(_CHUNK):
                                        target.write(chunk)
                        except KeyError:
                            continue

                        if pace.due(i + 1, total):
                            self.progress.emit(i + 1, total)
            finally:
                pass   # CachedZipView holds no real handle of its own to close

            msg = f"Successfully exported {total} items."
            if self._collision_count:
                msg += (f" {self._collision_count} filename collision"
                        f"{'s' if self._collision_count != 1 else ''} resolved "
                        "by appending '(2)', '(3)', … — check the export folder "
                        "if two source files were expected to share a name.")
            self.finished.emit(True, msg, self.dest_dir)
        except Exception as e:
            self.finished.emit(False, f"Export Failed: {str(e)}", "")

    def _get_all_children(self, path, visited=None):
        if visited is None:
            visited = set()
        if path in visited:
            return []
        visited.add(path)
        children = []
        if path in self.folder_map:
            for sub_path in self.folder_map[path]:
                if sub_path in self.folder_map:
                    children.extend(self._get_all_children(sub_path, visited))
                else:
                    children.append(sub_path)
        else:
            children.append(path)
        return children
