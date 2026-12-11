"""keyword_search.py — keyword search worker, dialogs, and FastZipBrowser mixin."""

import os
import re
import sqlite3
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
from itertools import batched


from adapters import FfsAdapter
from db_utils import (_open_cache_db, _open_results_db, OldSchemaError,
                      load_bookmark_groups, load_bookmark_entries,
                      save_search_scope_files, load_search_scope_files,
                      save_evidence_page_map, load_evidence_page_map,
                      load_case_setting)
from highlight_delegate import HighlightDelegate
import keyword_scan
from unified_log_search import UnifiedLogSearchMixin
from report_search import ReportSearchMixin
from bookmark_record_ui import RecordBookmarkMixin
from search_all import SearchAllMixin
import off_window
from zip_cd_cache import CachedZipView, load as _zcd_load, compute_data_offsets as _compute_data_offsets
from zip_cd_cache import open_index as _open_zip_index, _local_data_offset
from zip_entry import ZipEntry
from zip_reader import ZipReader, read_nested_entry

# Cellebrite internal metadata entries — excluded from "all files" searches.
_CELLEBRITE_META_PREFIXES = ('metadata1/', 'metadata2/')


_make_patterns = keyword_scan.make_patterns
_iter_pattern_hits = keyword_scan.iter_pattern_hits

# Worker processes for the main archive search: one per core. Reading is
# not the limit (Z: on the test PC: ~2,100 MB/s from one thread), matching
# is (~560 MB/s per core), so more processes than cores gains nothing.
SEARCH_PROCESSES = max(1, min(8, os.cpu_count() or 1))


# Saving search results to caseresults.db: one background thread, so the
# writes stay in order (a search's delete before its insert) without the
# GUI thread waiting. Deleting and then saving a common word's ~380,000
# hits on Z: froze the window ~2.5 s at each end of the search.
_RESULTS_DB_WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ffs-search-db')


def _write_results_db(case_dir: str, fn) -> None:
    """Run fn(db) on the results-DB writer thread, then commit."""
    def job():
        try:
            with closing(_open_results_db(case_dir)) as db:
                fn(db)
                db.commit()
        except Exception as exc:
            _log_warning(f'keyword search: results not saved to the case ({exc!r})')
    _RESULTS_DB_WRITER.submit(job)


def _wait_results_db_writes() -> None:
    """Block until every queued results-DB write is done (call off the
    GUI thread, before reading saved results)."""
    _RESULTS_DB_WRITER.submit(lambda: None).result()


def _log_warning(text: str) -> None:
    try:
        import startup_log
        startup_log.message('warning', text)
    except Exception:
        pass

# Separator used to encode scope into the DB cache key.
# \x00 cannot appear in a user-typed search term.
_SCOPE_SEP = '\x00'


def format_byte_size(sz) -> str:
    """Human-readable "N unit" for a byte count (B/KB/MB/GB/TB), or an
    em-dash for None/negative. Promoted here from
    _show_search_scope_files_dialog's own private closure 2026-09-23 (a
    second real caller emerged: EmbeddedMediaScanWorker's own per-file
    progress display, ffs-explorer.py — direct request that a slow scan
    show the size of what it's currently working on, so an examiner can
    tell "this is just a big file" from "this looks stuck"). Nothing in
    this function's own logic was ever search-specific."""
    if sz is None or sz < 0:
        return "—"
    if sz == 0:
        return "0 B"
    for unit in ('B', 'KB', 'MB', 'GB'):
        if sz < 1024:
            return f"{sz:,.0f} {unit}" if unit == 'B' else f"{sz:,.1f} {unit}"
        sz /= 1024
    return f"{sz:,.1f} TB"


def _encode_search_key(term: str, scope_label: str) -> str:
    """Return the DB key for (term, scope_label).  'all files' scope uses just term."""
    if scope_label == 'all files':
        return term
    return f"{term}{_SCOPE_SEP}{scope_label}"


def _decode_search_key(db_key: str) -> tuple:
    """Return (term, scope_label) from a DB key."""
    if _SCOPE_SEP in db_key:
        term, scope_label = db_key.split(_SCOPE_SEP, 1)
        return term, scope_label
    return db_key, 'all files'


@lru_cache(maxsize=32)
def _marked_keyword(term: str):
    alternatives = '|'.join(map(re.escape, keyword_scan.keyword_forms(term)))
    return re.compile(r'\[(' + alternatives + r')\]', re.IGNORECASE)


def _display_search_context(context: str, term: str):
    """Return display text and the span of the marked hit in that text."""
    if not term:
        return context, None
    start = 0
    if context.startswith(('[file name] ', '[folder name] ', '[metadata: ', '[compressed PNG text ')):
        start = context.find('] ') + 2
    elif context.startswith('base64: '):
        start = len('base64: ')
    elif context.startswith('phone number, '):
        label, _, _ = context.partition(': ')
        start = len(label) + 2

    hits = list(_marked_keyword(term).finditer(context, start))
    if context.startswith('phone number, '):
        pattern = next((rx for rx, label, _ in keyword_scan.make_phone_patterns(term)
                        if context.startswith(label + ': ')), None)
        if pattern is not None:
            hits.extend(m for m in re.compile(r'\[([^\[\]]+)\]').finditer(context, start)
                        if pattern.fullmatch(m[1].encode('utf-8', 'replace')))
    if not hits:
        return context, None
    hit = min(hits, key=lambda m: abs(m.start() + m.end() - (start + len(context))))
    a, b = hit.span()
    return context[:a] + hit[1] + context[b:], (a, b - 2)
from PySide6.QtWidgets import (
    QWidget, QLabel, QLineEdit, QPushButton, QComboBox,
    QVBoxLayout, QHBoxLayout, QTreeView, QTableWidget, QTableWidgetItem,
    QDialog, QProgressBar, QMessageBox,
    QPlainTextEdit, QMenu,
    QHeaderView,
)
from PySide6.QtGui import (
    QStandardItemModel, QStandardItem, QFontDatabase, QColor,
)
from PySide6.QtCore import QItemSelectionModel, QPoint, QSortFilterProxyModel, Qt, QThread, Signal, QTimer

# Role holding (script_name, report_rowid) on the "Jump to this row in the
# report" child item _on_sql_hit_interpreted appends for a 'report'-kind
# result -- read back by _on_search_results_double_clicked to jump the
# Artifact Viewer straight to that exact row (see
# ArtifactViewerMixin._art_jump_to_report_row). Distinct from the
# UserRole..UserRole+4 roles a HIT row itself carries (path/offset/etc,
# defined locally in _perform_search) -- this is a different item several
# levels deeper in the tree, so there's no real collision risk either way,
# but a separate, named constant keeps the two readable independently.
_REPORT_JUMP_ROLE = Qt.ItemDataRole.UserRole + 10


# ── Shared zip-entry scanner ─────────────────────────────────────────────────

def _read_search_entries(zip_path, case_dir, stop, include):
    """Build this search's jobs from the mapped ZIP columns on its worker."""
    index = _open_zip_index(zip_path, case_dir) if case_dir else None
    if index is None:
        raise OSError("The archive index is unavailable")
    entries, unresolved = [], []
    try:
        for i in range(len(index)):
            if stop.is_set():
                break
            size = index.file_size[i]
            if not size or index.compress_type[i] != zipfile.ZIP_STORED:
                continue
            name = index.name(i)
            if not include(name):
                continue
            offset = index.data_offsets[i]
            if offset:
                entries.append((name, offset, size))
            else:
                unresolved.append((name, index.header_offset[i], size))
        missing = 0
        if unresolved and not stop.is_set():
            # An index built while the evidence was unavailable can still
            # open the case. Try only its unresolved headers on this worker.
            try:
                with open(zip_path, "rb") as archive:
                    for name, header, size in unresolved:
                        if stop.is_set():
                            break
                        try:
                            entries.append((name, _local_data_offset(archive, header), size))
                        except OSError:
                            missing += 1
            except OSError:
                missing = len(unresolved)
        return entries, missing
    finally:
        index.close()


# ── KeywordSearchWorker ───────────────────────────────────────────────────────

# Installed-app code under Android's data/app (APKs, native libraries,
# compiled code, staged installs); the folder's small .metadata, .digests
# and .prof files are still searched.
_ANDROID_APP_CODE = frozenset({'.apk', '.so', '.odex', '.vdex', '.art', '.oat', '.dm', '.staged'})


def _is_app_user_path(path: str) -> bool:
    wrapped = '/' + path.strip('/') + '/'
    return any(part in wrapped for part in (
        '/mobile/Containers/Data/', '/mobile/Containers/Shared/',
        '/data/data/', '/data/user/', '/data/user_de/',
    ))


def app_install_skip(adapter):
    """callable(zip name) -> True for a file of an app's own install, which
    "All User Data" leaves out of an archive search
    (2026-11-22): on iOS only what is inside an app's .app bundle
    (containers/Bundle/Application/<GUID>/<name>.app/...: the developer's
    code and resources; the iTunesMetadata.plist beside it, which can name
    the account that downloaded the app, is still searched); on Android
    only the code files under data/app (_ANDROID_APP_CODE). Every data
    folder, the user's own folders and unpacked archives are searched."""
    from file_types import _ext
    ios_pre = adapter.resolve('containers/Bundle').lstrip('/').rstrip('/') + '/Application/'
    and_pre = adapter.resolve('data/app').lstrip('/').rstrip('/') + '/'

    def skip(zip_name: str) -> bool:
        n = zip_name.lstrip('/')
        if n.startswith(ios_pre):
            rest = n[len(ios_pre):].split('/', 2)
            return len(rest) >= 2 and rest[1].endswith('.app')
        if n.startswith(and_pre):
            return _ext(n.rsplit('/', 1)[-1]).lower() in _ANDROID_APP_CODE
        return False
    return skip


_SEARCH_WHOLE_MEDIA = frozenset({'.tif', '.tiff', '.dng', '.cr2', '.nef', '.raw', '.arw', '.orf', '.rw2'})


def _limit_media(entries: list, head_tail: int, media_names=frozenset()) -> tuple[list, int]:
    """*entries* with each picture/video (by extension, or in
    *media_names*) larger than twice *head_tail* given that limit as a 4th
    field (keyword_scan.read_ranges); and how many were limited."""
    from file_types import PICTURE_EXTENSIONS, VIDEO_EXTENSIONS, _ext
    from header_scan import GRAPHIC_EXTENSIONS
    # TIFF and the camera RAW formats built on it may keep their metadata
    # anywhere in the file: always searched whole.
    media_ext = ((PICTURE_EXTENSIONS | VIDEO_EXTENSIONS | set(GRAPHIC_EXTENSIONS))
                 - _SEARCH_WHOLE_MEDIA)
    out, n = [], 0
    for e in entries:
        if (e[2] > 2 * head_tail and len(e) == 3
                and (_ext(e[0].rsplit('/', 1)[-1]).lower() in media_ext or e[0] in media_names)):
            out.append((e[0], e[1], e[2], head_tail))
            n += 1
        else:
            out.append(e)
    return out, n


class KeywordSearchWorker(QThread):
    """Search all STORED entries in a zip for a keyword using multiple threads.

    Emits:
        result_found(filename, offset_in_file, context_str)
        progress(files_done, files_total)
        finished(total_hits)
    """

    # (name, [(offset-in-file, context), ...]) — one signal per file with
    # hits: one per hit (379,535 on a common word) swamped the GUI thread.
    results_found = Signal(str, list)
    progress      = Signal(int, int)        # done, total
    finished      = Signal(int, int, int, bool)  # total hits, files_done, files_total, stopped
    status_update = Signal(str)             # free-text status line

    _CHUNK     = keyword_scan.CHUNK
    _CTX_BYTES = keyword_scan.CTX_BYTES

    def __init__(self, zip_path: str, keyword: str,
                 entries=None, scope="all",
                 exclude_prefixes: tuple = (), case_dir: str | None = None,
                 exclude_entry=None, base64: bool = True, archive_names=None,
                 media_head_tail: int = 0, media_names=frozenset(),
                 skip_entry=None, media_meta: bool = False, resolve=None, parent=None):
        super().__init__(parent)
        self.zip_path          = zip_path
        # Media files searched only at their start and end (keyword_scan.
        # read_ranges), *media_head_tail* bytes each; 0 = every byte.
        # *media_names*: zip names of files the header scan typed as media
        # (no media extension).
        self._media_head_tail  = media_head_tail
        self._media_names      = media_names
        # Optional callable(zip name) -> True to leave a file out: the app
        # install folders' code (app_install_skip), for an "all files"
        # search with "Skip app install folders"
        self._skip_entry       = skip_entry
        # "Media: metadata only": a picture/video whose text metadata the
        # EXIF/video stage saved (media_metadata_text) is searched by that
        # metadata, not by its bytes; *resolve* maps a ui_path to its zip
        # name (FfsAdapter.resolve)
        self._media_meta       = media_meta
        self._resolve          = resolve
        self._range_shift: dict = {}
        # Optional callable(zip entry name) -> True to leave an entry out of
        # an "all" search: the iOS system partition (A-82).
        self._exclude_entry    = exclude_entry
        self.keyword           = keyword.encode('utf-8', errors='replace')
        self._stop             = threading.Event()
        self._prebuilt_entries = entries
        self._scope            = scope
        self._exclude_prefixes = exclude_prefixes
        self._case_dir = case_dir
        self._archive_names = archive_names
        self.archive_error = ""
        self._patterns: list   = _make_patterns(keyword)
        self._b64: list        = keyword_scan.make_base64_patterns(keyword) if base64 else []
        self._phone: list      = keyword_scan.make_phone_patterns(keyword)

    def stop(self):
        self._stop.set()

    def _include_archive_entry(self, name):
        if self._archive_names is not None and name.lstrip('/') not in self._archive_names:
            return False
        if self._scope == "app_data":
            return _is_app_user_path(name)
        return (not name.lstrip('/').startswith(self._exclude_prefixes)
                and not (self._exclude_entry and self._exclude_entry(name)))

    def run(self):
        missing = 0
        if self._prebuilt_entries is not None:
            entries = self._prebuilt_entries
        else:
            try:
                entries, missing = _read_search_entries(
                    self.zip_path, self._case_dir, self._stop, self._include_archive_entry)
            except OSError as exc:
                self.archive_error = str(exc)
                self.status_update.emit(self.archive_error)
                self.finished.emit(0, 0, 0, True)
                return
            if missing:
                self.archive_error = f"ZIP data offsets unavailable for {missing:,} file(s)"
                self.status_update.emit(self.archive_error)
        if self._skip_entry:
            skip = self._skip_entry
            kept = [e for e in entries if not skip(e[0])]
            n_skip = len(entries) - len(kept)
            if n_skip:
                gb = (sum(e[2] for e in entries) - sum(e[2] for e in kept)) / 2**30
                self.status_update.emit(
                    f"{n_skip:,} files ({gb:.1f} GB) of the apps' own install not searched "
                    "(inside iOS .app bundles, Android app code; every data folder is searched)")
            entries = kept
        self.status_update.emit(f"Index ready — {len(entries):,} files to search")
        n_meta = 0
        if self._media_meta and self._case_dir and self._resolve is not None:
            entries, n_meta = self._search_media_metadata(entries)
        if self._media_head_tail:
            entries, n_limited = _limit_media(entries, self._media_head_tail, self._media_names)
            if n_limited:
                self.status_update.emit(
                    f"{n_limited:,} picture/video files without saved metadata searched at "
                    f"their start and end only (first and last {self._media_head_tail // 1024} KB); "
                    "run Process Case's media metadata stage to search their metadata instead"
                    if self._media_meta else
                    f"{n_limited:,} picture/video files searched at their start and end only "
                    f"(first and last {self._media_head_tail // 1024} KB: EXIF, XMP, video "
                    "metadata, data appended after the picture)")
        patterns = self._patterns
        total    = len(entries)
        hits     = 0
        done     = 0
        # Paced: one queued signal per file means hundreds of thousands of
        # GUI label repaints on a full-archive search.
        pace = off_window.Pace()
        for names_done, file_results in self._search(entries, patterns):
            done += names_done
            for name, entry_results in file_results:
                shift = self._range_shift.get(name)
                if shift:                 # data after a picture's end: offsets in the file
                    entry_results = [(o + shift, c) for o, c in entry_results]
                hits += len(entry_results)
                self.results_found.emit(name, entry_results)
            if pace.due(done, total):
                self.progress.emit(done, total)
        hits += getattr(self, '_meta_hits', 0)
        self.finished.emit(hits, done + n_meta, total + n_meta + missing,
                           self._stop.is_set() or bool(missing))

    def _search_media_metadata(self, entries: list) -> tuple[list, int]:
        """Search the saved text metadata of the pictures/videos among
        *entries* (casecache.db media_metadata_text) and emit its hits
        ('[metadata: <source> <field>] ...', offset 0); return the entries
        left for the byte search: those files are taken out, except the data
        after a picture's end, which is kept as a range of the file (its
        hits shifted back to file offsets, _range_shift), and the number of
        files searched by metadata."""
        from contextlib import closing as _closing
        from db_utils import _open_cache_db, iter_media_metadata_text
        from file_types import PICTURE_EXTENSIONS, VIDEO_EXTENSIONS, _ext
        from header_scan import GRAPHIC_EXTENSIONS
        media_ext = PICTURE_EXTENSIONS | VIDEO_EXTENSIONS | set(GRAPHIC_EXTENSIONS)
        by_zip: dict = {}
        try:
            with _closing(_open_cache_db(self._case_dir)) as db:
                for ui_path, src, key, val in iter_media_metadata_text(db):
                    by_zip.setdefault(self._resolve(ui_path), []).append((src, key, val))
        except Exception:
            return entries, 0
        if not by_zip:
            return entries, 0
        kept, n_meta, meta_hits = [], 0, 0
        for e in entries:
            name = e[0]
            rows = by_zip.get(name)
            if rows is None or not (_ext(name.rsplit('/', 1)[-1]).lower() in media_ext
                                    or name in self._media_names):
                kept.append(e)
                continue
            n_meta += 1
            hits = []
            for src, key, val in rows:
                if key == 'data after the end of the image':
                    try:
                        off, n = (int(x) for x in val.split(':'))
                    except ValueError:
                        continue
                    kept.append((name, e[1] + off, n))
                    self._range_shift[name] = off
                    continue
                for _o, ctx in keyword_scan.search_blocks(
                        [val.encode('utf-8', 'surrogatepass')], self._patterns,
                        self._CTX_BYTES, self._b64, self._phone):
                    hits.append((0, f'[metadata: {src} {key}] {ctx}'))
            if hits:
                meta_hits += len(hits)
                self.results_found.emit(name, hits)
        self._meta_hits = meta_hits
        self.status_update.emit(
            f"{n_meta:,} picture/video files searched by their saved metadata (EXIF, XMP, "
            "IPTC, comments, PNG text, C2PA, video tags) instead of their contents")
        return kept, n_meta

    def _search(self, entries: list, patterns: list):
        """Yield (files done, [(name, hits), ...]) as work finishes: on
        SEARCH_PROCESSES worker processes (keyword_scan says why), or on
        this process's threads if a pool can't be started."""
        jobs = keyword_scan.make_jobs(entries)
        pool = None
        if SEARCH_PROCESSES > 1 and len(jobs) > 1:
            try:
                import multiprocessing as mp
                from concurrent.futures import ProcessPoolExecutor
                pool = ProcessPoolExecutor(SEARCH_PROCESSES, mp_context=mp.get_context('spawn'))
            except Exception as exc:
                _log_warning(f'keyword search: no process pool ({exc}); searching on threads')
                pool = None
        self._png_after_end, self._png_compressed = [], 0
        if pool is None:
            yield from self._search_on_threads(entries, patterns)
            self._report_png_notes()
            return
        from concurrent.futures import FIRST_COMPLETED, wait
        unreadable = 0
        cancelled = False
        try:
            it = iter(jobs)
            pending = {}

            def top_up():
                for job in it:
                    pending[pool.submit(keyword_scan.search_job, self.zip_path, job,
                                        patterns, self._CTX_BYTES,
                                        b64=self._b64, phone=self._phone)] = job
                    if len(pending) >= SEARCH_PROCESSES * 3:
                        break

            top_up()
            while pending:
                finished, _ = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                if self._stop.is_set():
                    cancelled = True
                    return
                for fut in finished:
                    job = pending.pop(fut)
                    try:
                        file_results, bad, notes = fut.result()
                    except Exception as exc:
                        # e.g. a worker process died: those files are
                        # counted as not searched, never silently passed
                        _log_warning(f'keyword search: {len(job)} files not searched ({exc})')
                        unreadable += len(job)
                        yield len(job), []
                        continue
                    unreadable += bad
                    self._png_after_end += notes['png_after_end']
                    self._png_compressed += notes['png_compressed_text']
                    yield len(job), file_results
                top_up()
        finally:
            # the list is taken first: shutdown sets pool._processes to None
            procs = list((getattr(pool, '_processes', None) or {}).values())
            pool.shutdown(wait=False, cancel_futures=True)
            if cancelled:
                for proc in procs:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
            if unreadable:
                self.status_update.emit(f"{unreadable:,} file(s) could not be read and were not searched")
            self._report_png_notes()

    def _report_png_notes(self) -> None:
        """Say in the progress window what the PNG chunk walk found
        (keyword_scan.search_job's notes)."""
        after = getattr(self, '_png_after_end', [])
        if after:
            total = sum(n for _p, _o, n in after)
            amount = (f"{total / 2**20:.1f} MB" if total >= 2**20 else
                      f"{total / 1024:.1f} KB" if total >= 1024 else f"{total:,} bytes")
            self.status_update.emit(
                f"{len(after):,} PNG file(s) have data after the end of the image "
                f"({amount} in all), searched in full: worth a look (data can be hidden this way)")
            for name, offset, n in after[:20]:
                self.status_update.emit(f"    {name}: {n:,} bytes after the image, from offset {offset:,}")
            if len(after) > 20:
                self.status_update.emit(f"    …and {len(after) - 20:,} more")
        if getattr(self, '_png_compressed', 0):
            self.status_update.emit(
                f"{self._png_compressed:,} compressed PNG text chunk(s) (for example an AI image's "
                "prompt) decompressed and searched")

    def _search_on_threads(self, entries: list, patterns: list):
        """The fallback: this process's thread pool, one file per task."""
        reader = ZipReader(self.zip_path)

        def search_entry(entry):
            # the same per-file search as the worker processes (search_job)
            if self._stop.is_set():
                return []
            try:
                out, _bad, notes = keyword_scan.search_job(
                    self.zip_path, [entry], patterns, self._CTX_BYTES,
                    b64=self._b64, phone=self._phone)
            except OSError:
                return []
            self._png_after_end += notes['png_after_end']
            self._png_compressed += notes['png_compressed_text']
            return out[0][1] if out else []

        for entry, entry_results in reader.run_parallel(
                entries, search_entry, cancel_check=self._stop.is_set):
            yield 1, ([(entry[0], entry_results)] if entry_results else [])


