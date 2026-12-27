"""Process Case's stage threads: each runs one process_stages stage in the stage process (or on its thread), plus the integrity check's sidecar-hash reading. Moved from ffs-explorer.py."""
import header_scan
import os
import process_stages
import re
import stage_host
import startup_log
import traceback
import zlib
from adapters import FfsAdapter
from db_utils import ResultsNotSaved
from process_stages import _resolve_file_candidates, _save_header_types_now
from zip_cd_cache import CachedZipView, load as _cd_cache_load
from PySide6.QtCore import QThread, Signal


def _run_stage(host, fn: str, kwargs: dict, events: dict | None = None, cancel_check=None):
    """process_stages.<fn>(**kwargs) in Process Case's stage process
    (*host*, stage_host.StageHost) or, with no host or one that could not
    start, on this thread as before (logged). *events*: the stage's
    callbacks by keyword. stage_host.StageFailed (the stage raised, or its
    process ended) is left to the caller: never run again here."""
    events = dict(events or {})
    if host is not None:
        try:
            return host.call(fn, kwargs, events, cancel_check)
        except stage_host.HostUnavailable as exc:
            startup_log.message('warning', f"Process Case: no stage process ({exc}); "
                                           "this stage runs in the window's process")
    if fn not in stage_host._NO_CANCEL:
        events['cancel_check'] = cancel_check
    return getattr(process_stages, fn)(**kwargs, **events)


class _StageThread(QThread):
    """A Process Case stage's thread: waits for the stage process (*host*)
    or runs the stage itself. *failed_text* says why the stage ended
    without its result (stage_host.StageFailed); stage_failed carries it."""
    stage_failed = Signal(str)

    def __init__(self, parent=None, host=None):
        super().__init__(parent)
        self._host = host
        self.failed_text = ''

    def _stage(self, fn: str, kwargs: dict, events: dict | None = None, cancel_check=None):
        """Any error becomes StageFailed: a stage thread that raised used to
        end without its done signal, and the dialog waited for it forever."""
        try:
            return _run_stage(self._host, fn, kwargs, events,
                              cancel_check or self.isInterruptionRequested)
        except (stage_host.StageFailed, process_stages.StageSkipped):
            raise
        except ResultsNotSaved as exc:
            raise stage_host.StageFailed(str(exc)) from exc
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)[-3:]
            at = ' <- '.join(f'{os.path.basename(f.filename)}:{f.lineno} {f.name}'
                             for f in reversed(tb))
            raise stage_host.StageFailed(f'{type(exc).__name__} at {at}') from exc

    def _stage_failed_with(self, exc) -> None:
        self.failed_text = str(exc) or type(exc).__name__
        startup_log.message('warning', f"Process Case stage failed: {self.failed_text}")
        self.stage_failed.emit(self.failed_text)


