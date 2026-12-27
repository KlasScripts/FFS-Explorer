"""Embedded-media scan of one file from the File Browser's menu (SingleFileEmbeddedMediaWorker, SingleFileEmbeddedMediaDialog). Moved from ffs-explorer.py."""
import header_scan
import os
import sqlite3
from contextlib import closing
from db_utils import ResultsNotSaved, _open_cache_db, _open_results_db, must_save, processing_registry_entry, replace_embedded_media_hits, save_cache_record_sources, save_processing_registry_entries
from keyword_search import format_byte_size
from process_stages import _build_cached_zip_view
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout


class SingleFileEmbeddedMediaWorker(QThread):
    """Manual, single-file "Search for Embedded Media" context-menu
    action — added 2026-09-23, direct request: "can we make it that for
    the 3 file types that we are looking for embedded that we can
    manually look for embedded files right click any file search for
    embedded media. it will check the header even if typed just in case
    wrong ext then if supported will look for media."

    Always re-checks the file's REAL magic bytes via
    embedded_media_scan.classify_container_type, regardless of its
    current Type label — the whole point of a manual per-file check is
    not trusting the label. Owns its own independent CachedZipView
    reader, same convention as EmbeddedMediaScanWorker (and every other
    worker in this file).

    **`processing_registry` check-first, added 2026-09-23** — same
    generic tracker EmbeddedMediaScanWorker's bulk sweep now uses (see
    its own docstring). Unless `force_rescan=True`, a file already
    scanned under the current embedded_media_scan.py logic version
    emits `already_processed` (with the prior entry's info) instead of
    silently redoing the work — the dialog offers a "Scan Anyway" button
    rather than deciding for the examiner."""
    unsupported       = Signal(str)   # the real detected type, for the message
    already_processed = Signal(dict) # prior processing_registry entry
    started_scan      = Signal(int)   # file_size, once classified as supported
    finished_scan     = Signal(dict)  # {'total_hits':, 'live_pictures':, ...} or {'error':}

    def __init__(self, zip_path, case_dir, ui_path, ffs_adapter,
                 force_rescan=False, parent=None):
        super().__init__(parent)
        self._zip_path     = zip_path
        self._case_dir     = case_dir
        self._ui_path      = ui_path
        self._adapter      = ffs_adapter
        self._force_rescan = force_rescan

    def run(self):
        import embedded_media_scan as ems

        z = _build_cached_zip_view(self._zip_path, self._case_dir)
        if z is None:
            self.finished_scan.emit({'error': 'Local .zcd cache not available'})
            return
        try:
            physical = self._adapter.resolve(self._ui_path)
            raw = z.open(physical).read()
        except Exception:
            self.finished_scan.emit({'error': 'Could not read this file from the archive'})
            return

        kind = ems.classify_container_type(raw)
        if kind is None and ems.cache_record_format(self._ui_path) in ('webkit', 'firefox'):
            kind = 'cache'          # no magic of its own: named by its path
        if kind is None:
            # A best-effort, honest label for what this file's real
            # content actually is (reusing the same magic-byte
            # classifier the Type column itself uses) — "not supported"
            # alone doesn't tell the examiner anything they didn't
            # already suspect; naming what WAS found does.
            detected = header_scan.classify_magic(raw[:16]) or 'Unrecognized content'
            self.unsupported.emit(detected)
            return

        current_version = ems.scan_logic_version()
        if not self._force_rescan and self._case_dir:
            try:
                with closing(_open_cache_db(self._case_dir)) as db:
                    entry = processing_registry_entry(
                        db, 'embedded_media_scan', self._ui_path)
            except Exception:
                entry = None
            if entry and entry['logic_version'] == current_version:
                self.already_processed.emit(entry)
                return

        self.started_scan.emit(len(raw))

        problems: list[str] = []

        def beside(ui_path):
            """The bytes of a file kept beside this one, None if there is none."""
            try:
                return z.open(self._adapter.resolve(ui_path)).read()
            except KeyError:
                return None
            except Exception as exc:
                problems.append(f"{ui_path.rsplit('/', 1)[-1]} could not be read ({exc})")
                return None

        wal_bytes = journal_bytes = partner = None
        if kind == 'sqlite':
            wal_bytes = beside(self._ui_path + '-wal')
            journal_bytes = beside(self._ui_path + '-journal')
        elif kind == 'cache' and self._ui_path.endswith('_s'):
            # a sparse cache file's Content-Type is in its '_0' record
            partner = beside(self._ui_path[:-2] + '_0')
        elif kind == 'cache' and ems.cache_record_format(self._ui_path) == 'webkit':
            # a WebKit record's body, when not inline
            partner = beside(self._ui_path + '-blob')

        scan_dir = os.path.join(self._case_dir, 'embedded_media')
        os.makedirs(scan_dir, exist_ok=True)
        try:
            rows = ems.scan_container(kind, self._ui_path, raw, scan_dir,
                                      'manual_single_file', wal_bytes=wal_bytes,
                                      partner_bytes=partner, journal_bytes=journal_bytes,
                                      problems=problems)
        except (OSError, MemoryError, sqlite3.Error) as exc:
            self.finished_scan.emit({'error': f'scanning stopped ({exc or type(exc).__name__})'})
            return

        counts = {'live_pictures': 0, 'live_videos': 0,
                 'recovered_pictures': 0, 'recovered_videos': 0}
        for r in rows:
            bucket = ('recovered' if r['recovered'] else 'live') + '_' + \
                    ('pictures' if r['media_kind'] == 'image' else 'videos')
            counts[bucket] += 1

        if self._case_dir:
            # Hits first: a file is only recorded as scanned once they are
            # saved, or the next sweep would skip it.
            try:
                with (must_save('the embedded media found'),
                      closing(_open_results_db(self._case_dir)) as db):
                    replace_embedded_media_hits(db, [self._ui_path], rows)
                    sources = [(r['source_ui_path'], r.get('source_url'), r.get('content_type_hint'))
                               for r in rows if r.get('source_kind') == 'cache']
                    if sources:
                        save_cache_record_sources(db, sources)
                with (must_save('the record of this scan'),
                      closing(_open_cache_db(self._case_dir)) as db):
                    save_processing_registry_entries(
                        db, 'embedded_media_scan',
                        [(self._ui_path, current_version, len(rows), problems)])
            except ResultsNotSaved as exc:
                self.finished_scan.emit({'error': str(exc)})
                return

        self.finished_scan.emit({
            'container_type': kind, 'total_hits': len(rows), 'problems': problems, **counts,
        })