# Moved to name_search.py (Qt-free, used in its own process); same names here.
from name_search import name_matches, _match_name_or_path  # noqa: E402,F401
import name_search  # noqa: E402


class NameSearchWorker(QThread):
    """Keyword Search over file and folder NAMES (2026-11-22): the last part
    of every path in the search's scope, files and folders, including
    unpacked archives and carved media (in the file list). A folder that
    matches by name is one hit. In Names & Paths, a query containing a
    slash in either direction searches partial paths. Results as the main
    worker's: (zip name, [(0, '[file name] ...' / '[folder name] ...')]).
    For a big case the matching runs in a process of its own (name_search);
    only its candidates are checked here."""

    results_found = Signal(str, list)
    finished      = Signal(int)

    def __init__(self, keyword: str, files, folders, resolve, skip_entry=None, parent=None,
                 *, include_path=None, full_path=False, is_folder=None, display_path=None,
                 display_map=None):
        super().__init__(parent)
        if full_path:
            keyword = keyword.replace('\\', '/')
        self._keyword = keyword
        self._match = name_matches(keyword)
        self._files, self._folders = files, folders
        self._resolve, self._skip = resolve, skip_entry
        self._include = include_path
        self._full_path = full_path and '/' in keyword
        self._is_folder = is_folder
        # display_map (container GUID -> bundle id) can go to the name-search
        # process; a display_path callable cannot, and keeps the match here
        self._display_map = display_map or None
        self._own_display = display_path is not None
        self._display_path = display_path or name_search.display_path_for(display_map)
        self._stop = threading.Event()
        self.visited = 0
        self.where = 'thread'        # 'process' when matched in its own process
        # *folders* may be a callable giving the list, called here in run():
        # the case's folder list (FastZipBrowser._all_folder_names) is
        # rebuilt after Process Case adds folders, 1.7 s on IOS17's 475k
        # folders, which froze the window at every first search after it
        # (v0.50.132 exe, 2026-12-08).
        self.total = len(files) + (0 if callable(folders) else len(folders))

    @property
    def was_stopped(self):
        return self._stop.is_set()

    def stop(self):
        self._stop.set()

    def run(self):
        """In the name-search process for a big case (on this thread,
        matching ~1M names shared Python's lock with the window and froze it
        up to 5.5 s on IOS17, 2026-12-08), else here."""
        self._hits = 0
        self._batch = []
        if callable(self._folders) and not name_search.is_layered(self._folders):
            self._folders = self._folders()
        self.total = len(self._files) + len(self._folders)
        sources = [('file name', self._files), ('folder name', self._folders)]
        done = False
        if self.total >= name_search.PROCESS_MIN_NAMES and not self._own_display:
            sent = []

            def found(piece):
                sent.append(1)
                self._take(piece)
            try:
                looked = name_search.find_in_process(
                    self._keyword, self._full_path, sources, self._display_map,
                    stop=self._stop.is_set, on_found=found)
                self.visited = self.total if looked is None else looked
                self.where = 'process'
                done = True
            except Exception as exc:
                import startup_log
                startup_log.message('warning', f"name search: no process ({type(exc).__name__}); "
                                               "matched on its thread")
                if sent:                 # results already out: never looked for twice
                    done = True
        if not done:
            def counted(paths):
                for p in paths:
                    self.visited += 1
                    yield p
            self._take(name_search.candidates(
                self._keyword, self._full_path,
                [(label, counted(paths)) for label, paths in sources],
                self._display_path, stop=self._stop.is_set))
        for n, h in self._batch:
            self.results_found.emit(n, h)
        self.finished.emit(self._hits)

    def _take(self, found) -> None:
        """The checks that need the window's objects, on the candidates."""
        for label, ui_path, matched_path, span in found:
            if self._include is not None and not self._include(ui_path):
                continue
            if label == 'file name' and self._is_folder is not None and self._is_folder(ui_path):
                continue
            zip_name = self._resolve(ui_path)
            if self._skip and self._skip(zip_name):
                continue
            a, b = span
            start = 0 if self._full_path else matched_path.rfind('/') + 1
            context = f'[{label}] {matched_path[start:a]}[{matched_path[a:b]}]{matched_path[b:]}'
            self._batch.append((zip_name, [(0, context)]))
            self._hits += 1
            if len(self._batch) >= 200:
                for n, h in self._batch:
                    self.results_found.emit(n, h)
                self._batch = []


# ── NestedArchiveSearchWorker ─────────────────────────────────────────────────

class NestedArchiveSearchWorker(QThread):
    """Search entries inside repacked nested archive ZIPs for a keyword.

    result_found carries five arguments so the click handler can reopen
    the exact entry from the stored ZIP, not from the FFS zip.
    """

    result_found = Signal(str, int, str, str, str)  # (virtual_ui_path, offset, context, stored_path, entry_path)
    progress     = Signal(int, int)                  # (done, total)
    finished     = Signal(int, int, int)             # (hits, files_done, files_total)

    _CTX_BYTES = 40

    def __init__(self, nested_archive_map: dict, keyword: str, base64: bool = True,
                 parent=None):
        super().__init__(parent)
        self._map      = nested_archive_map
        self._stop     = threading.Event()
        self._patterns: list = _make_patterns(keyword)
        self._b64: list = keyword_scan.make_base64_patterns(keyword) if base64 else []
        self._phone: list = keyword_scan.make_phone_patterns(keyword)

    def stop(self):
        self._stop.set()

    def run(self):
        # Build the work list from the already-loaded entries dict (avoids
        # reopening every stored ZIP just to enumerate filenames).
        all_entries: list[tuple[str, str, str]] = []
        for archive_ui_path, arch in self._map.items():
            for e in arch.get('entries', []):
                ep = e.get('entry_path', '') if isinstance(e, dict) else str(e)
                if ep and not ep.endswith('/'):
                    all_entries.append((archive_ui_path, arch['stored_path'], ep))

        total = len(all_entries)
        self.progress.emit(0, total)
        hits = done = 0
        pace = off_window.Pace()

        def _report():
            if pace.due(done, total):
                self.progress.emit(done, total)

        for archive_ui_path, stored_path, entry_path in all_entries:
            if self._stop.is_set():
                break
            data = read_nested_entry(stored_path, entry_path)
            if data is None:
                done += 1
                _report()
                continue

            vpath = f"{archive_ui_path}/{entry_path}"
            # Same matching as the main archive search, base64 included.
            for idx, context in keyword_scan.search_blocks(
                    [data], self._patterns, self._CTX_BYTES, self._b64, self._phone):
                hits += 1
                self.result_found.emit(vpath, idx, context, stored_path, entry_path)
            done += 1
            _report()

        self.finished.emit(hits, done, total)


class LevelDbSearchWorker(QThread):
    """Search casecache.db's leveldb_search_index table (built by
    FastZipBrowser._index_leveldb_folders_batched, via
    leveldb_viewer.index_leveldb_folder_for_search) for a keyword — a
    THIRD, parallel search pass alongside KeywordSearchWorker (the real
    archive's own physical bytes) and NestedArchiveSearchWorker (extracted
    nested archives), added 2026-09-19 specifically because Keyword
    Search otherwise has zero visibility into decoded LevelDB/IndexedDB
    content — confirmed directly by reading this file before building
    anything, not assumed: nothing here ever referenced folder_map/
    _nested_virtual_paths/_leveldb_folder_map. A real deserialized
    IndexedDB value, or a Chrome DOM-Storage value re-encoded from
    UTF-16LE for display, is frequently not a literal byte substring of
    the raw archive file at all — the main archive-wide search can never
    find it no matter how thoroughly it scans.

    A pure local SQLite read — no zip/network I/O at all — so running
    the actual SEARCH QUERY on a background QThread is safe and
    unremarkable here: a fresh sqlite3 connection, never
    touching the GUI's own shared zip reader.

    result_found carries (folder_ui_path, record_index, offset_in_text,
    context, display_name, content_type) — enough for
    _on_leveldb_search_result to both render the hit (folder/
    display_name/context, the exact same tree/columns an ordinary hit
    already uses) and, later, resolve it back to the exact real record
    for the "Show Record in File Browser" context-menu action —
    folder_ui_path + record_index is the same stable identifier
    _leveldb_folder_map's own 'record_vpaths' list is already keyed by,
    so no second identifier scheme was needed."""

    result_found = Signal(str, int, int, str, str, str)
    # (folder_ui_path, record_index, offset_in_text, context, display_name, content_type)
    progress = Signal(int, int)
    finished = Signal(int)   # total hits

    _CTX_CHARS = 40

    def __init__(self, case_dir: str, keyword: str, path_prefix: str | None = None, parent=None,
                 *, include_path=None):
        super().__init__(parent)
        self._case_dir   = case_dir
        self._keyword    = keyword
        self._path_prefix = path_prefix   # e.g. 'data/data/' for the App Data scope
        self._include_path = include_path
        self._stop       = threading.Event()

    def stop(self):
        self._stop.set()

    @staticmethod
    def _escape_like(term: str) -> str:
        """Escape SQL LIKE wildcards in a user-typed search term — a
        literal '%'/'_' the examiner actually searched for must match
        itself, never act as a wildcard (confirmed necessary: this
        project's own real Local Storage records include keys like
        'Mon, 29 Jan 2024 21:10:23 GMT'-style values where a literal
        search would otherwise silently over-match)."""
        return term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')

    def run(self):
        if not self._case_dir or not self._keyword:
            self.finished.emit(0)
            return
        try:
            db = _open_cache_db(self._case_dir)
        except Exception:
            self.finished.emit(0)
            return
        try:
            pattern = f'%{self._escape_like(self._keyword)}%'
            if self._path_prefix:
                rows = db.execute(
                    "SELECT folder_ui_path, record_index, display_name, searchable_text, content_type "
                    "FROM leveldb_search_index "
                    "WHERE record_index >= 0 AND searchable_text LIKE ? ESCAPE '\\' "
                    "AND folder_ui_path LIKE ?",
                    (pattern, self._escape_like(self._path_prefix) + '%'),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT folder_ui_path, record_index, display_name, searchable_text, content_type "
                    "FROM leveldb_search_index "
                    "WHERE record_index >= 0 AND searchable_text LIKE ? ESCAPE '\\'",
                    (pattern,),
                ).fetchall()
        except Exception:
            rows = []
        finally:
            db.close()

        if self._include_path is not None:
            rows = [row for row in rows if self._include_path(row[0])]
        total = len(rows)
        self.progress.emit(0, total)
        pace = off_window.Pace()
        term_lower = self._keyword.lower()
        term_len   = len(self._keyword)
        hits = 0
        for done, (folder_ui_path, record_index, display_name, text, content_type) in enumerate(rows, 1):
            if self._stop.is_set():
                break
            text_lower = text.lower()
            start = 0
            while True:
                idx = text_lower.find(term_lower, start)
                if idx == -1:
                    break
                ctx_start = max(0, idx - self._CTX_CHARS)
                ctx_end   = min(len(text), idx + term_len + self._CTX_CHARS)
                context = (text[ctx_start:idx] + '[' + text[idx:idx + term_len] + ']'
                           + text[idx + term_len:ctx_end])
                hits += 1
                self.result_found.emit(folder_ui_path, record_index, idx, context,
                                       display_name, content_type or '')
                start = idx + term_len
            if pace.due(done, total):
                self.progress.emit(done, total)
        self.finished.emit(hits)


# ── Bulk SQL/WAL hit discovery ────────────────────────────────────────────────
# See TODO.md item 1 for the full three-constraint design this implements:
# after a keyword search finishes, offer to bulk-run "Interpret as SQL
# Record" over every hit whose own file is a real SQLite/WAL file — never
# eagerly for a hit the examiner hasn't asked about, and never at the cost
# of reading real bytes off every hit file just to build the offer.

# Deliberately a small, LOCAL copy of ffs-explorer.py's own DATABASE_
# EXTENSIONS/WAL-suffix check, not an import from it — app/ modules never
# import from the top-level script, per this project's own standing
# convention (see ffs-explorer.py's Conventions section).
_SQL_DB_EXTENSIONS = {'.db', '.sqlite', '.sqlite3', '.db3'}


def _looks_like_sqlite_by_name(name: str) -> bool:
    """Cheap, free (no I/O) check: does this filename's own extension
    already suggest a SQLite base file or WAL/SHM sidecar? The first,
    free layer of the three this feature's discovery pass tries in
    order — extension, then this case's own already-computed header_
    types cache, then (only if still genuinely unresolved) a real header
    byte read. Most real hit files carry a self-describing extension,
    same reasoning as app_intelligence.find_evidence_databases's own
    "Row-merge + magic-byte fallback" this mirrors."""
    lower = name.lower()
    if lower.endswith(('-wal', '-shm')):
        return True
    return os.path.splitext(lower)[1] in _SQL_DB_EXTENSIONS