class HeaderScanWorker(_StageThread):
    """The header scan (process_stages.header_scan) on a thread: re-running
    a header scan after the case is loaded."""
    progress = Signal(int)   # remaining count
    done     = Signal(object)  # {ui_path: detected_type}, saved (object: off_window, no Qt copy)

    def __init__(self, zip_path, ui_metadata, ffs_adapter, delta=None, case_dir=None, tier: int = 1,
                 host=None):
        super().__init__(host=host)
        self._zip_path        = zip_path
        self._ui_metadata     = ui_metadata
        self._adapter         = ffs_adapter
        self._delta           = delta
        self._case_dir        = case_dir
        self.tier              = tier
        self.copies_read_once = 0

    def run(self):
        try:
            results, self.copies_read_once = self._stage('header_scan', dict(
                zip_path=self._zip_path, case_dir=self._case_dir,
                ui_metadata=self._ui_metadata, ffs_adapter=self._adapter,
                delta=self._delta, tier=self.tier), {'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            results = {}
        self.done.emit(results)


class SingleFileScanWorker(QThread):
    """Scan file headers for a specific list of ui_paths (not just 'Other' files)."""
    done = Signal(object)   # {ui_path: detected_type}

    def __init__(self, zip_path, ui_paths, ffs_adapter, delta=None, case_dir=None):
        super().__init__()
        self._zip_path        = zip_path
        self._ui_paths        = ui_paths
        self._ffs_adapter     = ffs_adapter
        self._delta           = delta
        self._case_dir        = case_dir

    def run(self):
        # A real .zcd-backed CachedZipView, never a raw zipfile.ZipFile —
        # previously missing entirely (case_dir was never threaded
        # through to this worker at all), so _resolve_file_candidates'
        # own former internal fallback was ALWAYS exercised for every
        # single-file rescan. .zcd is already guaranteed present by the
        # time this worker can run (only reachable from an already-loaded
        # case), so this is never actually a loss of real coverage.
        infos = _cd_cache_load(self._zip_path, self._case_dir) if self._case_dir else None
        z = CachedZipView(self._zip_path, infos) if infos is not None else None
        candidates = _resolve_file_candidates(
            self._zip_path, self._ui_paths, self._ffs_adapter,
            z=z, delta=self._delta,
        )
        if not candidates:
            self.done.emit({})
            return
        results = header_scan.scan_entries(self._zip_path, candidates)
        _save_header_types_now(self._case_dir, results, 'header rescan')
        self.done.emit(results)


class NestedArchiveWorker(_StageThread):
    """Unpacks Archive-type files from the FFS zip into
    case_dir/nested_archives/ and records each in casecache.db
    (process_stages.unpack_archives) on a thread."""

    progress      = Signal(int, int, str) # (done, total, ui_path currently being processed)
    item_done     = Signal(str, bool)    # (ui_path, success)
    item_error    = Signal(str, str)     # (ui_path, error_message)
    types_updated = Signal(object)       # {ui_path: "JSON — gzip", ...}, saved
    finished      = Signal(int, int, int)  # (success_count incl. already done, error_count, newly extracted)

    def __init__(self, zip_path, case_dir, candidates, ui_metadata,
                 ffs_adapter, delta=None, parent=None, host=None):
        super().__init__(parent, host=host)
        self._zip_path        = zip_path
        self._case_dir        = case_dir
        self._candidates      = candidates      # list of ui_path strings
        self._ui_metadata     = ui_metadata
        self._adapter         = ffs_adapter
        self._delta           = delta

    def run(self):
        try:
            res = self._stage('unpack_archives', dict(
                zip_path=self._zip_path, case_dir=self._case_dir, candidates=self._candidates,
                ui_metadata=self._ui_metadata, ffs_adapter=self._adapter),
                {'progress': self.progress.emit, 'item_done': self.item_done.emit,
                 'item_error': self.item_error.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            res = {'ok': 0, 'err': 0, 'new': 0, 'gzip_types': {}}
        if res['gzip_types']:
            self.types_updated.emit(res['gzip_types'])
        self.finished.emit(res['ok'], res['err'], res['new'])


_SHA256_HEX_RE = re.compile(rb'[0-9a-fA-F]{64}')


def _integrity_sidecar_path(zip_path: str, ffs_adapter) -> tuple:
    """Return (sidecar_path | None, kind_label, candidate_names) for the
    capture record file.

    Cellebrite extractions ship a .ufd named like the FFS zip.  GrayKey
    ships a .pdf report named after the bare device UDID — the zip adds a
    suffix (e.g. 00008110-0008196A2299401E_files_full.zip comes with
    00008110-0008196A2299401E.pdf) — so the stem truncated at the first
    underscore is also tried."""
    base = os.path.splitext(zip_path)[0]
    if ffs_adapter.format == FfsAdapter.FORMAT_GRAYKEY:
        # 1. Hash sidecar shipped with the extraction: <name>.zip.sha256
        candidates = [zip_path + ext for ext in ('.sha256', '.SHA256')]
        for path in candidates:
            if os.path.isfile(path):
                return path, 'SHA256 hash file', candidates
        # 2. PDF report named after the device UDID
        folder, stem = os.path.split(base)
        stem = stem.split('_', 1)[0]
        pdf_candidates = [os.path.join(folder, stem + ext)
                          for ext in ('.pdf', '.PDF')]
        candidates += pdf_candidates
        for path in pdf_candidates:
            if os.path.isfile(path):
                return path, 'GrayKey PDF report', candidates
        # The report's serial does not always match the zip's, but the model
        # prefix before the dash (e.g. '00008110-') is shared — look for a
        # PDF starting with it, then fall back to a lone PDF in the folder.
        try:
            pdfs = [os.path.join(folder, n) for n in os.listdir(folder)
                    if n.lower().endswith('.pdf')]
        except OSError:
            pdfs = []
        if '-' in stem:
            prefix = stem.split('-', 1)[0] + '-'
            prefixed = [p for p in pdfs
                        if os.path.basename(p).startswith(prefix)]
            if len(prefixed) == 1:
                return prefixed[0], 'GrayKey PDF report', candidates
        if len(pdfs) == 1:
            return pdfs[0], 'GrayKey PDF report', candidates
        return None, 'GrayKey capture record (.sha256 or PDF report)', candidates
    kind = 'Cellebrite UFD file'
    candidates = [base + ext for ext in ('.ufd', '.UFD')]
    for path in candidates:
        if os.path.isfile(path):
            return path, kind, candidates
    return None, kind, candidates


_PDF_ESCAPES = {0x6e: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12,
                0x28: 0x28, 0x29: 0x29, 0x5c: 0x5c}


def _pdf_unescape(b: bytes) -> bytes:
    """Resolve backslash escapes (\\(, \\), \\\\, \\n, octal…) in a PDF string."""
    out, i = bytearray(), 0
    while i < len(b):
        c = b[i]
        if c == 0x5c and i + 1 < len(b):
            n = b[i + 1]
            if n in _PDF_ESCAPES:
                out.append(_PDF_ESCAPES[n])
                i += 2
                continue
            if 0x30 <= n <= 0x37:           # octal escape, 1-3 digits
                j, digits = i + 1, b''
                while j < len(b) and len(digits) < 3 and 0x30 <= b[j] <= 0x37:
                    digits += bytes([b[j]])
                    j += 1
                out.append(int(digits, 8) & 0xFF)
                i = j
                continue
        out.append(c)
        i += 1
    return bytes(out)


def _extract_sidecar_hashes(path: str) -> set:
    """Return every 64-hex-digit string in the sidecar file, lowercased.

    For PDFs, FlateDecode streams are decompressed and the text-show
    strings unescaped.  GrayKey/VeraKey reports encode text as UTF-16BE
    (each character preceded by a NUL byte), so a null-stripped variant
    of the text is scanned as well.  Over-collecting is harmless: a stray
    candidate can never equal the zip's real SHA256 by accident."""
    with open(path, 'rb') as f:
        raw = f.read()
    hashes = {m.group(0).lower().decode() for m in _SHA256_HEX_RE.finditer(raw)}
    if path.lower().endswith('.pdf'):
        string_re = re.compile(rb'\(((?:[^()\\]|\\.)*)\)')
        for m in re.finditer(rb'stream\r?\n(.*?)endstream', raw, re.DOTALL):
            try:
                data = zlib.decompress(m.group(1))
            except zlib.error:
                continue
            segs = [_pdf_unescape(s.group(1))
                    for s in string_re.finditer(data)]
            for text in (data,
                         b'\n'.join(segs),                       # one string per cell
                         b''.join(segs),                         # hash split across strings
                         b'\n'.join(segs).replace(b'\x00', b''),  # UTF-16BE text
                         b''.join(segs).replace(b'\x00', b'')):
                hashes.update(h.group(0).lower().decode()
                              for h in _SHA256_HEX_RE.finditer(text))
    return hashes


class IntegrityCheckWorker(_StageThread):
    """Computes the SHA256 of the FFS zip in a background thread
    (process_stages.integrity_hash)."""
    # 'qint64' — a plain int signal is 32-bit in C++ and overflows past 2 GB
    progress = Signal('qint64', 'qint64')   # (bytes_done, bytes_total)
    done     = Signal(str)                  # computed hex digest, '' on cancel/error

    def __init__(self, zip_path: str, parent=None, host=None):
        super().__init__(parent, host=host)
        self._zip_path = zip_path

    def run(self):
        try:
            digest = self._stage('integrity_hash', dict(zip_path=self._zip_path),
                                 {'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            digest = ''
        self.done.emit(digest)


class EmbeddedMediaScanWorker(_StageThread):
    """The embedded-media sweep (process_stages.embedded_media_sweep: the
    design, the processing registry and the known-noise skip list are
    described there and in app/embedded_media_scan.py) on a thread. Owns
    its own archive reader, never the window's. *skip_entries* is the skip
    list already loaded by the caller, None when it is off for this run."""
    discovery_done = Signal(int, int, int, int, int)   # (n_databases, n_plists, n_already_scanned, n_skip_listed, n_cache_records)
    progress       = Signal(int, int, str, int, object)  # (index, total, ui_path, file_size, counts)
    finished_scan  = Signal(dict)               # summary dict (process_stages.embedded_media_sweep)

    def __init__(self, zip_path, case_dir, ui_metadata, header_type_overrides,
                 ffs_adapter, delta=None, scan_folders=None, skip_entries=None,
                 guid_to_bundle=None, folder_map=None, parent=None, host=None):
        super().__init__(parent, host=host)
        self._zip_path        = zip_path
        self._case_dir        = case_dir
        self._ui_metadata     = ui_metadata
        self._overrides       = header_type_overrides
        self._adapter         = ffs_adapter
        self._delta           = delta
        self._scan_folders    = scan_folders   # None = everywhere
        self._skip_entries    = skip_entries   # None = skip-list feature off
        # a candidate's GUID → bundle id before the skip-list check
        # (FfsAdapter.canonical_app_path, 2026-10-10)
        self._guid_to_bundle  = guid_to_bundle or {}
        self._folder_map      = folder_map

    def run(self):
        try:
            summary = self._stage('embedded_media_sweep', dict(
                zip_path=self._zip_path, case_dir=self._case_dir,
                ui_metadata=self._ui_metadata, overrides=self._overrides,
                ffs_adapter=self._adapter, delta=self._delta, scan_folders=self._scan_folders,
                skip_entries=self._skip_entries, guid_to_bundle=self._guid_to_bundle,
                folder_map=self._folder_map),
                {'discovery': self.discovery_done.emit, 'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            summary = {'error': self.failed_text}
        self.finished_scan.emit(summary)


class MediaMetadataScanWorker(_StageThread):
    """EXIF/video-container metadata (process_stages.media_metadata) on a
    thread: the main archive's pictures and videos in scan_folders()
    (_collect_media_metadata_candidates), plus *local_candidates*
    [(ui_path, source, ext)] for unpacked and embedded files (None: read
    from the case folder on this thread,
    process_stages.local_media_metadata_candidates). *header_type_overrides*
    None: read on this thread."""
    progress = Signal(int)   # remaining count (combined, both sources)
    done     = Signal(object)  # {ui_path: {field: value, ...}}, already saved

    def __init__(self, zip_path, case_dir, ui_metadata, ffs_adapter,
                 header_type_overrides, local_candidates, delta=None, run_type=None,
                 host=None):
        super().__init__(host=host)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._ui_metadata = ui_metadata
        self._adapter = ffs_adapter
        self._overrides = header_type_overrides
        self._local_candidates = local_candidates
        self._delta = delta
        self._run_type = run_type    # run_log entry; ProcessDialog's next open reads it

    def run(self):
        kwargs = dict(zip_path=self._zip_path, case_dir=self._case_dir,
                      ui_metadata=self._ui_metadata, ffs_adapter=self._adapter,
                      overrides=self._overrides, local_candidates=self._local_candidates,
                      delta=self._delta)
        if self._run_type is not None:
            kwargs['run_type'] = self._run_type
        try:
            results = self._stage('media_metadata', kwargs, {'progress': self.progress.emit})
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            results = {}
        self.done.emit(results)


class DuplicateDetectionWorker(_StageThread):
    """Duplicate detection (process_stages.duplicates: size+CRC32, MD5 to
    confirm, A-69–A-71) on a thread. *confirm_group*: duplicate_scan's,
    None reads every group."""
    progress = Signal(int, int)    # done, total (total = real candidates only, after the free size+CRC32 filter AND the inode shortcut)
    collected = Signal(int)        # number of files considered, once found
    skipped  = Signal(str)         # reason the stage could not run at all
    done     = Signal(object, bool)  # {ui_path: {'md5':, 'size':, 'group_size':}} (already saved), complete

    def __init__(self, zip_path, case_dir, ui_metadata, ffs_adapter, run_type,
                 confirm_group=None, host=None):
        super().__init__(host=host)
        self._zip_path = zip_path
        self._case_dir = case_dir
        self._ui_metadata = ui_metadata
        self._adapter = ffs_adapter
        self._run_type = run_type
        self._confirm_group = confirm_group
        self.n_groups = 0

    def run(self):
        try:
            results, complete, self.n_groups = self._stage('duplicates', dict(
                zip_path=self._zip_path, case_dir=self._case_dir,
                ui_metadata=self._ui_metadata, ffs_adapter=self._adapter,
                run_type=self._run_type, confirm_group=self._confirm_group),
                {'collected': self.collected.emit, 'progress': self.progress.emit})
        except process_stages.StageSkipped as exc:
            self.skipped.emit(str(exc))
            return
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            results, complete = {}, False
        self.done.emit(results, complete)


class LevelDbIndexWorker(_StageThread):
    """Decodes planned LevelDB/IndexedDB folders for Keyword Search and
    saves their rows (process_stages.leveldb_index) on a thread. Each job
    comes from LevelDbViewerMixin.plan_leveldb_search_index, made on the
    GUI thread."""
    progress       = Signal(int, int)    # (folders done, total)
    finished_index = Signal(list, bool)  # ([(ui_path, reason)] not indexed, cancelled)

    def __init__(self, case_dir: str, jobs: list, version: str,
                 failed: list | None = None, cancel_check=None, parent=None):
        super().__init__(parent)      # on this thread: its jobs hold open archive handles
        self._case_dir = case_dir
        self._jobs = jobs
        self._version = version
        self._failed = list(failed or [])     # folders that failed while planning
        self._cancel_check = cancel_check

    def _stopping(self) -> bool:
        return self.isInterruptionRequested() or bool(
            self._cancel_check and self._cancel_check())

    def run(self):
        try:
            failed, cancelled = self._stage('leveldb_index', dict(
                case_dir=self._case_dir, jobs=self._jobs, version=self._version,
                failed=self._failed), {'progress': self.progress.emit}, self._stopping)
        except stage_host.StageFailed as exc:
            self._stage_failed_with(exc)
            failed = list(self._failed) + [(j.get('ui_path', '?'), self.failed_text)
                                           for j in self._jobs]
            cancelled = False
        self.finished_index.emit(failed, cancelled)