def _not_fully(problems) -> str:
    """The paragraph saying what of a file was not scanned, '' if all was."""
    if not problems:
        return ''
    return "NOT FULLY SCANNED:\n" + '\n'.join(f'• {p}' for p in problems) + '\n\n'


class SingleFileEmbeddedMediaDialog(QDialog):
    """Progress/result dialog for the manual, single-file "Search for
    Embedded Media" context-menu action — a small, dedicated dialog,
    deliberately NOT ProcessDialog (that one is for the bulk, whole-
    archive sweep with its own scope/checkbox controls that make no
    sense for "just this one file"). All actual work happens in
    SingleFileEmbeddedMediaWorker; this dialog only ever reflects its
    signals.

    **"Scan Anyway" — added 2026-09-23** alongside the worker's own
    processing_registry check-first behavior: `show_already_processed`
    surfaces the prior result and offers `scan_anyway_requested` rather
    than silently either redoing or refusing the work — the caller
    (ffs-explorer.py's `_search_embedded_media_for_file`) reconnects to
    it and restarts with `force_rescan=True`."""
    scan_anyway_requested = Signal()

    def __init__(self, ui_path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Search for Embedded Media")
        self.setMinimumWidth(480)
        self._ui_path = ui_path
        self._worker: 'SingleFileEmbeddedMediaWorker | None' = None
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self._label = QLabel(f"Checking {ui_path.rsplit('/', 1)[-1]}…")
        self._label.setWordWrap(True)
        layout.addWidget(self._label)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._scan_anyway_btn = QPushButton("Scan Anyway")
        self._scan_anyway_btn.setVisible(False)
        self._scan_anyway_btn.clicked.connect(self.scan_anyway_requested.emit)
        btn_row.addWidget(self._scan_anyway_btn)
        self._close_btn = QPushButton("Close")
        self._close_btn.setEnabled(False)
        self._close_btn.clicked.connect(self.accept)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

    def _is_running(self) -> bool:
        return bool(self._worker and self._worker.isRunning())

    def closeEvent(self, event):
        # Same "can't close mid-scan" guard ProcessDialog already uses —
        # the Close button is itself disabled while running (see
        # show_unsupported/show_result, the only two places that enable
        # it), but the window's own [x] button reaches closeEvent
        # directly, bypassing that.
        if self._is_running():
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if self._is_running():
            return
        super().reject()

    def show_unsupported(self, detected_type: str):
        self._scan_anyway_btn.setVisible(False)
        name = self._ui_path.rsplit('/', 1)[-1]
        self._label.setText(
            f"\"{name}\" is not a supported file type for embedded media "
            f"recovery.\n\n"
            f"Its real content was checked directly (not just its name or "
            f"extension) and identified as: {detected_type}.\n\n"
            f"Embedded media recovery supports SQLite databases, property "
            f"lists (binary or XML) and web cache records.")
        self._close_btn.setEnabled(True)

    def show_already_processed(self, entry: dict):
        name = self._ui_path.rsplit('/', 1)[-1]
        count = entry.get('result_count', 0)
        found_msg = (f"found {count:,} item(s)" if count
                    else "found nothing")
        self._label.setText(
            f"\"{name}\" was already scanned for embedded media on "
            f"{entry.get('processed_at', 'an earlier date')} "
            f"({found_msg}), using the current recovery logic — "
            f"nothing has changed since, so it was not scanned again.\n\n"
            f"{_not_fully(entry.get('problems'))}"
            f"Choose \"Scan Anyway\" to run it again regardless.")
        self._scan_anyway_btn.setVisible(True)
        self._close_btn.setEnabled(True)

    def show_scanning(self, file_size: int):
        self._scan_anyway_btn.setVisible(False)
        self._label.setText(
            f"Scanning {self._ui_path.rsplit('/', 1)[-1]} "
            f"({format_byte_size(file_size)}) for embedded media…\n\n"
            f"This includes checking for content recovered from deleted "
            f"rows, which can take longer for a larger file.")

    def show_result(self, summary: dict):
        self._scan_anyway_btn.setVisible(False)
        if summary.get('error'):
            self._label.setText(f"Search failed: {summary['error']}")
            self._close_btn.setEnabled(True)
            return
        total = summary.get('total_hits', 0)
        pictures = summary.get('live_pictures', 0) + summary.get('recovered_pictures', 0)
        videos = summary.get('live_videos', 0) + summary.get('recovered_videos', 0)
        recovered = summary.get('recovered_pictures', 0) + summary.get('recovered_videos', 0)
        if total == 0:
            msg = f"No embedded media found in {self._ui_path.rsplit('/', 1)[-1]}."
        else:
            msg = (f"Found {total:,} item(s) in "
                  f"{self._ui_path.rsplit('/', 1)[-1]}: "
                  f"{pictures:,} picture(s), {videos:,} video(s).")
            if recovered:
                msg += f"\n{recovered:,} recovered from deleted content."
            msg += ("\n\nThis file now appears as a folder in the File "
                   "Browser, with the found media as its contents.")
        if summary.get('problems'):
            msg += "\n\n" + _not_fully(summary['problems']).rstrip()
        self._label.setText(msg)
        self._close_btn.setEnabled(True)