class SqlHitDiscoveryWorker(QThread):
    """Background pass, run once after a keyword search finishes: for
    each DISTINCT hit file (never per-hit — many hits commonly land in
    the same file), determine whether it's a SQLite base file or WAL
    sidecar. Extension-first (free) → this case's own already-loaded
    header_types cache (free, main-archive hits only — a nested-archive
    entry has no ui_path in that cache's own space) → a real header
    byte-peek ONLY for a file still genuinely unresolved after both.

    A magic-byte check here is a classification heuristic, not an
    integrity guarantee — a deliberately altered/corrupted header could
    make a real SQLite/WAL file silently NOT count toward the offer this
    feeds; stated here, not just in TODO.md, since this is the one place
    that limitation actually matters. The reverse (a forged header
    falsely counting a non-database file) is lower-stakes — it only
    costs one interpretation attempt, which already fails cleanly as
    `not_sqlite`.

    *files* is a list of dicts: {'key', 'name', 'physical', 'stored_path',
    'entry_path'} — one per distinct hit file, 'key' matching
    FastZipBrowser._search_file_items' own dict key. Emits done({key:
    bool}) — True means "interpret this file's hits.\""""
    done = Signal(dict)

    def __init__(self, zip_path: str, case_dir: str | None,
                 header_type_overrides: dict, files: list[dict], parent=None):
        super().__init__(parent)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._header_type_overrides = header_type_overrides
        self._files = files

    def run(self):
        results: dict = {}
        # Deliberately NO raw-zipfile fallback here, per this project's
        # own standing Convention ("Never read the MAIN FFS archive via
        # raw zipfile.ZipFile(...)/.read(name) directly" — neither of
        # that rule's two narrow exceptions applies to this worker) and
        # direct instruction. A main-archive byte-peek simply doesn't run
        # (that file's own extension/cache result stands) when the local
        # .zcd isn't available — z stays None and _peek_header's own
        # `if z is None: return None` already handles that path. This
        # never actually costs real coverage in practice: a keyword
        # search — the only thing that ever constructs this worker — can
        # only run once the case has fully loaded, and .zcd creation is
        # the very first step of that load (ZipMetadataWorker.run(),
        # before metadata_ready even fires), so by the time this worker
        # exists at all the .zcd is already guaranteed to exist.
        infos = _zcd_load(self._zip_path, self._case_dir) if self._case_dir else None
        z = CachedZipView(self._zip_path, infos) if infos is not None else None
        reader = ZipReader(self._zip_path)
        for f in self._files:
            try:
                results[f['key']] = self._resolve_one(f, z, reader)
            except Exception:
                results[f['key']] = False
        self.done.emit(results)

    def _resolve_one(self, f: dict, z, reader: ZipReader) -> bool:
        if _looks_like_sqlite_by_name(f['name']):
            return True
        if not f['stored_path']:
            cached = self._header_type_overrides.get(f['physical'])
            if cached == 'Database':
                return True
            if cached is not None:
                # Confidently something else already (e.g. this case's own
                # header scan already classified it as 'Picture') — no
                # need to spend a byte read confirming a negative.
                return False
        header = self._peek_header(f, z, reader)
        if not header:
            return False
        return (header[:16] == b'SQLite format 3\x00' or
                header[:4] in (b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83'))

    def _peek_header(self, f: dict, z, reader: ZipReader) -> bytes | None:
        if f['stored_path'] and f['entry_path']:
            # Nested archive: always an already-extracted local file (see
            # nested_archive.py's own Conventions entry) — no zip_cd_cache
            # offset applies here at all; read_nested_entry has no
            # partial-read option, so this reads the whole entry. Nested
            # entries are typically small local files, unlike the
            # network-hosted-main-archive case the offset path below is
            # specifically there to avoid downloading in full.
            data = read_nested_entry(f['stored_path'], f['entry_path'])
            return data[:16] if data else None
        if z is None or not f['physical']:
            return None
        try:
            info = z.getinfo(f['physical'])
            offsets = _compute_data_offsets(self._zip_path, [info])
            data_offset = offsets.get(info.filename)
            if data_offset is None:
                return None
            return reader.read_at(data_offset, 16, max_bytes=16)
        except Exception:
            return None


class BulkSqlInterpretProgressDialog(QDialog):
    """Modal progress dialog for bulk "Interpret as SQL Record" — same
    visual convention as SearchProgressDialog above (label + QProgressBar
    + Cancel), not QProgressDialog, for consistency with this file's own
    existing dialog style. Cancelling stops queuing further hits — an
    already-running SqlHitInterpretWorker isn't interrupted mid-flight
    (that worker has no cancellation support today), it's just the last
    one started."""

    cancelled = Signal()

    def __init__(self, total: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Interpreting SQL/WAL Hits")
        self.setModal(True)
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        self._label = QLabel(f"Interpreting hit 1 of {total:,}…" if total else "")
        layout.addWidget(self._label)
        self._bar = QProgressBar()
        self._bar.setRange(0, total)
        layout.addWidget(self._bar)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.clicked.connect(self._on_button)
        btn_row.addWidget(self._cancel_btn)
        layout.addLayout(btn_row)
        self._finished = False
        self._cancel_requested = False

    def _on_button(self):
        # Once finished the button reads "Close" and closes the dialog. It
        # used to emit `cancelled` in every state, so "Close" did nothing.
        if self._finished:
            self.accept()
            return
        self._request_cancel()

    def _request_cancel(self):
        if self._cancel_requested:
            return
        self._cancel_requested = True
        self._cancel_btn.setEnabled(False)
        self._label.setText("Cancelling — finishing the hit in progress…")
        self.cancelled.emit()

    def reject(self):
        # Title-bar X / Esc while running: stop queuing hits too, so the
        # run never carries on behind a dialog the examiner has closed.
        if not self._finished:
            self._request_cancel()
        super().reject()

    def update_progress(self, done: int, total: int):
        if self._cancel_requested:
            return
        self._bar.setValue(done)
        if done < total:
            self._label.setText(f"Interpreting hit {done + 1:,} of {total:,}…")
        else:
            self._label.setText("Finishing…")

    def mark_finished(self, done: int, total: int | None = None):
        self._finished = True
        self._bar.setValue(done)
        hits = f"{done:,} hit{'s' if done != 1 else ''}"
        if total is not None and done < total:
            self._label.setText(f"Cancelled — interpreted {hits} of {total:,}.")
        else:
            self._label.setText(f"Done — interpreted {hits}.")
        self._cancel_btn.setText("Close")
        self._cancel_btn.setEnabled(True)


# ── SqlHitInterpretWorker ─────────────────────────────────────────────────────

class SqlHitInterpretWorker(QThread):
    """Background computation for "Interpret as SQL Record" — a Keyword
    Search hit's file may be a SQLite database, in which case the hit's
    own byte offset can be attributed to a specific table/rowid (and,
    best-effort, column) via sqlite_carve.locate_offset, then further
    resolved to either an existing artifact report's own row (the
    common, most useful case) or a live-but-unsupported row shown with
    its real PRAGMA table_info column names. See CLAUDE.md's
    `locate_offset` Conventions entry for the byte-level mechanism this
    builds on, and TODO.md item 1 for the feature this implements.

    Never touches any GUI object — reads its own archive bytes fresh
    (same "workers own their own reader, never share the GUI's cached
    zip handle" convention KeywordSearchWorker/NestedArchiveSearchWorker
    already establish in this file) and opens caseresults.db via its own
    short-lived connection. Emits exactly one `finished(dict)` — never
    raises, any failure surfaces as a `{'kind': 'error', ...}` result
    rather than crashing the worker silently.
    """

    finished = Signal(dict)

    def __init__(self, zip_path: str, case_dir: str, offset: int,
                 physical: str | None, stored_path: str | None, entry_path: str | None,
                 hit_ui_path: str, guid_to_bundle: dict, adapter, zip_names,
                 platform: str, parent=None):
        super().__init__(parent)
        self.zip_path       = zip_path
        self.case_dir       = case_dir
        self.offset         = offset
        self.physical       = physical
        self.stored_path    = stored_path
        self.entry_path     = entry_path
        self.hit_ui_path    = hit_ui_path
        self.guid_to_bundle = guid_to_bundle
        self.adapter        = adapter
        self.zip_names      = zip_names
        self.platform       = platform

    def _read_raw_bytes(self, physical_override: str | None = None) -> bytes | None:
        """Read this hit's own file, or — when *physical_override* is
        given — an arbitrary OTHER main-archive path (used to read the
        sibling BASE `.db` file's bytes for a WAL hit, see run()'s own
        WAL branch below; a WAL sidecar's own schema-less content means
        the base file has to be read too, and that's always a plain
        main-archive path, never inside a nested archive — the same
        scoping `_interpret_search_hit_as_sql`'s own `hit_ui_path`
        derivation already applies)."""
        if physical_override is not None:
            physical = physical_override
        elif self.stored_path and self.entry_path:
            return read_nested_entry(self.stored_path, self.entry_path)
        else:
            physical = self.physical
        if not physical:
            return None
        try:
            # No raw-zipfile fallback on the main archive here either
            # (see SqlHitDiscoveryWorker.run()'s own comment for the
            # full reasoning) — a search hit can only exist once the
            # case has fully loaded, and .zcd creation is the very first
            # step of that load, so it's already guaranteed present by
            # the time any hit could be interpreted at all. `infos is
            # None` (case_dir unset, e.g. no case folder at all) falls
            # through to the existing `except Exception: return None`
            # below via CachedZipView(None) failing its own getinfo,
            # same honest "couldn't read it" outcome as every other
            # failure this method already handles this way.
            infos = _zcd_load(self.zip_path, self.case_dir) if self.case_dir else None
            zf = CachedZipView(self.zip_path, infos)
            zinfo = zf.getinfo(physical)
            entry = ZipEntry(self.zip_path, physical, zinfo)
            return entry.read()
        except Exception:
            return None

    def _find_report_match(self, table: str, rowid: int) -> dict | None:
        """First loaded parser whose SQL-backed record_source declares
        *table* against the SAME file this hit is in, whose report
        already has a row citing *rowid* — or None. Deliberately only
        matches a FIXED `table` entry (never a per-row `table_field`
        one — there's no live row here to read that field from), and
        stops at the first match rather than trying to rank several —
        a documented, narrow v1 scope, not an oversight."""
        from artifact_runner import list_artifacts, resolve_module_file_ui_path
        from artifact_db import list_completed_artifacts

        try:
            with closing(_open_results_db(self.case_dir)) as case_conn:
                completed = set(list_completed_artifacts(case_conn))
                for script_name, mod in list_artifacts(self.platform):
                    if script_name not in completed:
                        continue
                    raw_rs = getattr(mod, 'record_source', None)
                    if not raw_rs:
                        continue
                    entries = raw_rs if isinstance(raw_rs, list) else [raw_rs]
                    for entry in entries:
                        if 'table' not in entry or entry.get('table') != table:
                            continue
                        file_key = entry.get('file_key')
                        if not file_key:
                            continue
                        try:
                            ui_path = resolve_module_file_ui_path(
                                mod, file_key, self.guid_to_bundle,
                                adapter=self.adapter, zip_names=self.zip_names)
                        except Exception:
                            continue
                        if ui_path != self.hit_ui_path:
                            continue
                        rowid_fields = entry.get('rowid_fields') or []
                        if not rowid_fields:
                            continue
                        table_name = f"artifact_{script_name}"
                        for field in rowid_fields:
                            try:
                                # rowid AS "_report_rowid" -- the SAME
                                # implicit SQLite rowid ArtifactTableModel's
                                # own DB mode keys its rows by (see
                                # _art_show_report's `SELECT rowid FROM
                                # ... ORDER BY rowid`), captured here so a
                                # caller can jump the Artifact Viewer
                                # straight to this exact row instead of
                                # only naming the report (see
                                # ArtifactViewerMixin._art_jump_to_report_row).
                                # Selected as its own aliased column, not
                                # mixed into `row` below, so it never shows
                                # up as a spurious extra field in the
                                # rendered result.
                                cursor = case_conn.execute(
                                    f'SELECT rowid AS "_report_rowid", * FROM "{table_name}" '
                                    f'WHERE "{field}" = ?', (str(rowid),))
                                row = cursor.fetchone()
                            except Exception:
                                row = None
                            if row is not None:
                                cols = [d[0] for d in cursor.description]
                                row_dict = dict(zip(cols, row))
                                report_rowid = row_dict.pop('_report_rowid')
                                report_name = getattr(mod, 'name', script_name)
                                return {
                                    'kind':          'report',
                                    'script_name':   script_name,
                                    'report_name':   report_name,
                                    'row':           row_dict,
                                    'report_rowid':  report_rowid,
                                }
        except Exception:
            pass
        return None

    def _get_page_map(self, raw: bytes, ui_path: str | None = None):
        """The page-ownership map locate_offset/identify_structure both
        consult (see sqlite_carve.build_page_map's own docstring) —
        loaded from casecache.db's `evidence_page_map` table when a
        previous interpretation (this session or any earlier one, same
        case) already built it for this exact file, built and saved
        fresh on a miss. *ui_path* defaults to `self.hit_ui_path` (the
        hit's own file); a WAL hit passes the SIBLING BASE file's own
        ui_path instead, so its page map is cached/shared under the
        base file's own identity -- the natural key, and one a later
        ordinary (non-WAL) hit in that same base file benefits from too.
        Skipped entirely when no ui_path applies at all (a nested-archive
        hit — see _interpret_search_hit_as_sql's own comment on why a
        nested entry has no ui_path in the main archive's own space to
        key a cache entry by); build_page_map still runs, just without
        persistence, identical to every file's very first interpretation."""
        import sqlite_carve
        key = ui_path if ui_path is not None else self.hit_ui_path
        if not key or not self.case_dir:
            return sqlite_carve.build_page_map(raw)
        try:
            with closing(_open_cache_db(self.case_dir)) as cache_conn:
                cached = load_evidence_page_map(cache_conn, key)
                if cached is not None:
                    return cached
                page_map = sqlite_carve.build_page_map(raw)
                if page_map is not None:
                    save_evidence_page_map(cache_conn, key, page_map)
                return page_map
        except Exception:
            # Caching is a pure optimization -- any failure here (a
            # locked/corrupt casecache.db, an unexpected exception) must
            # never block the interpretation itself, only its speed.
            return sqlite_carve.build_page_map(raw)

    def _run_wal(self, wal_raw: bytes):
        """WAL-file counterpart of run()'s own base-file path — see
        sqlite_carve.locate_wal_offset/identify_wal_structure's own
        docstrings and CLAUDE.md's Conventions entry for why a WAL hit
        needs the sibling BASE file's own schema/page map rather than
        being self-sufficient the way a base-file hit is. Deliberately
        does NOT attempt _find_report_match for a WAL-sourced row (see
        TODO.md) — cross-referencing a row that may be historical or
        genuinely deleted against a report built from a LIVE query is a
        materially different, riskier claim than the base-file "live row
        covered by this report" case, so a WAL hit always reports as its
        own `wal_row` kind, never silently folded into `report`/`live`."""
        import struct
        import sqlite_carve

        # Scoped to main-archive WAL hits only, matching hit_ui_path's
        # own scoping in _interpret_search_hit_as_sql -- a nested-archive
        # entry has no ui_path in the main archive's own space to derive
        # a sibling base file's identity from.
        if self.stored_path or not self.physical or not self.physical.endswith('-wal'):
            self.finished.emit({'kind': 'not_sqlite'})
            return

        base_physical = self.physical[:-len('-wal')]
        base_raw = self._read_raw_bytes(physical_override=base_physical)
        if base_raw is None or base_raw[:16] != b'SQLite format 3\x00':
            self.finished.emit({'kind': 'error',
                                'message': "Could not read this WAL file's sibling base database"})
            return

        try:
            wal_page_size = struct.unpack('>I', wal_raw[8:12])[0]
        except Exception:
            self.finished.emit({'kind': 'error', 'message': 'Malformed WAL header'})
            return

        try:
            base_header = sqlite_carve.parse_db_header(base_raw)
        except Exception:
            base_header = {}
        reserved_bytes = base_header.get('reserved_bytes', 0)

        base_ui_path = (self.hit_ui_path[:-len('-wal')]
                       if self.hit_ui_path and self.hit_ui_path.endswith('-wal') else None)
        base_page_map = self._get_page_map(base_raw, ui_path=base_ui_path)
        if base_page_map is None:
            self.finished.emit({'kind': 'error',
                                'message': "Could not read the base database's schema"})
            return

        # Reuses sqlite_carve's own shared _readonly_connection (added
        # 2026-09-25) instead of this function's former hand-rolled
        # write-a-temp-file/connect/remove block -- the identical pattern
        # that helper replaced at six call sites inside sqlite_carve.py
        # itself, for the identical reason: base_raw here is, BY
        # DEFINITION, a WAL-mode-flagged database (that's what having a
        # real -wal sidecar to interpret at all means), so this was
        # writing a full copy of it to disk on every single "Interpret as
        # SQL Record" click on a WAL hit -- see that helper's own
        # docstring for the real AV-interception/disk-I/O reasoning, and
        # its own real WAL-mode fix (deserialize() alone silently fails
        # on a WAL-mode header) which applies here for exactly the same
        # reason it does inside sqlite_carve.py.
        try:
            with sqlite_carve._readonly_connection(base_raw) as base_conn:
                loc = sqlite_carve.locate_wal_offset(
                    wal_raw, self.offset, wal_page_size, base_page_map, base_conn,
                    reserved_bytes=reserved_bytes)
                if loc is None:
                    structure = sqlite_carve.identify_wal_structure(
                        wal_raw, self.offset, wal_page_size, base_page_map, base_conn=base_conn)
                    self.finished.emit({'kind': 'unresolved', 'structure': structure})
                    return

                self.finished.emit({
                    'kind':             'wal_row',
                    'table':            loc['table'],
                    'rowid':            loc['rowid'],
                    'row':              loc.get('row_values') or {},
                    'column_name':      loc.get('column_name'),
                    'wal_frame_index':  loc.get('wal_frame_index'),
                })
        except Exception:
            self.finished.emit({'kind': 'error',
                                'message': "Could not open this WAL file's sibling base database"})

    def run(self):
        raw = self._read_raw_bytes()
        if raw is None:
            self.finished.emit({'kind': 'error', 'message': 'Could not read this file'})
            return
        # A WAL sidecar's own magic bytes are NOT "SQLite format 3\x00" —
        # checked first, as its own real case, rather than falling
        # through to the generic not_sqlite negative below (see _run_wal
        # and CLAUDE.md's Conventions entry for why this needed its own
        # separate handling: no schema of its own to resolve against).
        if raw[:4] in (b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83'):
            self._run_wal(raw)
            return
        if raw[:16] != b'SQLite format 3\x00':
            self.finished.emit({'kind': 'not_sqlite'})
            return

        import sqlite_carve
        page_map = self._get_page_map(raw)
        loc = sqlite_carve.locate_offset(raw, self.offset, page_map=page_map)
        if loc is None:
            # Not a live table row -- but that doesn't mean "somewhere in
            # the db" is the best this can say. identify_structure names
            # the actual on-disk structure (an index, the schema table
            # itself, the freelist, the file header, ...) whenever it can
            # tell — see its own docstring and CLAUDE.md's Conventions
            # entry for the real ServiceLogin/urls_url_index case this
            # was built to stop flattening into a generic negative.
            structure = sqlite_carve.identify_structure(raw, self.offset, page_map=page_map)
            self.finished.emit({'kind': 'unresolved', 'structure': structure})
            return

        table, rowid = loc['table'], loc['rowid']

        report_match = self._find_report_match(table, rowid)
        if report_match is not None:
            self.finished.emit(report_match)
            return

        live = sqlite_carve.read_live_row(raw, table, rowid)
        if live is None:
            # locate_offset already confirmed this rowid is live -- a
            # failure here means something narrower went wrong (e.g. a
            # column value sqlite3 itself can't decode), not that the
            # row doesn't exist -- report it honestly as such rather
            # than silently falling back to "unresolved".
            self.finished.emit({'kind': 'error', 'message':
                                f'Found live row {table}.rowid={rowid} but could not read its values'})
            return
        columns, values = live
        self.finished.emit({
            'kind':         'live',
            'table':        table,
            'rowid':        rowid,
            'row':          dict(zip(columns, values)),
            'column_name':  loc.get('column_name'),
        })


# ── DbSearchLoader ────────────────────────────────────────────────────────────

class DbSearchLoader(QThread):
    """Fetch cached search results from the DB on a background thread.

    Emits rows_ready in batches of BATCH_SIZE so the UI can insert them
    incrementally without blocking the main thread."""

    rows_ready = Signal(list)   # list of (filename, offset, context)
    finished   = Signal(int)    # total rows fetched

    BATCH_SIZE = 200

    def __init__(self, case_dir: str, term: str, parent=None):
        super().__init__(parent)
        self._case_dir = case_dir
        self._term     = term

    def run(self):
        try:
            _wait_results_db_writes()   # a search's hits may still be saving
            with closing(_open_results_db(self._case_dir)) as db:
                rows = db.execute(
                    'SELECT r.filename, r.offset, r.context '
                    'FROM search_results r '
                    'JOIN search_index i ON r.term_id = i.id '
                    'WHERE i.keyword=? '
                    'ORDER BY r.rowid',
                    (self._term,)
                ).fetchall()
        except Exception:
            self.finished.emit(0)
            return

        for batch in batched(rows, self.BATCH_SIZE):
            self.rows_ready.emit(list(batch))

        self.finished.emit(len(rows))


# ── DbRecentLoader ────────────────────────────────────────────────────────────

class DbRecentLoader(QThread):
    """Load recent search terms for a case dir on a background thread."""

    loaded = Signal(list)   # list[str] of terms

    def __init__(self, case_dir: str, parent=None):
        super().__init__(parent)
        self._case_dir = case_dir

    def run(self):
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                terms = [r[0] for r in db.execute(
                    'SELECT keyword FROM search_index ORDER BY used_at DESC LIMIT 20')]
        except Exception:
            terms = []
        self.loaded.emit(terms)


# ── SearchProgressDialog ──────────────────────────────────────────────────────

class SearchProgressDialog(QDialog):
    """Modal progress dialog shown during a keyword search."""

    cancelled = Signal()

    def __init__(self, term: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Keyword Search")
        self.setModal(True)
        self.setMinimumWidth(480)
        self.setMinimumHeight(260)
        self._interrupted = False

        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.addWidget(QLabel(f"<b>Searching for:</b> {term}"))

        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setFixedHeight(100)
        self._log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self._log)

        self._progress_label = QLabel("Starting…")
        layout.addWidget(self._progress_label)

        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        layout.addWidget(self._bar)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._cancel_btn)
        layout.addLayout(btn_row)

    def append_status(self, text: str):
        self._log.appendPlainText(text)
        self._log.verticalScrollBar().setValue(self._log.verticalScrollBar().maximum())

    def update_progress(self, done: int, total: int, hits: int):
        self._last_progress = (done, total)
        if self._bar.maximum() != total:
            self._bar.setRange(0, total)
        self._bar.setValue(done)
        self._progress_label.setText(
            f"Checked {done:,} / {total:,} files  |  "
            f"hits in {hits:,} file{'s' if hits != 1 else ''} so far")

    def update_hit_count(self, hits: int):
        """Refresh just the 'hits so far' portion of the progress label —
        added 2026-09-20 for the nested-archive/LevelDB search passes,
        which have their own real progress but not in the same units as
        the main worker's file-scan count that drives the progress BAR
        (entries scanned / LevelDB rows checked vs. files scanned) — so
        this keeps whatever "Checked X / Y files" prefix update_progress
        last set (self._last_progress, tracked explicitly rather than
        parsed back out of the label's own text) and only replaces the
        hit-count suffix."""
        done_total = getattr(self, '_last_progress', None)
        if done_total is not None:
            done, total = done_total
            self._progress_label.setText(
                f"Checked {done:,} / {total:,} files  |  "
                f"hits in {hits:,} file{'s' if hits != 1 else ''} so far")
        else:
            self._progress_label.setText(
                f"hits in {hits:,} file{'s' if hits != 1 else ''} so far")

    def mark_finished(self, n_files: int, total_hits: int):
        if self._bar.maximum() == 0:
            self._bar.setRange(0, 1)
        self._bar.setValue(self._bar.maximum())
        self._progress_label.setText(
            f"Complete — {total_hits:,} hit{'s' if total_hits != 1 else ''} "
            f"across {n_files:,} file{'s' if n_files != 1 else ''}")
        self._cancel_btn.setText("Close")

    def mark_interrupted(self, n_files: int):
        self._interrupted = True
        if self._bar.maximum() == 0:
            self._bar.setRange(0, 1)
            self._bar.setValue(0)
        self._progress_label.setText(
            f"Partial search — interrupted  "
            f"({n_files:,} file{'s' if n_files != 1 else ''} with hits)")
        self._cancel_btn.setText("Close")

    @property
    def was_interrupted(self) -> bool:
        return self._interrupted

    def _on_cancel(self):
        if self._cancel_btn.text() == "Close":
            self.accept()
        else:
            self.cancelled.emit()

    def closeEvent(self, event):
        if self._cancel_btn.text() not in ("Close",):
            self.cancelled.emit()
            event.ignore()
        else:
            super().closeEvent(event)


# ── Mixin ─────────────────────────────────────────────────────────────────────

class KeywordSearchMixin(SearchAllMixin, UnifiedLogSearchMixin, ReportSearchMixin, RecordBookmarkMixin):
    """Methods and setup for the keyword-search tab.

    Designed to be mixed into FastZipBrowser (QMainWindow).
    Accesses instance attributes set by FastZipBrowser.__init__ and _setup_search_tab.
    """

    def _setup_search_tab(self) -> QWidget:
        """Build the keyword-search tab widget and initialise all search instance state.
        Returns the tab QWidget to be added to center_tabs."""
        self._search_worker: KeywordSearchWorker | None = None
        self._nested_search_worker: NestedArchiveSearchWorker | None = None
        self._leveldb_search_worker: LevelDbSearchWorker | None = None
        # Real bug found and fixed 2026-09-20, by direct user report: the
        # search-complete message and the "N hits" total shown at the end
        # used to come ONLY from KeywordSearchWorker's own finished signal
        # — a real LevelDB hit (often the ONLY place a match exists at
        # all, since a UTF-16LE-encoded Chrome value re-decoded to UTF-8
        # for search never matches its own raw on-disk bytes) could finish
        # arriving AFTER the dialog had already declared "0 hits" and
        # re-enabled the search button. _search_hit_count is now
        # incremented by every one of the three result handlers
        # (_on_search_result/_on_nested_search_result/
        # _on_leveldb_search_result) — a true combined total, not any one
        # worker's own count — and _search_pending_workers tracks which
        # of the (up to three) workers actually started for THIS search,
        # so the real "search complete" finalization
        # (_finalize_search_results) only runs once every one of them has
        # genuinely finished, never just the first (usually fastest) one.
        self._search_hit_count: int = 0
        self._search_pending_workers: set[str] = set()
        self._search_main_finish_stats: tuple | None = None
        self._db_loader: DbSearchLoader | None = None
        self._db_loader_term: str = ""
        self._db_loader_db_key: str = ""
        self._current_search_db_key: str = ""
        self._recent_loader: DbRecentLoader | None = None
        self._search_progress_dlg: SearchProgressDialog | None = None
        self._pending_db_hits: list[tuple] = []
        self._live_hit_buffer: list[tuple] = []
        self._live_hit_flush_scheduled = False
        self._search_incomplete:  bool = False
        self._search_incomplete_files: tuple[int,int] = (0, 0)  # (done, total)
        self._search_folder_items: dict[str, QStandardItem] = {}
        self._search_file_items:   dict[str, QStandardItem] = {}
        self._search_flat_results = False
        self._search_names_results = False
        self._search_layout_cache = {}
        self._search_reset_hit_store()
        self._recent_searches: list = []
        self._current_scope_ui_paths: list | None = None

        search_tab = QWidget()
        search_tab_layout = QVBoxLayout(search_tab)
        search_tab_layout.setContentsMargins(4, 4, 4, 4)
        search_tab_layout.setSpacing(4)

        search_ctrl = QHBoxLayout()
        self.search_recent_combo = QComboBox()
        self.search_recent_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.search_recent_combo.setMinimumContentsLength(20)
        self.search_recent_combo.setMaximumWidth(260)
        self.search_recent_combo.setToolTip("Recent searches")
        self.search_field = QLineEdit()
        self.search_field.setPlaceholderText("Enter keyword…")
        self.search_field.returnPressed.connect(self._start_keyword_search)
        self.search_btn = QPushButton("Search")
        self.search_btn.setFixedWidth(80)
        self.search_btn.clicked.connect(self._start_keyword_search)
        self.search_stop_btn = QPushButton("Stop")
        self.search_stop_btn.setFixedWidth(60)
        self.search_stop_btn.setEnabled(False)
        self.search_stop_btn.clicked.connect(self._cancel_keyword_search)
        self.search_status = QLabel("No search running")
        self.search_scope_combo = QComboBox()
        self.search_scope_combo.setMinimumWidth(160)
        self._refresh_search_scope_combo()
        self.search_mode_combo = QComboBox()
        self.search_mode_combo.addItem("Keyword", userData="keyword")
        self.search_mode_combo.addItem("Names & Paths", userData="names")
        self.search_mode_combo.addItem("Unified Log", userData="unified_log")
        self.search_mode_combo.addItem("Reports", userData="reports")
        self.search_mode_combo.addItem("Search All", userData="all")
        self.search_mode_combo.setToolTip(
            "Keyword searches file contents. Names & Paths looks up files "
            "and folders without reading their contents. Use either / or \\ for a partial path. "
            "Unified Log searches the decoded log messages (names, GUIDs, bundle ids, words). "
            "Reports searches the rows of every report already run in this case. "
            "Search All runs names, content, Unified Log and Reports together.")
        self.search_mode_combo.currentIndexChanged.connect(self._on_search_mode_changed)
        search_ctrl.addWidget(QLabel("Recent:"))
        search_ctrl.addWidget(self.search_recent_combo)
        search_ctrl.addSpacing(8)
        search_ctrl.addWidget(QLabel("Search:"))
        search_ctrl.addWidget(self.search_field, 1)
        search_ctrl.addWidget(self.search_mode_combo)
        search_ctrl.addWidget(self.search_scope_combo)
        search_ctrl.addWidget(self.search_btn)
        search_ctrl.addWidget(self.search_stop_btn)
        self._incomplete_banner = QLabel()
        self._incomplete_banner.setWordWrap(True)
        self._incomplete_banner.setStyleSheet(
            "background:#fff3cd; color:#856404; border:1px solid #ffc107;"
            "border-radius:4px; padding:4px 8px;")
        self._incomplete_banner.setVisible(False)

        search_tab_layout.addLayout(search_ctrl)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.addWidget(self.search_status, stretch=1)
        self._search_scope_files_btn = QPushButton()
        self._search_scope_files_btn.setFlat(True)
        self._search_scope_files_btn.setVisible(False)
        self._search_scope_files_btn.clicked.connect(self._show_search_scope_files_dialog)
        status_row.addWidget(self._search_scope_files_btn)
        self.search_layout_combo = QComboBox()
        self.search_layout_combo.addItem("Tree", userData=False)
        self.search_layout_combo.addItem("Table", userData=True)
        self.search_layout_combo.setToolTip("Search results layout")
        self.search_layout_combo.currentIndexChanged.connect(self._on_search_layout_changed)
        status_row.addWidget(self.search_layout_combo)
        search_tab_layout.addLayout(status_row)

        search_tab_layout.addWidget(self._incomplete_banner)

        self.search_results_model = QStandardItemModel()
        # Bumped every time the results model is cleared (a new search, a
        # recent-search reload, ...) -- guards SqlHitInterpretWorker's
        # completion handler against mutating a QStandardItem whose
        # underlying C++ object the model has since destroyed (a real
        # PySide6 crash risk, not just a cosmetic stale-update concern),
        # since that worker can finish well after the tree it was
        # started against is gone.
        self._search_generation = 0
        self._sql_interpret_workers = {}  # keep QThread refs alive while running
        self.search_results_view = QTreeView()
        self._search_flat_proxy = QSortFilterProxyModel(self.search_results_view)
        self._search_flat_proxy.setSourceModel(self.search_results_model)
        self._search_flat_proxy.setFilterKeyColumn(1)
        self._search_flat_proxy.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.search_results_view.setEditTriggers(QTreeView.EditTrigger.NoEditTriggers)
        self.search_results_view.setSelectionBehavior(QTreeView.SelectionBehavior.SelectRows)
        self.search_results_view.setAlternatingRowColors(True)
        self.search_results_view.setUniformRowHeights(True)
        _row_h = self.search_results_view.fontMetrics().height() + 8
        self.search_results_view.setStyleSheet(
            f"QTreeView::item {{ height: {_row_h}px; }}")
        self._set_search_results_layout(False)
        header = self.search_results_view.header()
        header.sectionClicked.connect(self._on_search_header_clicked)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._on_search_header_context_menu)
        self._search_context_delegate = HighlightDelegate(
            lambda: self.search_field.text().strip(), column=2, span_role=Qt.ItemDataRole.UserRole)
        self.search_results_view.setItemDelegate(self._search_context_delegate)
        self.search_results_view.expanded.connect(self._on_search_tree_expanded)
        self.search_results_view.setExpandsOnDoubleClick(False)
        self.search_results_view.doubleClicked.connect(self._on_search_results_double_clicked)
        self.search_results_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.search_results_view.customContextMenuRequested.connect(
            self._on_search_results_context_menu)
        # The results: the Search All parts tree on the left (Search All
        # mode only), every mode's table on the right.
        from PySide6.QtWidgets import QSplitter, QVBoxLayout as _VBox
        results_split = QSplitter(Qt.Orientation.Horizontal)
        results_box = QWidget()
        results_layout = _VBox(results_box)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.addWidget(self.search_results_view, stretch=1)
        self._ul_build_widgets(search_ctrl, results_layout)
        self._rs_build_widgets(results_layout)
        self._sa_build_widgets(results_layout)
        results_split.addWidget(self._sa_tree)
        results_split.addWidget(results_box)
        results_split.setStretchFactor(1, 1)
        results_split.setSizes([260, 1000])
        search_tab_layout.addWidget(results_split, stretch=1)

        self._refresh_search_recent_combo()
        self.search_recent_combo.activated.connect(self._on_search_recent_selected)
        return search_tab

    # ── Scope combo ──────────────────────────────────────────────────────────

    def _on_search_mode_changed(self, _index):
        self._ul_mode_changed(self.search_mode_combo.currentData() == 'unified_log')
        self._rs_mode_changed(self.search_mode_combo.currentData() == 'reports')
        self._sa_mode_changed(self.search_mode_combo.currentData() == 'all')
        self._refresh_search_recent_combo()
        scope = 'all' if self.search_mode_combo.currentData() == 'names' else 'user_data'
        self.search_scope_combo.setCurrentIndex(self.search_scope_combo.findData(scope))

    def _refresh_search_scope_combo(self, groups=None):
        """Rebuild the scope dropdown: fixed options + current bookmark groups.

        Pass *groups* when the caller already loaded them (the bookmark panel
        does) — opening the results DB here would block the main thread."""
        prev = self.search_scope_combo.currentData()
        self.search_scope_combo.blockSignals(True)
        self.search_scope_combo.clear()
        self.search_scope_combo.addItem("All User Data", userData="user_data")
        self.search_scope_combo.addItem("App User Data", userData="app_data")
        self.search_scope_combo.addItem("All Data", userData="all")
        self.search_scope_combo.addItem("Selected Data", userData="selected")
        self.search_scope_combo.setToolTip(
            "All User Data excludes app installation files. App User Data searches app data folders. "
            "Both use saved media metadata or a limited read of media files. "
            "All Data includes app installation files and searches full media contents. "
            "Selected Data and bookmark groups search the files in that scope.")
        if groups is None:
            groups = []
            if getattr(self, '_case_dir', None):
                try:
                    with closing(_open_results_db(self._case_dir)) as db:
                        groups = load_bookmark_groups(db)
                except Exception:
                    pass
        if groups:
            self.search_scope_combo.insertSeparator(self.search_scope_combo.count())
            for g in groups:
                lbl = f"BM: {g['name']}"
                if g['count']:
                    lbl += f"  ({g['count']:,})"
                self.search_scope_combo.addItem(
                    lbl,
                    userData={'type': 'bookmark', 'group_id': g['id'], 'name': g['name']},
                )
        # Restore previous selection (match by group_id for bookmark entries)
        restored = False
        for i in range(self.search_scope_combo.count()):
            d = self.search_scope_combo.itemData(i)
            if d == prev:
                self.search_scope_combo.setCurrentIndex(i)
                restored = True
                break
            if (isinstance(d, dict) and isinstance(prev, dict)
                    and d.get('group_id') == prev.get('group_id')):
                self.search_scope_combo.setCurrentIndex(i)
                restored = True
                break
        if not restored:
            self.search_scope_combo.setCurrentIndex(0)
        self.search_scope_combo.blockSignals(False)

    def _resolve_restricted_search_paths(self, ui_paths: list, nested_map: dict) -> tuple:
        """Return (physical_names, filtered_nested_map) for the given ui_paths.

        Regular files are resolved to physical zip-entry names for the search
        worker. Extracted archives (in nested_map) are routed to the
        NestedArchiveSearchWorker — their content lives outside the FFS zip.
        """
        physical_names: set = set()
        scoped_nested: dict = {}

        for ui_path in ui_paths:
            # File is a previously-extracted nested archive — search its stored copy.
            if ui_path in nested_map:
                scoped_nested[ui_path] = nested_map[ui_path]
                continue
            # Virtual path *inside* an extracted archive (e.g. archive.zip/entry.txt).
            nested_found = False
            for archive_path in nested_map:
                if ui_path.startswith(archive_path + '/'):
                    if archive_path not in scoped_nested:
                        scoped_nested[archive_path] = nested_map[archive_path]
                    nested_found = True
                    break
            if nested_found:
                continue
            # Regular file — resolve ui_path to physical zip-entry name.
            try:
                physical = self._adapter.resolve(ui_path)
                physical_names.add(physical.lstrip('/'))
            except Exception:
                pass

        return physical_names, scoped_nested

    def _resolve_search_scope(self, scope, *, names_only=False) -> tuple:
        """Return (scoped_names, scoped_nested_map, scope_label, scope_ui_paths).

        scoped_names=None leaves archive path filtering to the worker.
        scope_ui_paths is the list of ui_paths for BM/selected scopes, None otherwise.
        """
        nested_map = getattr(self, '_nested_archive_map', {})
        if scope == 'user_data' and nested_map and not names_only:
            skip = app_install_skip(self._adapter)
            nested_map = {p: v for p, v in nested_map.items() if not skip(self._adapter.resolve(p))}

        if isinstance(scope, dict) and scope.get('type') == 'bookmark':
            group_id   = scope['group_id']
            group_name = scope.get('name', 'Bookmarks')
            ui_paths   = self._get_ui_paths_for_search_scope(group_id)
            entries, nm = (None, {}) if names_only else self._resolve_restricted_search_paths(ui_paths, nested_map)
            return entries, nm, f"BM: {group_name}", ui_paths

        if scope == 'selected':
            checked    = getattr(self, '_checked_folders', set())
            folder_map = getattr(self, 'folder_map', {})
            seen: set  = set()
            ui_paths: list = []
            for folder in checked:
                for child in folder_map.get(folder, []):
                    if child not in seen:
                        seen.add(child)
                        ui_paths.append(child)
            ui_paths.extend(p for p in getattr(self, '_checked_files', ()) if p not in seen)
            entries, nm = (None, {}) if names_only else self._resolve_restricted_search_paths(ui_paths, nested_map)
            return entries, nm, f"selected files ({len(ui_paths):,})", ui_paths

        if scope == 'app_data':
            return None, {p: v for p, v in nested_map.items() if _is_app_user_path(p)}, "App Data", None

        return None, nested_map, "All User Data" if scope == "user_data" else "all files", None

    def _search_media_names(self) -> frozenset:
        """Zip names of the files the header scan typed as a picture or video
        (_header_type_overrides; no media extension), for the search's
        "Media: start/end only" option."""
        overrides = getattr(self, '_header_type_overrides', None) or {}
        resolve = self._adapter.resolve
        return frozenset(resolve(p) for p, t in overrides.items()
                         if t in ('Picture', 'Graphic', 'Video'))

    def _ios_system_entry_check(self):
        """FfsAdapter.is_ios_system_entry for an iOS archive, else None."""
        if self._adapter is None or self._adapter.is_android(getattr(self, 'folder_map', None)):
            return None
        return self._adapter.is_ios_system_entry

    def _get_ui_paths_for_search_scope(self, group_id: int) -> list:
        """Return ui_paths for all entries in a bookmark group."""
        if not getattr(self, '_case_dir', None):
            return []
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                entries = load_bookmark_entries(db, group_id)
            return [e['ui_path'] for e in entries]
        except Exception:
            return []

    # ── Recent combo ─────────────────────────────────────────────────────────

    def _set_incomplete_banner(self, files_done: int = 0, total_files: int = 0):
        """Show the incomplete-search warning banner, or hide it if called with no args."""
        if files_done or total_files:
            self._incomplete_banner.setText(
                f"⚠️  Incomplete search — stopped after {files_done:,} of "
                f"{total_files:,} files. Results may be missing.")
            self._incomplete_banner.setVisible(True)
        else:
            self._incomplete_banner.setVisible(False)

    def _show_search_scope_files_dialog(self):
        """Show a two-column list of files in scope with their sizes."""
        ui_paths = self._current_scope_ui_paths or []
        full_meta = getattr(self, 'full_metadata', {})
        _zero_colour = QColor(160, 160, 160)
        _fmt_size = format_byte_size

        dlg = QDialog(self)
        n = len(ui_paths)
        dlg.setWindowTitle(f"Files in Search Scope ({n:,})")
        dlg.setMinimumWidth(760)
        dlg.setMinimumHeight(420)
        layout = QVBoxLayout(dlg)
        layout.setSpacing(6)
        layout.addWidget(QLabel(f"{n:,} file{'s' if n != 1 else ''} were in scope for this search:"))

        table = QTableWidget(n, 2)
        table.setHorizontalHeaderLabels(["File", "Size"])
        table.verticalHeader().setVisible(False)
        table.setWordWrap(True)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        table.horizontalHeader().resizeSection(1, 65)
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))

        for row, path in enumerate(ui_paths):
            sz = (full_meta.get(path) or {}).get('size', None)
            path_item = QTableWidgetItem(path)
            size_item = QTableWidgetItem(_fmt_size(sz))
            size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if sz == 0:
                path_item.setForeground(_zero_colour)
                size_item.setForeground(_zero_colour)
            table.setItem(row, 0, path_item)
            table.setItem(row, 1, size_item)

        layout.addWidget(table, stretch=1)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)
        dlg.exec()

    def _refresh_search_recent_combo(self):
        if self._ul_mode_active():
            return self._ul_refresh_recent()
        if self.search_mode_combo.currentData() in ('reports', 'all'):
            return self._sa_fill_recent(self.search_mode_combo.currentData())
        self.search_recent_combo.blockSignals(True)
        self.search_recent_combo.clear()
        self.search_recent_combo.addItem("Recent searches…")
        model = self.search_recent_combo.model()
        item  = model.item(0)
        item.setFlags(item.flags() & ~(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled))
        for db_key in self._recent_searches:
            term, scope_label = _decode_search_key(db_key)
            display = f"{term}  [{scope_label}]" if scope_label != 'all files' else term
            self.search_recent_combo.addItem(display, userData=db_key)
        self.search_recent_combo.blockSignals(False)

    def _on_search_recent_selected(self, index):
        if index == 0:
            return
        db_key = self.search_recent_combo.itemData(index)
        if isinstance(db_key, tuple) and db_key[0] == 'unified_log':
            return self._ul_open_saved(db_key[1])
        if isinstance(db_key, tuple) and db_key[0] in ('reports', 'all'):
            return self._sa_open_recent(*db_key)
        if not db_key:
            db_key = self.search_recent_combo.itemText(index)  # fallback for old entries
        term, scope_label = _decode_search_key(db_key)
        self.search_field.setText(term)
        self._set_search_scope_by_label(scope_label)
        self._search_scope_files_btn.setVisible(False)
        self._current_scope_ui_paths = None
        if self._load_search_from_db(db_key):
            self._current_search_db_key = db_key
            self._update_search_status_bar()
            return
        self._start_keyword_search()

    def _set_search_scope_by_label(self, scope_label: str, set_mode: bool = True):
        """Set the scope combo to the entry matching scope_label (and the
        mode to Keyword or Names & Paths, unless *set_mode* is False)."""
        names_suffix = ', names and paths'
        names = scope_label.endswith(names_suffix)
        if names:
            scope_label = scope_label.removesuffix(names_suffix)
        if set_mode:
            self.search_mode_combo.setCurrentIndex(1 if names else 0)
        skipped_apps = scope_label.endswith(', no app folders')
        for suffix in (', no app folders', ', media metadata only', ', no base64'):
            scope_label = scope_label.removesuffix(suffix)
        if scope_label == 'all files' and skipped_apps:
            scope_label = 'All User Data'
        for i in range(self.search_scope_combo.count()):
            d = self.search_scope_combo.itemData(i)
            if d == 'user_data' and scope_label == 'All User Data':
                self.search_scope_combo.setCurrentIndex(i)
                return
            if d == 'all' and scope_label == 'all files':
                self.search_scope_combo.setCurrentIndex(i)
                return
            if d == 'app_data' and scope_label == 'App Data':
                self.search_scope_combo.setCurrentIndex(i)
                return
            if d == 'selected' and scope_label.startswith('selected files'):
                self.search_scope_combo.setCurrentIndex(i)
                return
            if (isinstance(d, dict) and d.get('type') == 'bookmark'
                    and f"BM: {d.get('name','')}" == scope_label):
                self.search_scope_combo.setCurrentIndex(i)
                return
        self.search_scope_combo.setCurrentIndex(0)  # default to All User Data

    # ── Row selection ─────────────────────────────────────────────────────────

    def _on_search_row_selected(self):
        indexes = self.search_results_view.selectionModel().selectedRows(0)
        self._update_search_hit_nav(None)
        if not indexes:
            # Nothing selected — including a fresh switch into this tab
            # when Search has never been used yet (see "Per-tab state on
            # switching" in CLAUDE.md). Clear the shared hex panel rather
            # than leaving another tab's content showing under this one.
            self._clear_hex_preview()
            return
        item = self.search_results_model.itemFromIndex(self._search_source_index(indexes[0]))
        if not item:
            self._clear_hex_preview()
            return
        _PATH_ROLE        = Qt.ItemDataRole.UserRole
        _OFFSET_ROLE      = Qt.ItemDataRole.UserRole + 1
        _PHYS_ROLE        = Qt.ItemDataRole.UserRole + 2
        _STORED_PATH_ROLE = Qt.ItemDataRole.UserRole + 3
        _ENTRY_PATH_ROLE  = Qt.ItemDataRole.UserRole + 4

        path        = item.data(_PATH_ROLE) or ''
        offset      = item.data(_OFFSET_ROLE)
        physical    = item.data(_PHYS_ROLE)
        stored_path = item.data(_STORED_PATH_ROLE)
        entry_path  = item.data(_ENTRY_PATH_ROLE)

        self._open_search_hit_in_hex(path, offset, physical, stored_path, entry_path)
        if self._search_flat_results and not self._search_names_results and physical:
            self._update_search_hit_nav(item)

    def _open_search_hit_in_hex(self, path, offset, physical, stored_path, entry_path):
        """Show one hit in the hex view: a hit inside an unpacked archive
        from that archive, a main-archive hit from the zip; one with no
        offset (a name hit) only names the file in the status bar."""
        keyword = self.search_field.text().strip()
        if stored_path and entry_path and offset is not None:
            self.status_bar.showMessage(f'{path}  —  offset: {offset:,}')
            self._open_nested_hex_from_search(stored_path, entry_path, path, offset, keyword)
        elif physical and offset is not None:
            self.status_bar.showMessage(f'{path}  —  offset: {offset:,}')
            self._open_hex_from_search(physical, path, offset, keyword)
        else:
            self.status_bar.showMessage(path)

    # ── Hit navigator (Table layout) ─────────────────────────────────────────
    #
    # A Table row is one file and opens its first hit; the "Search hit k of
    # N" bar above the hex view (HexViewerMixin._hex_hit_nav) steps through
    # the file's other hits without going back to Tree (owner request,
    # 2026-11-29). Each step opens a hit the way selecting its Tree row
    # does (_search_hit_target gives the same values _search_hit_row puts
    # on that row). Hits with nothing to show in hex (a name hit) are not
    # counted.

    @staticmethod
    def _search_hit_target(hit: tuple):
        """(offset, stored_path, entry_path) of one saved hit, as
        _search_hit_row sets them on its row; offset None when there is
        nothing to open."""
        if len(hit) == 2:
            offset, context = hit
            if context.startswith(('[file name] ', '[folder name] ')):
                offset = None
            return offset, None, None
        stored = hit[2] or None
        return hit[0], stored, (hit[3] if stored else None)

    def _search_openable_hits(self, filename: str) -> list:
        hits = self._search_file_hits.get(filename) or []
        target = self._search_hit_target
        return [i for i, h in enumerate(hits) if target(h)[0] is not None]

    def _update_search_hit_nav(self, item) -> None:
        """Show the bar for the Table row *item* (its first hit just
        opened), or hide it (None)."""
        nav = getattr(self, '_hex_hit_nav', None)
        if nav is None:
            return
        if item is None:
            self._search_hit_nav = None
            nav.setVisible(False)
            return
        filename = item.data(Qt.ItemDataRole.UserRole + 2)
        openable = self._search_openable_hits(filename)
        if not openable:
            self._search_hit_nav = None
            nav.setVisible(False)
            return
        self._search_hit_nav = {
            'filename': filename, 'path': item.data(Qt.ItemDataRole.UserRole) or '',
            'openable': openable, 'n_hits': len(self._search_file_hits.get(filename) or ()),
            # the row opened hits[0]; not counted if it had nothing to open
            'pos': 0 if openable[0] == 0 else -1,
        }
        self._show_search_hit_nav()

    def _show_search_hit_nav(self) -> None:
        nav = self._search_hit_nav
        n, pos = len(nav['openable']), nav['pos']
        self._hex_hit_label.setText(
            f"Search hit {pos + 1:,} of {n:,}" if pos >= 0
            else f"{n:,} search hit{'s' if n != 1 else ''} in this file")
        self._hex_hit_prev.setEnabled(pos > 0)
        self._hex_hit_next.setEnabled(pos < n - 1)
        self._hex_hit_nav.setVisible(True)

    def _on_hex_hit_nav(self, step: int) -> None:
        nav = getattr(self, '_search_hit_nav', None)
        if not nav:
            return
        hits = self._search_file_hits.get(nav['filename']) or []
        if len(hits) != nav['n_hits']:          # more came in while the search runs
            nav['openable'] = self._search_openable_hits(nav['filename'])
            nav['n_hits'] = len(hits)
        openable = nav['openable']
        pos = max(0, min(len(openable) - 1, nav['pos'] + step))
        if pos == nav['pos'] or not openable:
            return
        nav['pos'] = pos
        offset, stored, entry = self._search_hit_target(hits[openable[pos]])
        self._open_search_hit_in_hex(nav['path'], offset, nav['filename'], stored, entry)
        self._show_search_hit_nav()

    # ── Tree helpers ──────────────────────────────────────────────────────────

    def _set_search_results_layout(self, names_only: bool, flat: bool | None = None):
        if flat is None:
            flat = names_only
        self._search_names_results = names_only
        self._search_flat_results = flat
        self.search_layout_combo.blockSignals(True)
        self.search_layout_combo.setCurrentIndex(int(flat))
        self.search_layout_combo.blockSignals(False)
        view = self.search_results_view
        proxy = self._search_flat_proxy
        proxy.setFilterRegularExpression('')
        proxy.sort(-1)
        if proxy.sourceModel() is not self.search_results_model:
            proxy.setSourceModel(self.search_results_model)
        model = proxy if flat else self.search_results_model
        if view.model() is not model or not hasattr(self, '_search_selection_model'):
            old_selection = getattr(self, '_search_selection_model', None)
            view.setModel(model)
            default_selection = view.selectionModel()
            selection = QItemSelectionModel(model, view)
            view.setSelectionModel(selection)
            selection.selectionChanged.connect(self._on_search_row_selected)
            self._search_selection_model = selection
            if old_selection is not None:
                old_selection.deleteLater()
            if (isinstance(default_selection, QItemSelectionModel)
                    and default_selection is not old_selection and default_selection.parent() is view):
                default_selection.deleteLater()
        view.setRootIsDecorated(not flat)
        view.setItemsExpandable(not flat)
        type_column = flat and names_only
        labels = ["Name", "Type", "Path"] if type_column else ["Name", "Hits", "Context", "Offset"]
        if flat and not names_only:
            labels.append("Path")
        self.search_results_model.setHorizontalHeaderLabels(labels)
        if type_column:
            self.search_results_model.setHeaderData(
                1, Qt.Orientation.Horizontal, "Click or right-click to filter by type",
                Qt.ItemDataRole.ToolTipRole)
        header = view.header()
        header.setSectionsClickable(flat)
        header.setSortIndicatorShown(False)
        header.setStretchLastSection(flat)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(0, 220)
        header.resizeSection(1, 80 if type_column else 50)
        if not type_column:
            header.resizeSection(2, 300)
            header.resizeSection(3, 90)

    _SEARCH_LAYOUT_STATE = (
        'search_results_model', '_search_folder_items', '_search_file_items',
        '_search_file_hits', '_search_file_shown', '_search_file_page_end',
        '_search_file_ancestors', '_search_counts', '_search_counts_dirty',
    )

    def _on_search_layout_changed(self, _index):
        flat = bool(self.search_layout_combo.currentData())
        if flat == self._search_flat_results:
            return
        self._update_search_hit_nav(None)
        discovery = getattr(self, '_sql_discovery_worker', None)
        if (self._sql_interpret_workers or (discovery and discovery.isRunning())
                or getattr(self, '_sql_prompt_pending', None)):
            self.search_layout_combo.blockSignals(True)
            self.search_layout_combo.setCurrentIndex(int(self._search_flat_results))
            self.search_layout_combo.blockSignals(False)
            self.status_bar.showMessage("Wait for the SQL search results to finish before switching views.", 5000)
            return
        if not self._search_file_items:
            self.search_results_model.clear()
            self._set_search_results_layout(self._search_names_results, flat)
            return

        saved_hits = self._search_file_hits
        layouts = self._search_layout_cache
        layouts[self._search_flat_results] = {
            attr: getattr(self, attr) for attr in self._SEARCH_LAYOUT_STATE}
        previous = layouts.pop(flat, None)
        if previous is not None:
            for attr, value in previous.items():
                setattr(self, attr, value)
            self._set_search_results_layout(self._search_names_results, flat)
            return

        self.search_results_model = QStandardItemModel()
        self._search_folder_items = {}
        self._search_file_items = {}
        self._search_reset_hit_store(preserve_layouts=True)
        self._set_search_results_layout(self._search_names_results, flat)
        self.search_layout_combo.setEnabled(False)
        self._live_hit_buffer.extend(saved_hits.items())
        self._after_hits_added(lambda: self.search_layout_combo.setEnabled(True))

    def _search_source_index(self, index):
        if index.model() is self._search_flat_proxy:
            return self._search_flat_proxy.mapToSource(index)
        return index

    def _sort_flat_search_results(self, column, order):
        self._search_flat_proxy.sort(column, order)
        header = self.search_results_view.header()
        header.setSortIndicator(column, order)
        header.setSortIndicatorShown(True)

    def _on_search_header_clicked(self, column):
        if not self._search_flat_results:
            return
        header = self.search_results_view.header()
        if column == 1 and self._search_names_results:
            self._search_type_menu().popup(
                header.mapToGlobal(QPoint(header.sectionViewportPosition(column), header.height())))
            return
        proxy = self._search_flat_proxy
        order = Qt.SortOrder.AscendingOrder
        if proxy.sortColumn() == column and proxy.sortOrder() == order:
            order = Qt.SortOrder.DescendingOrder
        self._sort_flat_search_results(column, order)

    def _on_search_header_context_menu(self, pos):
        header = self.search_results_view.header()
        if self._search_flat_results and self._search_names_results and header.logicalIndexAt(pos) == 1:
            self._search_type_menu().popup(header.viewport().mapToGlobal(pos))

    def _search_type_menu(self):
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        current = self._search_flat_proxy.filterRegularExpression().pattern()
        for text, pattern in (('All', ''), ('Files', '^File$'), ('Folders', '^Folder$')):
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(pattern == current)
            action.triggered.connect(lambda _checked, p=pattern: self._filter_flat_search_type(p))
        menu.addSeparator()
        menu.addAction('Sort A to Z', lambda: self._sort_flat_search_results(1, Qt.SortOrder.AscendingOrder))
        menu.addAction('Sort Z to A', lambda: self._sort_flat_search_results(1, Qt.SortOrder.DescendingOrder))
        return menu

    def _filter_flat_search_type(self, pattern):
        self._search_flat_proxy.setFilterRegularExpression(pattern)
        labels = {'^File$': 'Type (Files)', '^Folder$': 'Type (Folders)'}
        self.search_results_model.setHeaderData(1, Qt.Orientation.Horizontal, labels.get(pattern, 'Type'))
        self.search_results_view.header().resizeSection(1, 115 if pattern else 80)

    def _search_add_flat_results(self, filename: str, hits: list):
        if not hits:
            return
        saved = self._search_file_hits.get(filename)
        if saved is not None:
            saved.extend(hits)
            if not self._search_names_results:
                self._hits_cell_for(self._search_file_items[filename]).setData(
                    len(saved), Qt.ItemDataRole.DisplayRole)
            return
        hit = hits[0]
        virtual = len(hit) == 7 and (hit[2] or hit[4] is not None)
        path = filename if virtual else (
            self._adapter.ui_path_from_physical(filename) or self._strip_archive_prefix(filename))
        basename = path.rsplit('/', 1)[-1]
        term, _ = _decode_search_key(self._current_search_db_key)
        if self._search_names_results:
            file_item = QStandardItem(self._display_name(basename))
            file_item.setData(path, Qt.ItemDataRole.UserRole)
            file_item.setData(filename, Qt.ItemDataRole.UserRole + 2)
            kind = 'Folder' if hit[1].startswith('[folder name] ') else 'File'
            term = term.replace('\\', '/')
            shown_path, span = (
                _match_name_or_path(path, name_matches(term), '/' in term, self._display_path)
                if term else (path, None))
            path_item = QStandardItem(shown_path)
            if span is not None:
                path_item.setData(span, Qt.ItemDataRole.UserRole)
            row = [file_item, QStandardItem(kind), path_item]
        else:
            row = self._search_hit_row(path, filename, hit, term)
            row[0].setText(self._display_name(basename))
            row[1].setData(len(hits), Qt.ItemDataRole.DisplayRole)
            path_item = QStandardItem(self._display_path(path))
            row.append(path_item)
        path_item.setToolTip(path)
        for cell in row:
            cell.setEditable(False)
        self.search_results_model.appendRow(row)
        self._search_file_items[filename] = row[0]
        self._search_file_hits[filename] = list(hits)

    def _hits_cell_for(self, item: QStandardItem) -> QStandardItem | None:
        """Return the Hits (column 1) sibling of *item*."""
        parent = item.parent()
        if parent is None:
            return self.search_results_model.item(item.row(), 1)
        return parent.child(item.row(), 1)

    def _search_add_hit(self, filename: str, offset: int, context: str,
                        stored_path: str | None = None, entry_path: str | None = None,
                        leveldb_folder: str | None = None, leveldb_record_index: int | None = None,
                        offset_label: str | None = None):
        """Insert one hit into the fully-nested path tree.

        stored_path / entry_path are set for nested-archive hits so the
        click handler can reopen the entry from the stored ZIP.

        leveldb_folder / leveldb_record_index (added 2026-09-19) are set
        for a LevelDB/IndexedDB-sourced hit (see LevelDbSearchWorker) —
        the real folder ui_path and the record's own stable decode-order
        index, resolved back to the exact record later by
        _show_leveldb_hit_in_browser the same way _leveldb_folder_map's
        own 'record_vpaths' list is already keyed. offset_label, when
        given, replaces the plain str(offset) shown in the Offset
        column — used for exactly this same case, since a LevelDB hit's
        own "offset" is a position within DECODED/RENDERED text, not a
        real byte offset into the archive, and showing it unlabeled
        would risk being mistaken for one.

        Hit rows are made on demand (2026-11-06): the hit is kept in
        _search_file_hits and a file's rows are built when it is expanded,
        _SEARCH_HIT_PAGE at a time (_search_show_hits). Building four
        cells per hit as it arrived froze the window for 128 s on a
        379,535-hit search ("test", Android 14). The Hits counts are set
        once per batch: callers must call _search_apply_counts() after
        adding hits.
        """
        hit = (offset, context, stored_path, entry_path,
               leveldb_folder, leveldb_record_index, offset_label)
        if self._search_flat_results:
            self._search_add_flat_results(filename, [hit])
            return
        file_item = self._search_ensure_file(filename, stored_path, entry_path)
        self._search_file_hits[filename].append(hit)
        self._search_counted(filename, file_item, 1)

    def _search_add_file_hits(self, filename: str, hits: list):
        """All of one archive file's hits at once: *hits* is the main
        search worker's [(offset, context), ...] list, kept as it is.
        Per-file work only, so a common word's hundreds of thousands of
        hits cost the GUI thread one call per file."""
        if self._search_flat_results:
            self._search_add_flat_results(filename, hits)
            return
        stored_path, entry_path = hits[0][2:4] if hits and len(hits[0]) == 7 else (None, None)
        file_item = self._search_ensure_file(filename, stored_path, entry_path)
        self._search_file_hits[filename].extend(hits)
        self._search_counted(filename, file_item, len(hits))

    def _search_counted(self, filename: str, file_item: QStandardItem, n: int):
        counts = self._search_counts
        dirty = self._search_counts_dirty
        counts[filename] = counts.get(filename, 0) + n
        dirty.add(filename)
        for a in self._search_file_ancestors[filename]:
            counts[a] = counts.get(a, 0) + n
            dirty.add(a)
        # A file already showing its hits (expanded during the search)
        # gets new ones too, up to the page it has open.
        shown = self._search_file_shown[filename]
        if shown and shown < self._search_file_page_end.get(filename, 0):
            self._search_show_hits(file_item, filename, limit=None)

    def _search_ensure_file(self, filename: str, stored_path, entry_path) -> QStandardItem:
        """The results row for *filename*, made (with its folders) on its
        first hit."""
        _PATH_ROLE = Qt.ItemDataRole.UserRole
        file_item = self._search_file_items.get(filename)
        if file_item is None:
            folder   = filename.rsplit('/', 1)[0] if '/' in filename else ''
            basename = filename.rsplit('/', 1)[-1]
            display_folder   = self._strip_archive_prefix(self._display_path(folder))
            display_basename = self._display_name(basename)
            full_file_path   = (display_folder + '/' + display_basename) if display_folder else display_basename

            parent     = self.search_results_model.invisibleRootItem()
            cumulative = ''
            ancestors: list[str] = []
            for seg in (display_folder.split('/') if display_folder else []):
                cumulative = (cumulative + '/' + seg) if cumulative else seg
                if cumulative not in self._search_folder_items:
                    folder_item = QStandardItem(f'📁  {seg}/')
                    folder_item.setData(cumulative + '/', _PATH_ROLE)
                    row = [folder_item, QStandardItem('0'), QStandardItem(''), QStandardItem('')]
                    for cell in row:
                        cell.setEditable(False)
                    parent.appendRow(row)
                    self._search_folder_items[cumulative] = folder_item
                ancestors.append(cumulative)
                parent = self._search_folder_items[cumulative]

            file_item = QStandardItem(f'📄  {display_basename}')
            file_item.setData(full_file_path, _PATH_ROLE)
            file_item.setData(filename, Qt.ItemDataRole.UserRole + 2)
            if stored_path:
                file_item.setData(stored_path, Qt.ItemDataRole.UserRole + 3)
                file_item.setData(entry_path,  Qt.ItemDataRole.UserRole + 4)
            row = [file_item, QStandardItem('0'), QStandardItem(''), QStandardItem('')]
            for cell in row:
                cell.setEditable(False)
            parent.appendRow(row)
            self._search_file_items[filename] = file_item
            self._search_file_hits[filename] = []
            self._search_file_shown[filename] = 0
            self._search_file_ancestors[filename] = ancestors
            # One empty child so the file shows an expand arrow; replaced
            # by real hit rows when it is first expanded.
            file_item.appendRow(self._search_marker_row('', 'placeholder'))

        return file_item

    _SEARCH_HIT_PAGE = 2000
    _SEARCH_MARKER_ROLE = Qt.ItemDataRole.UserRole + 7   # 'placeholder' | 'more'

    def _search_marker_row(self, text: str, kind: str) -> list:
        cell = QStandardItem(text)
        cell.setData(kind, self._SEARCH_MARKER_ROLE)
        row = [cell, QStandardItem(''), QStandardItem(''), QStandardItem('')]
        for c in row:
            c.setEditable(False)
        return row

    def _search_reset_hit_store(self, *, preserve_layouts=False):
        """Forget the previous results' hits; called wherever
        _search_file_items is cleared."""
        if not preserve_layouts:
            self._search_layout_cache.clear()
        self._search_hit_nav = None
        if getattr(self, '_hex_hit_nav', None) is not None:
            self._hex_hit_nav.setVisible(False)
        self._search_file_hits: dict[str, list] = {}
        self._search_file_shown: dict[str, int] = {}
        self._search_file_page_end: dict[str, int] = {}
        self._search_file_ancestors: dict[str, list] = {}
        self._search_counts: dict[str, int] = {}
        self._search_counts_dirty: set = set()
        # Hits still waiting to be added belong to the tree just cleared,
        # and so does whatever was to run once they were in.
        buf = getattr(self, '_live_hit_buffer', None)
        if buf:
            buf.clear()
        self._after_hits_added_cbs: list = []

    def _search_total_hits(self) -> int:
        return sum(len(h) for h in self._search_file_hits.values())

    def _search_apply_counts(self):
        """Write the Hits column of every file/folder whose count changed
        since the last call: one setText per row per batch."""
        dirty, self._search_counts_dirty = self._search_counts_dirty, set()
        for key in dirty:
            item = self._search_file_items.get(key) or self._search_folder_items.get(key)
            cell = self._hits_cell_for(item) if item is not None else None
            if cell is not None:
                cell.setText(str(self._search_counts.get(key, 0)))

    def _search_show_hits(self, file_item: QStandardItem, filename: str,
                          limit: int | None = _SEARCH_HIT_PAGE):
        """Build hit rows for *file_item*: the next *limit* hits, or with
        limit=None the hits up to the page already open (hits that
        arrived later). A 'more' row at the end says how many are left;
        double-clicking it shows the next page."""
        hits = self._search_file_hits.get(filename)
        if hits is None:
            return
        shown = self._search_file_shown.get(filename, 0)
        if limit is not None:
            self._search_file_page_end[filename] = shown + limit
        end = min(len(hits), self._search_file_page_end.get(filename, 0))
        n = file_item.rowCount()
        if n and file_item.child(n - 1, 0).data(self._SEARCH_MARKER_ROLE):
            file_item.removeRow(n - 1)   # the placeholder or the old 'more' row
        full_file_path = file_item.data(Qt.ItemDataRole.UserRole)
        term, _ = _decode_search_key(self._current_search_db_key or self.search_field.text().strip())
        for i in range(shown, end):
            file_item.appendRow(self._search_hit_row(full_file_path, filename, hits[i], term))
        self._search_file_shown[filename] = max(shown, end)
        left = len(hits) - self._search_file_shown[filename]
        if left > 0:
            nxt = min(left, self._SEARCH_HIT_PAGE)
            file_item.appendRow(self._search_marker_row(
                f'▸  {left:,} more hit{"s" if left != 1 else ""} not listed yet '
                f'(double-click to list the next {nxt:,})', 'more'))

    def _search_show_all_hits(self, filename: str):
        file_item = self._search_file_items.get(filename)
        hits = self._search_file_hits.get(filename)
        if file_item is not None and hits is not None:
            self._search_show_hits(
                file_item, filename,
                limit=len(hits) - self._search_file_shown.get(filename, 0))

    @staticmethod
    def _search_hit_row(full_file_path: str, filename: str, hit: tuple, term: str = '') -> list:
        if len(hit) == 2:            # main-archive hit: (offset, context)
            (offset, context), stored_path = hit, None
            leveldb_folder = offset_label = None
        else:
            (offset, context, stored_path, entry_path,
             leveldb_folder, leveldb_record_index, offset_label) = hit
        hit_item = QStandardItem('')
        if len(hit) == 2 and context.startswith(('[file name] ', '[folder name] ')):
            offset, offset_label = None, ''
        hit_item.setData(full_file_path, Qt.ItemDataRole.UserRole)
        hit_item.setData(offset, Qt.ItemDataRole.UserRole + 1)
        hit_item.setData(filename, Qt.ItemDataRole.UserRole + 2)
        if stored_path:
            hit_item.setData(stored_path, Qt.ItemDataRole.UserRole + 3)
            hit_item.setData(entry_path,  Qt.ItemDataRole.UserRole + 4)
        if leveldb_folder is not None:
            hit_item.setData(leveldb_folder,       Qt.ItemDataRole.UserRole + 5)
            hit_item.setData(leveldb_record_index, Qt.ItemDataRole.UserRole + 6)
        text, span = _display_search_context(context, term)
        context_item = QStandardItem(text)
        if span is not None:
            context_item.setData(span, Qt.ItemDataRole.UserRole)
        row = [hit_item, QStandardItem(''), context_item,
               QStandardItem(offset_label if offset_label is not None else str(offset))]
        for cell in row:
            cell.setEditable(False)
        return row

    def _search_materialize_index(self, idx) -> None:
        """A file row expanded for the first time builds its first page."""
        if self._search_flat_results or idx is None or not idx.isValid():
            return
        item = self.search_results_model.itemFromIndex(idx.siblingAtColumn(0))
        if item is None or item.data(Qt.ItemDataRole.UserRole + 1) is not None:
            return
        filename = item.data(Qt.ItemDataRole.UserRole + 2)
        if (filename in self._search_file_hits
                and self._search_file_items.get(filename) is item
                and self._search_file_shown.get(filename, 0) == 0):
            self._search_show_hits(item, filename)

    def _on_search_results_double_clicked(self, idx):
        col0  = self._search_source_index(idx).siblingAtColumn(0)
        model = self.search_results_model
        view  = self.search_results_view

        jump_item = model.itemFromIndex(col0)
        jump_data = jump_item.data(_REPORT_JUMP_ROLE) if jump_item is not None else None
        if jump_data is not None:
            script_name, report_rowid = jump_data
            self._art_jump_to_report_row(script_name, report_rowid)
            return

        if self._search_flat_results:
            # Table: double-click does nothing; "Show in File Browser" and
            # "Show in Search Tree" are on the right-click menu (owner
            # request, 2026-11-29)
            return

        if jump_item is not None and jump_item.data(self._SEARCH_MARKER_ROLE) == 'more':
            file_item = jump_item.parent()
            if file_item is not None:
                self._search_show_hits(file_item, file_item.data(Qt.ItemDataRole.UserRole + 2))
            return

        if model.rowCount(col0) == 0:
            return
        if view.isExpanded(col0):
            self._collapse_search_descendants(col0)
        else:
            self._expand_search_descendants(col0)

    _EXPAND_ALL_ROW_BUDGET = 20000

    def _expand_search_descendants(self, parent_idx):
        model = self.search_results_model
        view  = self.search_results_view
        view.setUpdatesEnabled(False)
        view.expanded.disconnect(self._on_search_tree_expanded)
        try:
            # Each file opened lists its first page of hits; past
            # _EXPAND_ALL_ROW_BUDGET rows the remaining files stay closed
            # (said in the status bar) rather than freezing the window.
            budget = self._EXPAND_ALL_ROW_BUDGET
            closed = 0
            stack = [parent_idx]
            while stack:
                idx = stack.pop()
                item = model.itemFromIndex(idx)
                filename = item.data(Qt.ItemDataRole.UserRole + 2) if item is not None else None
                if (filename in self._search_file_hits
                        and self._search_file_items.get(filename) is item):
                    if self._search_file_shown.get(filename, 0) == 0:
                        if budget <= 0:
                            closed += 1
                            continue
                        self._search_show_hits(item, filename)
                    budget -= self._search_file_shown.get(filename, 0)
                view.expand(idx)
                for row in range(model.rowCount(idx)):
                    stack.append(model.index(row, 0, idx))
        finally:
            view.expanded.connect(self._on_search_tree_expanded)
            view.setUpdatesEnabled(True)
        if closed:
            self.status_bar.showMessage(
                f"Expanded up to {self._EXPAND_ALL_ROW_BUDGET:,} hit rows; "
                f"{closed:,} file{'s' if closed != 1 else ''} left closed — "
                "expand them one at a time.")
        self._on_search_tree_expanded()

    def _collapse_search_descendants(self, parent_idx):
        model = self.search_results_model
        view  = self.search_results_view
        view.setUpdatesEnabled(False)
        view.expanded.disconnect(self._on_search_tree_expanded)
        try:
            stack = [parent_idx]
            while stack:
                idx = stack.pop()
                for row in range(model.rowCount(idx)):
                    stack.append(model.index(row, 0, idx))
                view.collapse(idx)
        finally:
            view.expanded.connect(self._on_search_tree_expanded)
            view.setUpdatesEnabled(True)

    def _on_search_results_context_menu(self, pos):
        idx = self._search_source_index(self.search_results_view.indexAt(pos))
        if not idx.isValid():
            return
        item = self.search_results_model.itemFromIndex(idx.siblingAtColumn(0))
        if item is None:
            return
        physical  = item.data(Qt.ItemDataRole.UserRole + 2)
        full_path = item.data(Qt.ItemDataRole.UserRole)
        if not physical or not full_path or full_path.endswith('/'):
            return
        offset = item.data(Qt.ItemDataRole.UserRole + 1)   # only set on a real hit row, never a file/folder row
        leveldb_folder = item.data(Qt.ItemDataRole.UserRole + 5)   # set only for a LevelDB/IndexedDB-sourced hit
        path = self._search_row_ui_path(item)

        menu   = QMenu(self)
        open_folder = self._search_names_results and path in self.folder_map
        tree_action = None
        if self._search_flat_results:
            action = menu.addAction("Show in File Browser")
            tree_action = menu.addAction("Show in Search Tree")
        else:
            action = menu.addAction("Open Folder in File Browser" if open_folder else "Open Parent Folder")
        sql_action = None
        leveldb_action = None
        if leveldb_folder is not None:
            # "Interpret as SQL Record" doesn't apply here — this hit's
            # own "offset" is a position within already-decoded/rendered
            # text, not a real byte offset into a database file, so
            # there's no SQL row to resolve it against. Added 2026-09-19,
            # per direct user request ("can we allow the user to right
            # click result to find the value in the browser?"), mirroring
            # this same menu's existing "Interpret as SQL Record" ->
            # "Jump to this row in the report" precedent.
            leveldb_action = menu.addAction("Show Record in File Browser")
        elif offset is not None and not self._search_flat_results:
            sql_action = menu.addAction("Interpret as SQL Record")
        # The hit's file times on the Timeline (an archive file only; a
        # nested-archive or LevelDB record has no archive metadata).
        self._timeline_add_time_menu(menu, self._timeline_file_times(path))
        # Bookmark ▸ group: the hit rows selected (or this one), each kept
        # with its file, offset and context (bookmark_records.search_hit_record)
        if (offset is not None or leveldb_folder is not None) and not self._search_flat_results:
            menu.addSeparator()
            self._record_bookmark_submenu(menu, lambda: self._search_hit_bookmarks(item))
        chosen = menu.exec(self.search_results_view.viewport().mapToGlobal(pos))
        if chosen == action:
            if open_folder or self._search_flat_results:
                self._open_flat_search_result(item)
            else:
                self._open_parent_folder_from_search(path, full_path)
        elif tree_action is not None and chosen == tree_action:
            self._show_in_search_tree(physical)
        elif sql_action is not None and chosen == sql_action:
            self._interpret_search_hit_as_sql(item)
        elif leveldb_action is not None and chosen == leveldb_action:
            self._show_leveldb_hit_in_browser(item)

    def _search_hit_bookmarks(self, clicked) -> list:
        """Bookmark records for the selected hit rows (the clicked one
        always included); file and folder rows in the selection are left
        out."""
        import bookmark_records
        term = _decode_search_key(self._current_search_db_key or '')[0] or self.search_field.text().strip()
        items = [clicked]
        for index in self.search_results_view.selectionModel().selectedRows():
            item = self.search_results_model.itemFromIndex(self._search_source_index(index).siblingAtColumn(0))
            if item is not None and item is not clicked:
                items.append(item)
        records = []
        for item in items:
            offset = item.data(Qt.ItemDataRole.UserRole + 1)
            leveldb_folder = item.data(Qt.ItemDataRole.UserRole + 5)
            if offset is None and leveldb_folder is None:
                continue                  # a file or folder row, not a hit
            parent = item.parent() or self.search_results_model.invisibleRootItem()
            context_item = parent.child(item.row(), 2)
            records.append(bookmark_records.search_hit_record(
                term, self._search_row_ui_path(item) or item.data(Qt.ItemDataRole.UserRole),
                item.data(Qt.ItemDataRole.UserRole + 2), offset,
                context_item.text() if context_item is not None else '',
                stored_path=item.data(Qt.ItemDataRole.UserRole + 3),
                entry_path=item.data(Qt.ItemDataRole.UserRole + 4),
                leveldb_folder=leveldb_folder,
                leveldb_record_index=item.data(Qt.ItemDataRole.UserRole + 6)))
        return records

    def _show_in_search_tree(self, filename: str) -> None:
        """Switch the results to Tree and open it at *filename*'s row
        (its folders expanded, the row selected and its hits shown). The
        Tree may be built in batches on its first switch: the row is opened
        once it is in."""
        combo = self.search_layout_combo
        combo.setCurrentIndex(combo.findData(False))
        if self._search_flat_results:
            return            # the switch was refused (SQL interpretation running)

        def reveal():
            if self._search_flat_results:
                return
            item = self._search_file_items.get(filename)
            if item is None:
                return
            view, model = self.search_results_view, self.search_results_model
            parents, p = [], item.parent()
            while p is not None:
                parents.append(p)
                p = p.parent()
            for p in reversed(parents):
                view.expand(model.indexFromItem(p))
            index = model.indexFromItem(item)
            view.setCurrentIndex(index)
            view.expand(index)
            view.scrollTo(index, QTreeView.ScrollHint.PositionAtCenter)
        if combo.isEnabled():
            reveal()
        else:
            self._after_hits_added(reveal)

    def _open_flat_search_result(self, item):
        path = self._search_row_ui_path(item)
        if path in self.folder_map:
            self.center_tabs.setCurrentIndex(0)
            if self._selected_only_mode:
                self._apply_selected_only(False)
            self.navigate_tree_to_path(path)
        else:
            self._open_parent_folder_from_search(path, item.data(Qt.ItemDataRole.UserRole))

    def _interpret_search_hit_as_sql(self, item: QStandardItem, on_done=None):
        """Kick off a background SqlHitInterpretWorker for the hit *item*
        (lazy -- only ever runs for a hit the examiner explicitly asked
        about, never eagerly for every hit) and show a "Computing…"
        placeholder child under it until the result is ready — the
        explicit usability requirement behind this feature (never a
        silently-frozen wait): see CLAUDE.md's `locate_offset` Conventions
        entry and TODO.md item 1.

        *on_done*, if given, is called once this hit's own interpretation
        is fully processed — used ONLY by the bulk runner
        (_advance_bulk_sql_interpret) to know when to move on to the next
        queued hit; the ordinary right-click path never passes it. Called
        on every exit path, including the early-return below, so a
        malformed hit item can never silently stall the bulk queue."""
        _PATH_ROLE        = Qt.ItemDataRole.UserRole
        _OFFSET_ROLE      = Qt.ItemDataRole.UserRole + 1
        _PHYS_ROLE        = Qt.ItemDataRole.UserRole + 2
        _STORED_PATH_ROLE = Qt.ItemDataRole.UserRole + 3
        _ENTRY_PATH_ROLE  = Qt.ItemDataRole.UserRole + 4

        offset      = item.data(_OFFSET_ROLE)
        physical    = item.data(_PHYS_ROLE)
        stored_path = item.data(_STORED_PATH_ROLE)
        entry_path  = item.data(_ENTRY_PATH_ROLE)
        if offset is None or not self._case_dir:
            if on_done is not None:
                on_done()
            return
        # NOT item.data(_PATH_ROLE) -- that's the DISPLAY path, which for
        # an iOS third-party app has its GUID segment substituted with the
        # bundle id (_display_path, for readability). record_source's own
        # resolve_module_file_ui_path always resolves to a ui_path with
        # the RAW GUID still in it (adapters/ffs.py's resolve()/
        # strip_display_prefix() never do that substitution -- only
        # _display_path does, a separate, later step) -- comparing the
        # display path against it would silently never match any iOS
        # app's report. _strip_archive_prefix on the RAW physical/archive
        # path (no GUID substitution applied to it at all) gives the
        # right ui_path space instead. Only meaningful for a main-archive
        # hit -- a nested-archive hit's entry_path lives inside an
        # extracted sidecar file, not the main archive's own ui_path
        # space, so it correctly never matches any record_source entry.
        hit_ui_path = self._strip_archive_prefix(physical) if physical and not stored_path else None

        # Replace any previous interpretation (re-invoked on the same hit)
        # rather than stacking a second result underneath it.
        item.removeRows(0, item.rowCount())
        placeholder = QStandardItem("⏳  Computing…")
        placeholder.setEditable(False)
        item.appendRow([placeholder, QStandardItem(''), QStandardItem(''), QStandardItem('')])
        self.search_results_view.expand(item.index())

        platform = 'android' if self._is_android_archive() else 'ios'
        generation = self._search_generation
        worker = SqlHitInterpretWorker(
            self.zip_path, self._case_dir, offset, physical, stored_path, entry_path,
            hit_ui_path, self.guid_to_bundle, self._adapter, self.zip_names, platform)
        worker.finished.connect(
            lambda result, it=item, gen=generation, w=worker:
                self._on_sql_hit_interpreted(it, gen, result, w))
        if on_done is not None:
            worker.finished.connect(lambda *_args: on_done())
        self._sql_interpret_workers[id(worker)] = worker
        worker.start()

    def _render_unresolved_structure(self, structure: dict | None) -> list[tuple[str, str]]:
        """Turn sqlite_carve.identify_structure's result into the actual
        (label, value) rows shown for an "unresolved" (not a live table
        row) hit — naming the real on-disk structure whenever
        identify_structure could tell, instead of a single flat
        "somewhere in the db" negative. See CLAUDE.md's own Conventions
        entry for the real ServiceLogin/urls_url_index case this replaces
        a plain negative for, and identify_structure's own docstring for
        the full priority order/reasoning behind each case below.

        Returns (label, value) pairs — label goes in the tree's Name
        column, value in its existing Context column — rather than one
        long combined string, per direct feedback that cramming both
        into Name forced constant manual column-resizing to read."""
        if structure is None:
            return [("Result", "Not attributable to any current database "
                               "structure (could not be determined)")]
        kind = structure.get('kind')
        if kind == 'file_header':
            return [("Result", "Inside the database file's own header — "
                               "not row content"),
                   ("Detail", "page 1's own structural fields (page size, "
                             "reserved bytes, freelist count, ...)")]
        if kind == 'freelist':
            return [("Result", "On a freelist page"),
                   ("Detail", "reclaimed, currently-unused database space "
                             "— not a specific row")]
        if kind in ('table', 'index'):
            name = structure['name']
            owner = structure['table']
            role = "leaf" if structure.get('is_leaf') else "interior (internal navigation)"
            if kind == 'index':
                cols = structure.get('columns') or []
                indexed = f"{owner}.{', '.join(cols)}" if cols else owner
                return [("Result", "Index entry — not a table row itself"),
                       ("Index", name),
                       ("Indexes", indexed),
                       ("Page type", role)]
            # sqlite_master itself is a real 'table' match (its rootpage
            # is page 1, per identify_structure's own docstring) but
            # deserves its own clearer wording rather than the generic
            # "table" phrasing below -- it's schema/structural content
            # (CREATE TABLE/INDEX/TRIGGER text), never application data.
            if name == 'sqlite_master':
                return [("Result", "Schema table (sqlite_master)"),
                       ("Detail", "structural/schema content — e.g. CREATE "
                                 "TABLE/INDEX/TRIGGER text, not application "
                                 "row data")]
            # Any other 'table' match here (locate_offset already returned
            # None) means the offset sits on a live leaf/interior page
            # belonging to a real table, but NOT inside any of that page's
            # own currently-used cells -- e.g. unused/freed slack within an
            # otherwise-live page, or (for an interior page) the table's
            # own navigation structure rather than a row.
            if role == "leaf":
                return [("Result", "On a live table page, not inside a used row"),
                       ("Table", name),
                       ("Detail", "likely unused/freed space within this page")]
            return [("Result", "Table's own internal navigation structure"),
                   ("Table", name),
                   ("Detail", "an interior b-tree page, not row content")]
        if kind == 'unattached_btree_page':
            return [("Result", "Unlinked page"),
                   ("Detail", "has the shape of a real database page but isn't "
                             "linked to any current table or index — may be a "
                             "live overflow page for some record's own long "
                             "field, or a remnant of a dropped/renamed structure")]
        return [("Result", "Not attributable to any current database "
                           "structure (may be unallocated space)")]

    def _on_sql_hit_interpreted(self, item: QStandardItem, generation: int,
                                result: dict, worker: 'SqlHitInterpretWorker'):
        self._sql_interpret_workers.pop(id(worker), None)
        if generation != self._search_generation:
            # A new search (or a recent-search reload) cleared the tree
            # while this was running -- `item` may already be a dangling
            # reference to a QStandardItem the model has destroyed
            # (clear() releases the whole hierarchy), so nothing about it
            # is safe to touch, not even a row-count check.
            return
        try:
            item.removeRows(0, item.rowCount())
        except RuntimeError:
            return   # underlying C++ item already deleted -- nothing to update

        kind = result.get('kind')
        if kind == 'not_sqlite':
            rows = [("Result", "Not a SQLite database")]
        elif kind == 'error':
            rows = [("Error", result.get('message', 'unknown error'))]
        elif kind == 'unresolved':
            rows = self._render_unresolved_structure(result.get('structure'))
        elif kind == 'report':
            rows = [("Covered by report", result['report_name'])]
            rows += list(result['row'].items())
        elif kind == 'live':
            rows = [("Table", result['table']), ("Rowid", str(result['rowid']))]
            col = result.get('column_name')
            if col:
                rows.append(("Column", col))
            rows.append(("Status", "not covered by any existing report"))
            rows += list(result['row'].items())
        elif kind == 'wal_row':
            rows = [("Table", result['table']), ("Rowid", str(result['rowid']))]
            col = result.get('column_name')
            if col:
                rows.append(("Column", col))
            rows.append(("Source", "WAL sidecar — not (necessarily) in the live database"))
            rows += list(result['row'].items())
            rows.append(("Note", "this may be current, superseded, or genuinely "
                                 "deleted content — check the live database "
                                 "separately to tell which"))
        else:
            rows = [("Result", f"Unexpected result: {result!r}")]

        # label -> Name column, value -> the tree's existing Context column
        # (index 2) rather than both crammed into one long Name string —
        # per direct feedback that the combined form forced constant
        # manual column-resizing to read.
        for name, context in rows:
            name_item = QStandardItem(str(name))
            name_item.setEditable(False)
            context_item = QStandardItem(str(context))
            context_item.setEditable(False)
            item.appendRow([name_item, QStandardItem(''), context_item, QStandardItem('')])

        # A 'report' result names the report and shows its row's values
        # inline, but doesn't yet select that exact row in the Artifact
        # Viewer's own Report table -- this child row is the jump. Only
        # possible when _find_report_match actually resolved a real
        # underlying rowid (report_rowid); every current caller of that
        # method does, so this is unconditional on kind=='report' rather
        # than a defensive .get() check masking a real gap.
        if kind == 'report':
            jump_item = QStandardItem("→ Jump to this row in the report")
            jump_item.setEditable(False)
            jump_item.setData(
                (result['script_name'], result['report_rowid']), _REPORT_JUMP_ROLE)
            item.appendRow([jump_item, QStandardItem(''), QStandardItem(''), QStandardItem('')])

        self.search_results_view.expand(item.index())
        self.search_results_view.resizeColumnToContents(0)

    # ── Bulk SQL/WAL hit discovery + interpretation ─────────────────────────

    def _collect_hit_files_for_sql_discovery(self) -> list[dict]:
        """One entry per DISTINCT hit file currently in the results tree
        (self._search_file_items) — never per-hit, matching this
        feature's own bounded-cost design (TODO.md item 1)."""
        _PHYS_ROLE        = Qt.ItemDataRole.UserRole + 2
        _STORED_PATH_ROLE = Qt.ItemDataRole.UserRole + 3
        _ENTRY_PATH_ROLE  = Qt.ItemDataRole.UserRole + 4
        files = []
        for key, file_item in self._search_file_items.items():
            stored_path = file_item.data(_STORED_PATH_ROLE)
            entry_path  = file_item.data(_ENTRY_PATH_ROLE)
            files.append({
                'key':         key,
                'name':        key.rsplit('/', 1)[-1],
                'physical':    None if stored_path else key,
                'stored_path': stored_path,
                'entry_path':  entry_path,
            })
        return files

    def _start_sql_hit_discovery(self):
        """Kicked off once, right after a keyword search finishes (see
        _on_search_finished) — never eagerly for every search, only when
        there's at least one hit file to check at all. See TODO.md item 1
        for the full design; SqlHitDiscoveryWorker for the actual
        extension → cache → byte-peek resolution."""
        files = self._collect_hit_files_for_sql_discovery()
        if not files:
            return
        self._sql_discovery_worker = SqlHitDiscoveryWorker(
            self.zip_path, self._case_dir,
            dict(self._header_type_overrides), files, parent=self)
        self._sql_discovery_worker.done.connect(self._on_sql_discovery_done)
        self._sql_discovery_worker.start()

    def _on_sql_discovery_done(self, results: dict):
        qualifying_keys = {k for k, v in results.items() if v}
        if not qualifying_keys:
            return
        # Asked only once the search's progress dialog is closed: a
        # question opened on top of it blocks that dialog, so its Close
        # button did nothing until the question was answered.
        dlg = self._search_progress_dlg
        if dlg is not None and dlg.isVisible():
            self._sql_prompt_pending = results
            if not getattr(self, '_sql_prompt_hooked', False):
                self._sql_prompt_hooked = True
                dlg.finished.connect(self._ask_pending_sql_prompt)
            return
        self._ask_sql_interpret(qualifying_keys)

    def _ask_pending_sql_prompt(self, *_):
        self._sql_prompt_hooked = False
        results, self._sql_prompt_pending = getattr(self, '_sql_prompt_pending', None), None
        if results:
            # after the dialog's exec() has returned, not inside it
            QTimer.singleShot(0, lambda: self._ask_sql_interpret(
                {k for k, v in results.items() if v}))

    def _ask_sql_interpret(self, qualifying_keys: set):
        n_items = sum(len(self._search_file_hits.get(k, ())) for k in qualifying_keys
                      if k in self._search_file_items)
        if not n_items:
            return
        total_hits = self._search_total_hits()
        ans = QMessageBox.question(
            self, "Interpret SQL/WAL Hits?",
            f"{n_items:,} of these {total_hits:,} hits are inside SQLite/"
            f"WAL files (checked by real header bytes, not just file "
            f"extension). Interpret them all now?\n\n"
            "This runs the same background \"Interpret as SQL Record\" "
            "step already available per hit via right-click — just "
            "sequentially, for all of them.\n\n"
            "Note: a header-byte check is a classification heuristic, not "
            "an integrity guarantee — a deliberately altered file header "
            "could make a real SQLite/WAL file not count toward this "
            "number.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        # Hit rows are built on demand; interpreting needs every one of
        # these files' rows (a result is shown under its hit row).
        items = []
        self.search_results_view.setUpdatesEnabled(False)
        try:
            for key in qualifying_keys:
                file_item = self._search_file_items.get(key)
                if file_item is None:
                    continue
                self._search_show_all_hits(key)
                for row in range(file_item.rowCount()):
                    child = file_item.child(row, 0)
                    if not child.data(self._SEARCH_MARKER_ROLE):
                        items.append(child)
        finally:
            self.search_results_view.setUpdatesEnabled(True)
        if items:
            self._start_bulk_sql_interpret(items)

    def _start_bulk_sql_interpret(self, items: list[QStandardItem]):
        self._bulk_sql_items = items
        self._bulk_sql_index = 0
        self._bulk_sql_cancelled = False
        self._bulk_sql_progress = BulkSqlInterpretProgressDialog(len(items), parent=self)
        self._bulk_sql_progress.cancelled.connect(self._on_bulk_sql_cancel)
        self._bulk_sql_progress.show()
        self._advance_bulk_sql_interpret()

    def _on_bulk_sql_cancel(self):
        self._bulk_sql_cancelled = True

    def _advance_bulk_sql_interpret(self):
        total = len(self._bulk_sql_items)
        if self._bulk_sql_cancelled or self._bulk_sql_index >= total:
            self._bulk_sql_progress.mark_finished(self._bulk_sql_index, total)
            return
        self._bulk_sql_progress.update_progress(self._bulk_sql_index, total)
        item = self._bulk_sql_items[self._bulk_sql_index]
        self._bulk_sql_index += 1
        self._interpret_search_hit_as_sql(item, on_done=self._advance_bulk_sql_interpret)

    def _search_row_ui_path(self, item: QStandardItem) -> str | None:
        """The File Browser path (ui_path) of the file a results row (file
        or hit row) belongs to. A main-archive row holds the zip entry name,
        turned into a ui_path by the adapter; a nested-archive or LevelDB
        row already holds one. Not the row's displayed path: that is
        strip_display_prefix() output with iOS GUIDs shown as bundle ids,
        which is not a tree path on old-layout Cellebrite or GrayKey iOS
        (A-3), nor for any iOS app container."""
        name = item.data(Qt.ItemDataRole.UserRole + 2)
        if not name:
            return None
        if item.data(Qt.ItemDataRole.UserRole + 3) or item.data(Qt.ItemDataRole.UserRole + 5) is not None:
            return name                       # nested archive / LevelDB hit: already a ui_path
        a = self._adapter
        if a is None:
            return None
        ui = a.ui_path_from_physical(name)
        if ui is None and a.format != FfsAdapter.FORMAT_GRAYKEY and not any(
                name.startswith(p + '/') for p in (a.user_prefix, a.sys_prefix) if p):
            return name                       # a LevelDB file row: its name is a ui_path
        return ui

    def _open_parent_folder_from_search(self, ui_path: str | None, shown_path: str = ''):
        """Open the File Browser on the folder of *ui_path* and highlight
        the file there; say so in the status bar when it can't."""
        if not ui_path:
            self.status_bar.showMessage(
                f"{shown_path or 'This file'} is not in the File Browser's folder tree "
                "(outside the partition it shows).", 8000)
            return
        folder_path = ui_path.rsplit('/', 1)[0] if '/' in ui_path else ''
        self.center_tabs.setCurrentIndex(0)
        self.navigate_tree_to_path(folder_path)

        def select():
            self._select_file_in_table(ui_path)
            cur = self.file_view.currentIndex()
            src = self.proxy_model.mapToSource(cur) if cur.isValid() else None
            got = (self.file_model.index(src.row(), 0).data(Qt.ItemDataRole.UserRole)
                   if src is not None else None)
            if got != ui_path:
                self.status_bar.showMessage(
                    f"Opened {self._display_path(folder_path) or '/'}, but "
                    f"{ui_path.rsplit('/', 1)[-1]} is not listed there "
                    "(hidden by the current filter or folder settings?).", 8000)
        QTimer.singleShot(0, select)

    def _show_leveldb_hit_in_browser(self, item: QStandardItem):
        """Right-click "Show Record in File Browser" for a LevelDB/
        IndexedDB-sourced search hit — added 2026-09-19, per direct user
        request ("can we allow the user to right click result to find the
        value in the browser?"), mirroring this same menu's existing
        "Interpret as SQL Record" -> jump-to-report-row precedent.

        Ensures the record's own real folder is decoded
        (self._decode_leveldb_folder — idempotent, a no-op if it's
        already decoded from a prior browse-in or a prior click on
        another hit from the same folder; fast even the first time,
        since the search-indexing pass already extracted the folder's
        real files to local disk), then resolves the hit's own stable
        record_index back to its real vpath via _leveldb_folder_map's
        own 'record_vpaths' list — the SAME stable identifier
        leveldb_viewer.index_leveldb_folder_for_search built the search
        index from, so this can never resolve to the wrong record.
        Finally reuses the identical navigate+select dance
        _open_parent_folder_from_search already uses for an ordinary
        hit."""
        _LEVELDB_FOLDER_ROLE = Qt.ItemDataRole.UserRole + 5
        _LEVELDB_RECORD_ROLE = Qt.ItemDataRole.UserRole + 6
        folder_ui_path = item.data(_LEVELDB_FOLDER_ROLE)
        record_index   = item.data(_LEVELDB_RECORD_ROLE)
        if folder_ui_path is None or record_index is None:
            return
        if folder_ui_path not in self._leveldb_folder_map:
            if not self._decode_leveldb_folder(folder_ui_path):
                QMessageBox.warning(
                    self, "Could Not Open Record",
                    "Could not re-decode this LevelDB/IndexedDB folder:\n\n"
                    f"{folder_ui_path}")
                return
        entry = self._leveldb_folder_map.get(folder_ui_path)
        record_vpaths = entry.get('record_vpaths', []) if entry else []
        if not entry or record_index >= len(record_vpaths):
            QMessageBox.warning(
                self, "Record Not Found",
                "This record could no longer be found in its own folder — "
                "it may have changed since being indexed for search. Try "
                "re-indexing (Search Coverage) and searching again.")
            return
        vpath = record_vpaths[record_index]
        self.center_tabs.setCurrentIndex(0)
        self.navigate_tree_to_path(folder_ui_path)
        QTimer.singleShot(0, lambda: self._select_file_in_table(vpath))

    def _on_search_tree_expanded(self, idx=None):
        self._search_materialize_index(idx)
        for col in range(self.search_results_model.columnCount()):
            self.search_results_view.resizeColumnToContents(col)

    def _update_search_status_bar(self):
        if self.center_tabs.currentIndex() != 2:
            return
        term = self.search_field.text().strip()
        if not term:
            self.status_bar.showMessage("Keyword Search")
            return
        n_files = len(self._search_file_items)
        if self._search_worker and self._search_worker.isRunning():
            self.status_bar.showMessage(
                f"Searching: '{term}'  |  hits in {n_files:,} file{'s' if n_files != 1 else ''} so far")
        else:
            if n_files:
                self.status_bar.showMessage(
                    f"Search: '{term}'  |  hits in {n_files:,} file{'s' if n_files != 1 else ''}")
            else:
                self.status_bar.showMessage(f"Search: '{term}'  |  No results")

    # ── Database persistence ──────────────────────────────────────────────────

    def _open_results_db_conn(self) -> sqlite3.Connection | None:
        """Open caseresults.db for the current archive, or None if unavailable."""
        if not self._case_dir:
            return None
        try:
            return _open_results_db(self._case_dir)
        except OldSchemaError:
            raise   # caller must handle
        except OSError:
            return None

    def _save_recent_search(self, db_key: str):
        db = self._open_results_db_conn()
        if db:
            with closing(db):
                db.execute(
                    "INSERT INTO search_index (keyword, used_at) VALUES (?, strftime('%s','now'))"
                    " ON CONFLICT(keyword) DO UPDATE SET used_at=strftime('%s','now')",
                    (db_key,)
                )
                db.commit()
                self._recent_searches = [r[0] for r in db.execute(
                    'SELECT keyword FROM search_index ORDER BY used_at DESC LIMIT 20')]
        self._refresh_search_recent_combo()

    def _load_recent_searches_from_db(self):
        # Cancel any in-flight loader from the previous archive (race guard).
        if self._recent_loader and self._recent_loader.isRunning():
            self._recent_loader.loaded.disconnect()
            self._recent_loader.quit()
            self._recent_loader.wait()

        # Clear immediately so old terms never linger.
        self._recent_searches = []
        self._ul_clear()
        self._rs_clear()
        self._sa_clear()
        self._refresh_search_recent_combo()

        if not self._case_dir:
            return

        self._recent_loader = DbRecentLoader(self._case_dir)
        self._recent_loader.loaded.connect(self._apply_recent_searches)
        self._recent_loader.start()

    def _apply_recent_searches(self, terms: list):
        self._recent_searches = terms
        self._refresh_search_recent_combo()

    def _load_search_from_db(self, db_key: str) -> bool:
        """Kick off async population of the results table from the DB for *db_key*.
        Returns True immediately if the DB has cached results, False if none."""
        if not self._case_dir or not self.zip_path:
            return False

        term, scope_label = _decode_search_key(db_key)
        scope_tag = f" in {scope_label}" if scope_label != 'all files' else ''

        self._set_incomplete_banner()   # always reset before loading any result
        # A search that just finished may still be saving its hits; only
        # then does this wait (seconds at most), so the count read below
        # is never a half-saved one.
        _wait_results_db_writes()
        db = self._open_results_db_conn()
        if db is None:
            return False
        with closing(db):
            row = db.execute(
                'SELECT id, complete, files_searched, total_files '
                'FROM search_index WHERE keyword=?',
                (db_key,)
            ).fetchone()
            if row is None:
                return False  # never searched
            term_id, complete, files_searched, total_files = row
            (count,) = db.execute(
                'SELECT COUNT(*) FROM search_results WHERE term_id=?', (term_id,)
            ).fetchone()
            scope_files = load_search_scope_files(db, term_id)
        self._current_scope_ui_paths = scope_files if scope_files else None

        if not complete:
            from PySide6.QtWidgets import QMessageBox
            msg = QMessageBox(self)
            msg.setWindowTitle("Incomplete Search")
            msg.setText(
                f"The previous search for '{term}'{scope_tag} was stopped after "
                f"{files_searched:,} of {total_files:,} files.\n\n"
                f"Results may be missing. Redo the search from the beginning?"
            )
            redo_btn = msg.addButton("Redo Search",             QMessageBox.ButtonRole.AcceptRole)
            msg.addButton("View Incomplete Results", QMessageBox.ButtonRole.RejectRole)
            msg.setDefaultButton(redo_btn)
            msg.exec()
            if msg.clickedButton() == redo_btn:
                self._start_keyword_search()
                return True

        names_only = scope_label.endswith(', names and paths')
        if count == 0:
            self.search_results_model.clear()
            self._search_generation += 1
            self._set_search_results_layout(names_only)
            self._search_folder_items.clear()
            self._search_file_items.clear()
            self._search_reset_hit_store()
            self.search_layout_combo.setEnabled(True)
            if not complete:
                self._set_incomplete_banner(files_searched, total_files)
                self.search_status.setText(
                    f"'{term}'{scope_tag} — 0 hits in searched files (incomplete)")
            else:
                self.search_status.setText(f"'{term}'{scope_tag} — 0 hits (from cache)")
            if self._current_scope_ui_paths:
                n = len(self._current_scope_ui_paths)
                self._search_scope_files_btn.setText(f"Files searched ({n:,})")
                self._search_scope_files_btn.setVisible(True)
            else:
                self._search_scope_files_btn.setVisible(False)
            return True

        self._search_incomplete_files = (files_searched, total_files) if not complete else (0, 0)

        # Stop any in-flight loader for a previous term.
        if self._db_loader and self._db_loader.isRunning():
            self._db_loader.rows_ready.disconnect()
            self._db_loader.finished.disconnect()
            self._db_loader.quit()
            self._db_loader.wait()

        self.search_results_model.clear()
        self._search_generation += 1
        self._set_search_results_layout(names_only)
        self._search_folder_items.clear()
        self._search_file_items.clear()
        self._search_reset_hit_store()
        self.search_layout_combo.setEnabled(False)
        self.search_status.setText(f"Loading '{term}'{scope_tag} from cache…")

        self._db_loader_term   = term
        self._db_loader_db_key = db_key
        self._db_loader = DbSearchLoader(self._case_dir, db_key)
        self._db_loader.rows_ready.connect(self._on_db_loader_rows)
        self._db_loader.finished.connect(self._on_db_loader_finished)
        self._db_loader.start()
        return True

    def _on_db_loader_rows(self, rows: list):
        """Queued for the sliced adder (_flush_live_hits), not added here:
        the loader sends every saved hit at once, and adding them as they
        arrived kept the window busy until the last one was in."""
        self._live_hit_buffer.extend(
            (filename, offset, context, None, None, None, None, None)
            for filename, offset, context in rows)
        if not self._live_hit_flush_scheduled:
            self._live_hit_flush_scheduled = True
            QTimer.singleShot(0, self._flush_live_hits)

    def _on_db_loader_finished(self, total: int):
        self._after_hits_added(lambda: self._on_db_loader_finished_now(total))

    def _on_db_loader_finished_now(self, total: int):
        self.search_layout_combo.setEnabled(True)
        db_key = self._db_loader_db_key or self._db_loader_term
        term, scope_label = _decode_search_key(db_key)
        scope_tag = f" in {scope_label}" if scope_label != 'all files' else ''
        done, total_files = self._search_incomplete_files
        if done or total_files:
            self._set_incomplete_banner(done, total_files)
            self.search_status.setText(
                f"'{term}'{scope_tag} — {total:,} hit{'s' if total != 1 else ''} "
                f"(incomplete — {done:,} of {total_files:,} files searched)")
        else:
            self.search_status.setText(
                f"'{term}'{scope_tag} — {total:,} hit{'s' if total != 1 else ''} (from cache)")
        if self._current_scope_ui_paths:
            n = len(self._current_scope_ui_paths)
            self._search_scope_files_btn.setText(f"Files searched ({n:,})")
            self._search_scope_files_btn.setVisible(True)
        else:
            self._search_scope_files_btn.setVisible(False)
        self._sa_content_done(False)

    # ── Search lifecycle ──────────────────────────────────────────────────────

    def _reset_search_for_archive(self):
        """Clear the previous archive's search state."""
        self._current_scope_ui_paths = None
        self._set_incomplete_banner()   # clear any banner left from the previous archive
        self.search_results_model.clear()
        self._search_folder_items.clear()
        self._search_file_items.clear()
        self._search_reset_hit_store()
        self.search_layout_combo.setEnabled(True)
        self._set_search_results_layout(self.search_mode_combo.currentData() == 'names')
        self._search_generation += 1
        self.search_field.clear()
        self.search_status.setText("")
        self._search_scope_files_btn.setVisible(False)

    def _current_header_scan_tier(self) -> tuple[int, int]:
        """(complete_tier, requested_tier) for the current case.

        A LOCAL read of the same two case_settings keys
        FastZipBrowser._refresh_header_scan_indicator (ffs-explorer.py)
        already reads, rather than importing that method's own dict —
        app/ modules never import from ffs-explorer.py (see e.g. the
        DATABASE_ constant a few lines up in this same file, deliberately
        kept as its own local copy for the identical reason). The tier
        LABEL text itself still comes from `self._HEADER_SCAN_TIER_TEXT`
        (accessed as a plain instance attribute at call time, since this
        mixin ends up part of the same FastZipBrowser class that defines
        it) so the wording can never drift from what the blue banner
        already shows — only this (complete_tier, requested_tier) pair
        is re-read here, never a second copy of the wording."""
        if not self._case_dir:
            return 0, 0
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                complete_tier = int(load_case_setting(db, 'header_scan_complete_tier', '0'))
                requested_tier = int(load_case_setting(db, 'header_scan_tier', '0'))
        except Exception:
            return 0, 0
        return complete_tier, requested_tier

    def _start_keyword_search(self):
        term = self.search_field.text().strip()
        if not term or not self.zip_path or not self.search_btn.isEnabled():
            return
        if self.search_mode_combo.currentData() == 'names':
            return self._start_keyword_search_run(term)
        if self.search_mode_combo.currentData() == 'unified_log':
            return self._ul_start(term)
        if self.search_mode_combo.currentData() == 'reports':
            return self._rs_start(term)
        if self.search_mode_combo.currentData() == 'all':
            self._sa_begin(term)         # then the content search, as Keyword mode
        skip_once = getattr(self, '_skip_search_reminder_once', False)
        self._skip_search_reminder_once = False
        # What Process Case has not done yet. Counting the archives not
        # unpacked walks every file (A-101: never on the window thread), so
        # it and the case-DB reads run off the window; the reminder and the
        # search follow when the answer is back.
        gen = self._search_generation
        self.search_status.setText("Checking what Process Case has done…")
        self.search_btn.setEnabled(False)        # one check at a time

        def coverage():
            return (self._unextracted_archive_count(),
                    self._current_header_scan_tier()[0],
                    self._media_metadata_done())
        off_window.run('search coverage', coverage,
                       done=lambda r: self._start_keyword_search_checked(
                           term, skip_once, *r, gen=gen),
                       failed=lambda msg: self._start_keyword_search_unchecked(term, msg, gen))

    def _start_keyword_search_unchecked(self, term, message, gen):
        """The coverage check failed: search anyway, and say it was not checked."""
        self._start_keyword_search_checked(term, True, 0, 3, True, gen=gen)
        self.status_bar.showMessage(
            f"Could not check what Process Case has done ({message}); "
            "searched without the reminder", 10000)

    def _start_keyword_search_checked(self, term, skip_once, unextracted_archives,
                                      complete_tier, media_metadata_done, gen=None):
        from PySide6.QtWidgets import QMessageBox, QCheckBox
        self.search_status.setText("")
        self.search_btn.setEnabled(True)
        if gen is not None and gen != self._search_generation:   # another archive meanwhile
            self._sa_content_cancelled()
            return
        # LevelDB/IndexedDB indexing is DELIBERATELY NOT asked about here
        # at all — indexing itself is no longer even a search-time concern
        # (see FastZipBrowser._start_leveldb_auto_indexing, ffs-explorer.py,
        # which runs it automatically during ordinary case loading and
        # greys out this whole tab until it finishes). This dialog used
        # to also offer an "Index N LevelDB Folder(s)
        # Now" button alongside the archive one, per direct user
        # feedback ("if I want to do both it is not clear how... can we
        # just remove it and just process them without asking? it does
        # not take long") — two independent "process X first" choices
        # crammed into one dialog had no clear way to do BOTH in one
        # pass (picking one button returned immediately without
        # searching, and picking the other meant the first choice's own
        # gap was never addressed at all). Archives still get an actual
        # choice here because decompressing one can be slow and large;
        # LevelDB indexing measured at ~3-9s of CPU for a real 234-folder
        # archive doesn't need one.
        #
        # The header-scan TIER is a genuinely separate, third gap, added
        # 2026-09-20 per direct user feedback ("during search there is
        # now 3 reason to check more: header sql records, leveldb and
        # archive... without fully typing all the file we cannot pre
        # process the db or find the archive"): a low tier means an
        # extensionless/mistyped SQLite database or embedded archive can
        # be completely UNDISCOVERED, not merely left compressed once
        # found — _unextracted_archive_count() itself only ever counts
        # archives the header scan's own overrides already surfaced (see
        # that method's own `overrides = self._header_type_overrides`
        # dependency), so a low tier can silently make the archive count
        # above read as "nothing to do" when there's really more to find.
        # Shown whenever the tier hasn't reached the exhaustive Tier 3,
        # not only when a known archive is already waiting — the whole
        # point is that a low tier can hide the very existence of more to
        # find, not just leave a known one uncompressed. The default
        # button now goes to review/upgrade the tier (and select
        # archives) rather than searching immediately, since a Tier 3
        # scan can be slow and this is the one moment an examiner is
        # actively thinking about search completeness.
        #
        # Wording reworked 2026-09-22, collaboratively with the user
        # ("I don't like the text in the dialog... it should indicate
        # the current header tier and what has not been checked, and
        # then what that means"): the old text just restated the tier's
        # own single "Covers: ..." sentence; this version explicitly
        # states what IS and ISN'T checked at the current tier (from the
        # shared `self._HEADER_SCAN_TIER_COVERAGE` dict — see
        # ffs-explorer.py's own module-level definition and comment for
        # why it's a class attribute rather than a bare import), then a
        # separate "what this means" consequence line — only shown when
        # something is actually left unchecked (complete_tier < 3).
        # LevelDB was directly discussed and confirmed NOT tier-dependent
        # (its own folder is recognized by literal filenames — CURRENT,
        # *.ldb, *.log — already present in folder_map from the archive's
        # own file listing, never by magic-byte content scanning), so it
        # gets its own flat "always found" line rather than being folded
        # into the checked/not-checked framing above it.
        # Reworded 2026-11-22 (owner): the search now relies on Process Case
        # (archives unpacked, media searched by their saved metadata), so
        # the reminder just recommends running it first, naming only what
        # is not done yet, with a button that opens it.
        missing = []
        if unextracted_archives > 0:
            missing.append(f"{unextracted_archives:,} archive(s) not unpacked: the files "
                           "inside them are not searched")
        if not media_metadata_done:
            missing.append("Media metadata not extracted: pictures and videos are searched "
                           "only at their start and end, not by their metadata")
        if complete_tier < 1:
            missing.append("No header scan: files with a wrong or missing extension "
                           "(databases, archives, pictures) may be missed")
        if (missing and not skip_once
                and not getattr(self, '_search_coverage_reminder_muted', False)):
            box = QMessageBox(self)
            box.setWindowTitle("Run Process Case first?")
            box.setIcon(QMessageBox.Icon.Information)
            box.setText("For the most complete search, run Process Case first. "
                        "Not done yet in this case:\n\n"
                        + "\n".join(f"\u2022 {m}" for m in missing)
                        + "\n\nThe search starts by itself when Process Case finishes.")
            review_btn = box.addButton("Open Process Case\u2026",
                                       QMessageBox.ButtonRole.ActionRole)
            box.addButton("Search Now", QMessageBox.ButtonRole.AcceptRole)
            box.setDefaultButton(review_btn)
            mute_chk = QCheckBox("Don't remind me again this session")
            box.setCheckBox(mute_chk)
            box.exec()
            if mute_chk.isChecked():
                self._search_coverage_reminder_muted = True
            if box.clickedButton() is review_btn:
                self._open_process_dialog(preselect_nested=True,
                                          resume_search=True,
                                          auto_archive_selection=True)
                self._sa_content_cancelled()
                return
        # LevelDB/IndexedDB indexing is no longer done lazily here at
        # all — removed 2026-09-26, direct request, once
        # FastZipBrowser._start_leveldb_auto_indexing (ffs-explorer.py)
        # took over running it automatically during ordinary case
        # loading, with the Keyword Search tab itself greyed out
        # (center_tabs.setTabEnabled) until that indexing finishes — see
        # that method's own docstring. By the time this tab is even
        # reachable, indexing is guaranteed already done, so the
        # search-time fallback this used to need (a case where indexing
        # hadn't finished yet) can no longer occur.
        self._start_keyword_search_run(term)

    def _media_metadata_done(self) -> bool:
        """A complete media metadata run under the current stage rule
        (media_metadata_scan.STAGE_RULE: every text field saved) is on
        record for this case."""
        import media_metadata_scan
        from db_utils import load_last_run
        if not getattr(self, '_case_dir', None):
            return False
        try:
            with closing(_open_results_db(self._case_dir)) as db:
                run = load_last_run(db, 'media_metadata')
            return (run is not None and bool(run['complete'])
                    and (run['parser_version'] or 0) >= media_metadata_scan.STAGE_RULE)
        except Exception:
            return False

    def _start_keyword_search_run(self, term: str):
        """The actual search launch — split out of _start_keyword_search
        2026-09-19 so the Search Coverage reminder's own "Index LevelDB
        Folder(s) Now" button can defer this until
        _index_leveldb_folders_batched's on_done fires, rather than
        duplicating everything below it."""
        from PySide6.QtWidgets import QMessageBox
        self._stop_keyword_search()
        self._sa_content_started(term)    # Search All: its other parts start now
        self._set_incomplete_banner()
        names_only = self.search_mode_combo.currentData() == 'names'
        self.search_results_model.clear()
        self._search_generation += 1
        self._set_search_results_layout(names_only)
        self._search_folder_items.clear()
        self._search_file_items.clear()
        self._search_reset_hit_store()
        self._pending_db_hits.clear()
        self._live_hit_buffer.clear()
        self._search_hit_count = 0
        self._search_pending_workers = set()
        self._search_main_finish_stats = None

        scope = self.search_scope_combo.currentData()
        is_restricted = isinstance(scope, dict) or scope == 'selected'

        scoped_names, scoped_nested_map, scope_label, scope_ui_paths = self._resolve_search_scope(scope, names_only=names_only)
        self._current_scope_ui_paths = scope_ui_paths
        self._search_scope_files_btn.setVisible(False)

        if is_restricted and not (scope_ui_paths if names_only else scoped_names or scoped_nested_map):
            what = ("No files are currently selected."
                    if scope == 'selected'
                    else "This bookmark group has no entries yet.")
            QMessageBox.information(self, "Nothing to Search", what)
            self._sa_content_skipped("nothing in scope")
            return

        search_media_limited = scope in ('user_data', 'app_data')
        skip_entry = app_install_skip(self._adapter) if scope == 'user_data' else None
        if names_only:
            scope_label = f"{scope_label}, names and paths"
        elif search_media_limited:
            scope_label = f"{scope_label}, media metadata only"
        db_key = _encode_search_key(term, scope_label)
        self._current_search_db_key = db_key
        self._save_recent_search(db_key)
        if self._case_dir:
            _write_results_db(self._case_dir, lambda db: db.execute(
                'DELETE FROM search_results '
                'WHERE term_id=(SELECT id FROM search_index WHERE keyword=?)',
                (db_key,)))

        # The archive worker applies these scope rules to the mapped columns.
        worker_scope = scope if scope in ('app_data', 'all') else 'all'
        worker_exclude = (
            _CELLEBRITE_META_PREFIXES
            if worker_scope == 'all' and self._adapter.format == FfsAdapter.FORMAT_CELLEBRITE
            else ()
        )

        scope_tag = f" in {scope_label}" if scope_label != 'all files' else ''
        self.search_status.setText(f"Searching '{term}'{scope_tag}…")
        self.search_btn.setEnabled(False)
        self.search_layout_combo.setEnabled(False)
        self.search_stop_btn.setEnabled(True)

        self._search_progress_dlg = None

        # Registered BEFORE any worker starts, so a worker that happens to
        # finish (and fire its own .finished signal) before the next one
        # even gets constructed can't be mistaken for "everything's done"
        # — see _mark_search_subworker_done's own docstring for the real
        # bug this fixes.
        self._search_pending_workers = {'main'}

        if names_only:
            self._search_worker = None
        else:
            self._search_progress_dlg = SearchProgressDialog(term, parent=self)
            self._search_progress_dlg.cancelled.connect(self._cancel_keyword_search)
            self._search_worker = KeywordSearchWorker(
                self.zip_path, term,
                archive_names=scoped_names,
                scope=worker_scope,
                exclude_prefixes=worker_exclude,
                exclude_entry=self._ios_system_entry_check() if worker_scope == 'all' else None,
                case_dir=self._case_dir,
                media_head_tail=keyword_scan.MEDIA_HEAD_TAIL if search_media_limited else 0,
                media_meta=search_media_limited,
                resolve=self._adapter.resolve if search_media_limited else None,
                media_names=self._search_media_names() if search_media_limited else frozenset(),
                skip_entry=skip_entry)
            self._search_worker.status_update.connect(self._search_progress_dlg.append_status)
            self._search_worker.results_found.connect(self._on_search_results)
            self._search_worker.progress.connect(self._on_search_progress)
            self._search_worker.finished.connect(self._on_main_search_finished)
            self._search_worker.start()

            # Start nested archive search in parallel (scoped_nested_map is already
            # filtered for restricted scopes; for unrestricted scopes it equals
            # the full nested_archive_map).
            if scoped_nested_map:
                self._search_pending_workers.add('nested')
                self._nested_search_worker = NestedArchiveSearchWorker(
                    scoped_nested_map, term)
                self._nested_search_worker.result_found.connect(self._on_nested_search_result)
                self._nested_search_worker.progress.connect(self._on_search_hits_updated)
                self._nested_search_worker.finished.connect(self._on_nested_search_finished)
                self._nested_search_worker.start()

        # Start the LevelDB/IndexedDB search index in parallel too — added
        # 2026-09-19. Scoped to 'all'/'app_data' only for this first version
        # (a real, disclosed limitation, not silently pretended away):
        # 'selected'/bookmark scopes are about specific FILES, and mapping
        # those onto which decoded LevelDB RECORDS fall "inside" them isn't
        # implemented yet. App User Data uses the same path rule as the
        # archive search, including iOS and Android secondary profiles.
        if names_only:
            worker = self._make_name_search_worker(term, scope, scope_ui_paths=scope_ui_paths, resolved=True)
            self._name_search_worker = worker
            generation = self._search_generation

            def name_results(name, hits):
                if generation == self._search_generation:
                    self._on_search_results(name, hits)

            def names_finished(n):
                if generation == self._search_generation:
                    self._on_main_search_finished(n, worker.visited, worker.total, worker.was_stopped)

            worker.results_found.connect(name_results)
            worker.finished.connect(names_finished)
            worker.start()

        if not names_only and worker_scope in ('all', 'app_data'):
            self._search_pending_workers.add('leveldb')
            include_path = _is_app_user_path if worker_scope == 'app_data' else None
            if skip_entry is not None:
                resolve = self._adapter.resolve
                include_path = lambda p: not skip_entry(resolve(p))
            self._leveldb_search_worker = LevelDbSearchWorker(
                self._case_dir, term, include_path=include_path)
            self._leveldb_search_worker.result_found.connect(self._on_leveldb_search_result)
            self._leveldb_search_worker.progress.connect(self._on_search_hits_updated)
            self._leveldb_search_worker.finished.connect(self._on_leveldb_search_finished)
            self._leveldb_search_worker.start()

        if self._search_progress_dlg is not None:
            self._search_progress_dlg.exec()

    def _make_name_search_worker(self, term, scope, *, scope_ui_paths=None, resolved=False):
        """The file and folder name search for *scope* (Names & Paths mode
        and Search All; Keyword mode searches contents only since
        2026-12-11). None when a restricted scope holds nothing."""
        if not resolved and scope_ui_paths is None:
            _n, _m, _label, scope_ui_paths = self._resolve_search_scope(scope, names_only=True)
        if (isinstance(scope, dict) or scope == 'selected') and not scope_ui_paths:
            return None
        worker_scope = scope if scope in ('app_data', 'all') else 'all'
        worker_exclude = (
            _CELLEBRITE_META_PREFIXES
            if worker_scope == 'all' and self._adapter.format == FfsAdapter.FORMAT_CELLEBRITE
            else ()
        )
        skip_entry = app_install_skip(self._adapter) if scope == 'user_data' else None
        if scope_ui_paths is not None:
            in_scope = list(scope_ui_paths)
            files = [p for p in in_scope if p not in self.folder_map]
            folders = [p for p in in_scope if p in self.folder_map]
        else:
            files = self.full_metadata.copy() if hasattr(self.full_metadata, 'table') \
                else list(self.full_metadata)
            # the folder map itself when it is the mapped file: the
            # name-search process reads it there (name_search)
            folders = (self.folder_map.copy() if name_search.is_layered(self.folder_map)
                       else self._all_folder_names if hasattr(self, '_all_folder_names')
                       else list(self.folder_map))
        app_scope = worker_scope == 'app_data'
        system_entry = self._ios_system_entry_check()

        def include(path):
            return not app_scope or _is_app_user_path(path)

        def skip(name):
            return (bool(skip_entry and skip_entry(name))
                    or bool(system_entry and system_entry(name))
                    or name.lstrip('/').startswith(worker_exclude))

        return NameSearchWorker(
            term, files, folders, self._adapter.resolve, skip_entry=skip,
            include_path=include, full_path=True, is_folder=self.folder_map.__contains__,
            display_map=dict(self.guid_to_bundle) if self.guid_to_bundle else None)

    def _cancel_keyword_search(self):
        self._ul_stop()
        self._rs_stop()
        self._sa_stop()
        names = getattr(self, '_name_search_worker', None)
        if names and names.isRunning():
            names.stop()
        if self._search_worker and self._search_worker.isRunning():
            self._search_worker.stop()
        if self._nested_search_worker and self._nested_search_worker.isRunning():
            self._nested_search_worker.stop()
        if self._leveldb_search_worker and self._leveldb_search_worker.isRunning():
            self._leveldb_search_worker.stop()

    def _stop_keyword_search(self):
        self._ul_stop(wait=True)
        self._rs_stop(wait=True)
        names = getattr(self, '_name_search_worker', None)
        if names and names.isRunning():
            names.stop()
            names.wait()
        if self._search_worker and self._search_worker.isRunning():
            self._search_worker.stop()
            self._search_worker.wait()
        if self._nested_search_worker and self._nested_search_worker.isRunning():
            self._nested_search_worker.stop()
            self._nested_search_worker.wait()
        if self._leveldb_search_worker and self._leveldb_search_worker.isRunning():
            self._leveldb_search_worker.stop()
            self._leveldb_search_worker.wait()
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)

    def _on_search_results(self, name: str, results: list):
        # Buffer hits and insert them into the tree in batches — one tree
        # insert per signal freezes the GUI on terms with many thousands of hits.
        self._search_hit_count += len(results)
        self._pending_db_hits.append((name, results))   # expanded when saved
        self._live_hit_buffer.append((name, results))
        self._schedule_live_hit_flush()

    def _on_nested_search_result(self, virtual_ui_path: str, offset: int,
                                  context: str, stored_path: str, entry_path: str):
        self._search_hit_count += 1
        self._live_hit_buffer.append(
            (virtual_ui_path, offset, context, stored_path, entry_path, None, None, None))
        self._schedule_live_hit_flush()

    def _on_leveldb_search_result(self, folder_ui_path: str, record_index: int,
                                   offset: int, context: str, display_name: str,
                                   content_type: str):
        """LevelDbSearchWorker's own result_found handler — builds the same
        (folder -> file -> hit) tree shape every other hit already uses,
        with the record's own real display name (identical to what
        browsing that folder would show) as the "file," and an explicit
        "in decoded text" offset label (added 2026-09-19, direct design
        decision: this offset is a position within RENDERED/decoded
        text, never a real byte offset into the archive — labeling it
        plainly avoids it ever being mistaken for one, the same
        forensic-honesty bar this project holds every other citation to).

        display_name is sanitized for the '/' -> '∕' (U+2215 DIVISION
        SLASH) substitution before being combined into the tree's own
        "filename" path string — a real, confirmed-necessary fix: a
        genuine record display name routinely contains a literal URL
        ("https://mlb.com - PubMatic_USP"), and _search_add_hit's own
        folder/basename split (`filename.rsplit('/', 1)`) would otherwise
        silently misparse the URL's own slashes as extra, bogus tree
        nesting levels rather than as part of one file's own name."""
        safe_name = display_name.replace('/', '∕')
        filename  = f"{folder_ui_path}/{safe_name}"
        offset_label = f"{offset:,} (in decoded text)"
        self._search_hit_count += 1
        self._live_hit_buffer.append(
            (filename, offset, context, None, None, folder_ui_path, record_index, offset_label))
        self._schedule_live_hit_flush()

    def _on_search_hits_updated(self, *_args):
        """Lightweight progress refresh for the nested-archive/LevelDB
        search passes — added 2026-09-20 alongside the "0 hits shown at
        completion" fix. These workers have their own real progress, but
        not in the same units as the main worker's file-scan count that
        drives the dialog's progress BAR (entries scanned vs. LevelDB
        rows checked vs. files scanned) — so this only refreshes the
        'hits so far' text, via the dialog's own update_hit_count, rather
        than trying to force an apples-to-oranges done/total into the
        bar. *_args absorbs whatever (done, total) shape the calling
        worker's own progress signal happens to carry — this handler
        only cares that A tick happened, not its specific numbers."""
        hits = len(self._search_file_items)
        self._update_search_status_bar()
        if self._search_progress_dlg:
            self._search_progress_dlg.update_hit_count(hits)

    def _schedule_live_hit_flush(self):
        if not self._live_hit_flush_scheduled:
            self._live_hit_flush_scheduled = True
            QTimer.singleShot(100, self._flush_live_hits)

    _FLUSH_SLICE_S = 0.04   # GUI time per flush before yielding to events

    def _flush_live_hits(self, drain: bool = False):
        """Add buffered hits to the tree. Normally stops after
        _FLUSH_SLICE_S and schedules the rest, so the window keeps
        responding however fast hits arrive; drain=True adds them all."""
        self._live_hit_flush_scheduled = False
        if not self._live_hit_buffer:
            self._run_after_hits_added()
            return
        buf = self._live_hit_buffer
        deadline = time.monotonic() + self._FLUSH_SLICE_S
        i = 0
        self.search_results_view.setUpdatesEnabled(False)
        try:
            for i, entry in enumerate(buf, 1):
                if len(entry) == 2:      # (name, [(offset, context), ...])
                    self._search_add_file_hits(*entry)
                else:
                    (name, offset, context, stored_path, entry_path,
                     leveldb_folder, leveldb_record_index, offset_label) = entry
                    self._search_add_hit(name, offset, context,
                                         stored_path=stored_path, entry_path=entry_path,
                                         leveldb_folder=leveldb_folder,
                                         leveldb_record_index=leveldb_record_index,
                                         offset_label=offset_label)
                if not drain and (i & 63) == 0 and time.monotonic() >= deadline:
                    break
            self._search_apply_counts()
        finally:
            self.search_results_view.setUpdatesEnabled(True)
        del buf[:i]
        if buf:
            self._live_hit_flush_scheduled = True
            QTimer.singleShot(0, self._flush_live_hits)
        else:
            self._run_after_hits_added()

    def _after_hits_added(self, fn) -> None:
        """Run *fn* once every buffered hit is in the tree: now if none
        are waiting, else after the last slice of _flush_live_hits. Until
        2026-11-21 the end of a search added all the rest in one go
        (drain=True), and a saved search added every hit as it arrived;
        either froze the window for as long as it took. Dropped if the
        tree is cleared first (_search_reset_hit_store)."""
        if not self._live_hit_buffer:
            fn()
            return
        self._after_hits_added_cbs.append(fn)
        if not self._live_hit_flush_scheduled:
            self._live_hit_flush_scheduled = True
            QTimer.singleShot(0, self._flush_live_hits)

    def _run_after_hits_added(self) -> None:
        cbs, self._after_hits_added_cbs = self._after_hits_added_cbs, []
        for fn in cbs:
            fn()

    def _on_search_progress(self, done: int, total: int):
        hits = len(self._search_file_items)
        self.search_status.setText(
            f"Searching… {done:,}/{total:,} files  |  hits in {hits:,} file{'s' if hits != 1 else ''} so far")
        self._update_search_status_bar()
        if self._search_progress_dlg:
            self._search_progress_dlg.update_progress(done, total, hits)

    def _mark_search_subworker_done(self, name: str):
        """One of the (up to three) parallel search workers for the
        current search has finished. Only once ALL of them have (main,
        and whichever of nested/leveldb actually started for this
        search — see _search_pending_workers' own registration in
        _start_keyword_search_run) does the search genuinely count as
        complete.

        Real bug fixed 2026-09-20, by direct user report: the dialog
        used to declare "0 hits" and re-enable the search button the
        MOMENT the main archive worker finished — regardless of whether
        LevelDbSearchWorker/NestedArchiveSearchWorker were still running.
        Since a real LevelDB hit is very often the ONLY place a match
        exists at all (a UTF-16LE-encoded Chrome value re-decoded to
        UTF-8 for search never matches its own raw on-disk bytes), the
        examiner would see the real hit appear in the results tree a
        moment AFTER being told the search was already complete with
        nothing found — confirmed directly against the user's own real
        report, not assumed."""
        self._search_pending_workers.discard(name)
        if not self._search_pending_workers and self._search_main_finish_stats is not None:
            total_hits, files_done, files_total, stopped = self._search_main_finish_stats
            self._finalize_search_results(total_hits, files_done, files_total, stopped)

    def _on_main_search_finished(self, total_hits: int, files_done: int, files_total: int,
                                 stopped: bool):
        self._search_main_finish_stats = (total_hits, files_done, files_total, stopped)
        self._mark_search_subworker_done('main')

    def _on_nested_search_finished(self, hits: int, files_done: int, files_total: int):
        self._mark_search_subworker_done('nested')

    def _on_leveldb_search_finished(self, total_hits: int):
        self._mark_search_subworker_done('leveldb')

    def _finalize_search_results(self, total_hits: int, files_done: int, files_total: int,
                                 stopped: bool):
        """The REAL "declare the search complete" step — runs once every
        worker started for this search has genuinely finished (see
        _mark_search_subworker_done), never just the first/fastest one.
        total_hits/files_done/files_total/stopped are the MAIN worker's
        own numbers (the only one that tracks "files scanned" and "was
        this interrupted" at all — nested/leveldb have no equivalent
        concept of "total files in the archive"); the hit COUNT/FILE
        COUNT actually shown to the examiner
        (self._search_hit_count / len(self._search_file_items)) is the
        TRUE combined total across all three sources, incremented by
        each one's own result handler as hits arrive — never any single
        worker's own count alone. Runs once the buffered hits are all in
        the tree, added in slices (_after_hits_added), so the counts are
        the full ones."""
        self._after_hits_added(lambda: self._finalize_search_results_now(
            total_hits, files_done, files_total, stopped))

    def _finalize_search_results_now(self, total_hits: int, files_done: int,
                                     files_total: int, stopped: bool):
        self.search_btn.setEnabled(True)
        self.search_stop_btn.setEnabled(False)
        db_key  = self._current_search_db_key or self.search_field.text().strip()
        term, scope_label = _decode_search_key(db_key)
        scope_tag = f" in {scope_label}" if scope_label != 'all files' else ''
        n_files = len(self._search_file_items)
        names_only = scope_label.endswith(', names and paths')
        hits_label = (f"{n_files:,} matching file or folder name{'s' if n_files != 1 else ''}"
                      if names_only else f"hits in {n_files:,} file{'s' if n_files != 1 else ''}")
        dlg     = self._search_progress_dlg

        complete       = 0 if stopped else 1
        files_searched = files_done  if stopped else files_total
        total_files    = files_total

        # Saved on the writer thread; these lists are handed over, not
        # cleared, so the next search can't change them mid-write.
        pending, self._pending_db_hits = self._pending_db_hits, []
        scope_paths = self._current_scope_ui_paths

        def save(db):
            db.execute(
                'UPDATE search_index SET complete=?, files_searched=?, total_files=? '
                'WHERE keyword=?',
                (complete, files_searched, total_files, db_key)
            )
            term_row = db.execute(
                'SELECT id FROM search_index WHERE keyword=?', (db_key,)
            ).fetchone()
            if term_row:
                term_id = term_row[0]
                if pending:
                    db.executemany(
                        'INSERT INTO search_results (term_id, filename, offset, context) '
                        'VALUES (?,?,?,?)',
                        ((term_id, f, o, c) for f, hits in pending for o, c in hits)
                    )
                if scope_paths is not None:
                    save_search_scope_files(db, term_id, scope_paths)
        if self._case_dir:
            _write_results_db(self._case_dir, save)
        if self._current_scope_ui_paths is not None:
            n = len(self._current_scope_ui_paths)
            self._search_scope_files_btn.setText(f"Files searched ({n:,})")
            self._search_scope_files_btn.setVisible(True)

        if stopped:
            if dlg:
                dlg.mark_interrupted(n_files)
            self._set_incomplete_banner(files_searched, total_files)
            archive_error = getattr(self._search_worker, "archive_error", "")
            reason = archive_error or "interrupted"
            self.search_status.setText(
                f"'{term}'{scope_tag} — partial search, {reason} ({hits_label})")
        else:
            if dlg:
                dlg.mark_finished(n_files, self._search_hit_count)
            self._set_incomplete_banner()
            self.search_status.setText(
                f"'{term}'{scope_tag} — {hits_label}")
        self._update_search_status_bar()
        if not names_only:
            for col in range(self.search_results_model.columnCount()):
                self.search_results_view.resizeColumnToContents(col)

        # Last step of the search, per direct design instruction — never
        # interleaved with the search itself, and never for a search with
        # no hits at all. See TODO.md item 1 / _start_sql_hit_discovery.
        if not names_only:
            self._start_sql_hit_discovery()
        self.search_layout_combo.setEnabled(True)
        self._sa_content_done(stopped)
