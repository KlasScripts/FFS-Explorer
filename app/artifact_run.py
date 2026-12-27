"""artifact_run.py — running artifact parsers from the window: ArtifactRunnerDialog (Run Artifact Parsers: the list of reports for this case, parsers_for_case / parsers_for_case_saved, runner_list_ident) and ArtifactRunnerWorker (runs them, parallel_reports, takes each result into caseresults.db), with with_deleted_reports / with_required_reports (the reports a run adds) and the run-time labels. Moved verbatim from artifact_viewer.py (split step 3b); imported back there under the same names."""
from PySide6.QtCore import QSignalBlocker
from PySide6.QtCore import QThread
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from PySide6.QtGui import QColor
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QHeaderView
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QPlainTextEdit
from PySide6.QtWidgets import QPushButton
from PySide6.QtWidgets import QTreeWidget
from PySide6.QtWidgets import QTreeWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from artifact_db import write_artifact_results
from contextlib import closing
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from db_utils import _open_results_db
from db_utils import complete_run_log
from db_utils import load_last_run
from db_utils import start_run_log
from dialog_helpers import ERROR_STYLE
from dialog_helpers import note_label
from dialog_helpers import show_item_checkboxes
from parallel_reports import RecordingZipView as _RecordingZipView
from parallel_reports import earlier_capture_warnings as _earlier_capture_warnings
from zip_cd_cache import CachedZipView
from zip_cd_cache import load as _zcd_load
import artifact_categories
import os
import parallel_reports
import time


def _local_date(iso_str: str) -> str:
    """'YYYY-MM-DD' local-date for a stored UTC run_log ISO timestamp.

    Tool-provenance only (when the examiner ran this parser), never
    evidence — see ffs-explorer.py's _format_tool_ts_local for the fuller
    version (with UTC offset) used elsewhere; this one only needs the date.
    """
    if not iso_str:
        return ''
    try:
        dt_utc = datetime.strptime(iso_str, '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError:
        return iso_str[:10]
    return dt_utc.astimezone().strftime('%Y-%m-%d')


def _duration_label(seconds) -> str:
    if not seconds:
        return 'Off'
    for n, unit in ((86400, 'day'), (3600, 'hour')):
        if seconds % n == 0:
            k = seconds // n
            return f"{k} {unit}{'s' if k != 1 else ''}"
    return f"{seconds} seconds"


def _run_seconds_text(seconds) -> str:
    """How long a report took, for the run log ("4.2 s", "2 min 5 s")."""
    if seconds < 60:
        return f"{seconds:.1f} s"
    return f"{int(seconds // 60)} min {int(seconds % 60)} s"


def with_deleted_reports(selected: list) -> list:
    """*selected* with each main report's deleted-records reports (one per
    table, artifact_runner deleted_reports) right after it: they run
    whenever it runs, on the files it extracted (A-95, 2026-11-27). A
    deleted report chosen on its own is kept once, where it was."""
    out, seen = [], set()
    for script_name, mod in selected:
        if script_name in seen:
            continue
        out.append((script_name, mod))
        seen.add(script_name)
        for d in getattr(mod, 'deleted_reports', None) or ():
            if d.__name__ not in seen:
                out.append((d.__name__, d))
                seen.add(d.__name__)
    return out


def with_required_reports(selected, available):
    """Run an applicable prerequisite before the report that consumes it."""
    ordered = {}
    visiting = set()

    def add(script_name, module):
        if script_name in ordered:
            return
        if script_name in visiting:
            raise ValueError(f"Circular artifact report dependency: {script_name}")
        visiting.add(script_name)
        required = getattr(module, 'requires_report', None)
        if required in available:
            add(required, available[required])
        visiting.remove(script_name)
        ordered[script_name] = module

    for script_name, module in selected:
        add(script_name, module)
    return list(ordered.items())


class ArtifactRunnerWorker(QThread):
    log  = Signal(str)
    done = Signal()
    validate_pages = Signal(list, dict, object, object)

    def __init__(self, selected, zip_path, adapter, case_dir, platform: str,
                guid_to_bundle: dict | None = None):
        super().__init__()
        self._selected        = selected
        self._zip_path        = zip_path
        self._adapter         = adapter
        self._case_dir        = case_dir
        self._platform        = platform
        self.validate_pages.connect(self._start_page_validation, Qt.ConnectionType.QueuedConnection)
        self._guid_to_bundle  = guid_to_bundle or {}

    @Slot(list, dict, object, object)
    def _start_page_validation(self, rows, fields, done, results):
        try:
            from cache_page_validation import CachePageValidation
            validation = CachePageValidation(rows, fields, self)

            def finish(statuses):
                results.extend(statuses)
                validation.deleteLater()
                done.set()

            validation.finished.connect(finish)
            validation.progress.connect(
                lambda n, total: (n % 25 == 0 or n == total)
                and self.log.emit(f"  Checked {n:,} of {total:,} pages"))
            validation.start()
        except Exception:
            done.set()

    def _filter_cache_pages(self, rows, fields):
        from threading import Event
        from cache_page_validation import apply_page_validation

        completed = Event()
        results = []
        self.log.emit(f"  Checking previews for {len(rows)} cached pages…")
        self.validate_pages.emit(rows, fields, completed, results)
        completed.wait(timeout=15 * len(rows) + 10)
        kept, _ = apply_page_validation(rows, results)
        return kept

    def run(self):
        try:
            case_conn = _open_results_db(self._case_dir)
        except Exception as exc:
            self.log.emit(f"Could not open results database: {exc}")
            self.done.emit()
            return

        # CachedZipView (the local .zcd sidecar), never a raw
        # zipfile.ZipFile on the main archive: every use of zip_obj in
        # artifact_runner.py only calls .namelist()/.getinfo() on it and
        # reads bytes through ZipEntry. case_dir is always set for this
        # worker, so the .zcd exists.
        try:
            infos = _zcd_load(self._zip_path, self._case_dir)
            if infos is None:
                raise RuntimeError("Local .zcd cache not available")
            zip_obj = CachedZipView(self._zip_path, infos)
        except Exception as exc:
            self.log.emit(f"Could not open archive: {exc}")
            case_conn.close()
            self.done.emit()
            return

        # Real entry name -> the names of its earlier captures (A-72).
        # Empty for almost every archive, and then nothing is wrapped.
        earlier = parallel_reports.earlier_captures(infos)

        try:
            required = {getattr(module, 'requires_report', None) for _, module in self._selected}
            available = {}
            if required - {None}:
                from artifact_runner import list_artifacts
                names = zip_obj.namelist()
                for script_name, module in list_artifacts(self._platform):
                    if script_name in required:
                        matches = getattr(module, 'matches_archive_entry', None)
                        if matches is None or any(map(matches, names)):
                            available[script_name] = module
            items = with_deleted_reports(with_required_reports(self._selected, available))
            jobs = parallel_reports.plan_jobs(
                self._platform, items, parallel_reports.last_durations(case_conn))
            if self.parallel and len(jobs) > 1:
                left = self._run_on_pool(case_conn, jobs)
            else:
                left = jobs
            # work several reports of one in-process run share
            # (run_artifact's *shared*)
            shared = {}
            failed = set()
            for job in left:
                for script_name, module in job.items:
                    self._run_here(case_conn, zip_obj, earlier, script_name, module,
                                   shared, failed)
        except Exception as exc:
            self.log.emit(f"\nUnexpected error: {exc}")
        finally:
            case_conn.close()
            # CachedZipView holds no handle of its own (each read opens
            # and closes its own file): nothing to close here. A
            # zip_obj.close() left here once raised in this finally and
            # done was never emitted, so every caller waited forever.

        self.log.emit("\nAll selected parsers finished.")
        self.done.emit()

    # Worker processes for runs of more than one job (parallel_reports.py).
    # False runs every report in this thread, one at a time.
    parallel = True

    def _start_log(self, case_conn, script_name, module):
        try:
            import parser_versions
            version = parser_versions.get_current_version(self._platform, script_name)
            # device_wide parsers (app_report.py) derive has_parser/score
            # from the FULL set of available parsers: a coverage
            # fingerprint beside the per-script version lets the "newer
            # parser version available" banner also catch a DIFFERENT
            # parser having changed (parser_versions.get_coverage_fingerprint).
            fingerprint = (parser_versions.get_coverage_fingerprint(self._platform)
                           if getattr(module, 'device_wide', False) else None)
            return start_run_log(case_conn, f'artifact_{script_name}',
                                 parser_version=version, coverage_fingerprint=fingerprint)
        except Exception as exc:
            self.log.emit(f"  This run could not be recorded in the case ({exc}).")
            return None

    def _report_error(self, case_conn, run_id, error):
        self.log.emit(f"  Error: {error}")
        # The run stays incomplete; its error is kept so the report can say
        # why its rows are from an earlier run (_update_art_version_banner).
        if run_id is not None:
            try:
                case_conn.execute('UPDATE run_log SET notes=? WHERE id=?',
                                  (str(error)[:2000], run_id))
                case_conn.commit()
            except Exception:
                pass

    def _report_done(self, case_conn, script_name, module, run_id, count, seconds=None):
        took = f" ({_run_seconds_text(seconds)})" if seconds is not None else ""
        self.log.emit(f"  Done — {count} rows written{took}.")
        # What opening the report needs (filled columns, media paths, Chat
        # Groups), saved now so opening it never scans every row
        # (report_extras.py).
        if count:
            try:
                import report_extras
                report_extras.build_all(self._case_dir, script_name, module)
            except Exception as exc:
                self.log.emit(f"  Report extras not saved ({exc}); they are "
                              "worked out when the report is opened.")
        if run_id is not None:
            try:
                complete_run_log(case_conn, run_id, processed=count, output_rows=count)
            except Exception as exc:
                self.log.emit(f"  The run could not be recorded as complete ({exc}); "
                              "run this report again.")

    def _write_page_rows(self, case_conn, script_name, module, rows):
        """A cache pages report's rows: the page check (window's web views),
        then written as any report. Returns the count."""
        if rows:
            rows = self._filter_cache_pages(rows, module.replay_fields)
            for row in rows:
                row.pop('preview_validation')
        count = write_artifact_results(case_conn, script_name, rows)
        return count, rows

    def _run_here(self, case_conn, zip_obj, earlier, script_name, module, shared, failed):
        """One report in this thread (a run of one job, or when worker
        processes can't be used)."""
        from artifact_runner import run_artifact, take_open_notes
        prerequisite = getattr(module, 'requires_report', None)
        label = getattr(module, 'name', script_name)
        self.log.emit(f"Running: {label}…")
        reader = _RecordingZipView(zip_obj) if earlier else zip_obj
        run_id = self._start_log(case_conn, script_name, module)
        started = time.monotonic()
        if prerequisite in failed:
            rows, error = [], f"Required report {prerequisite} failed"
        else:
            rows, error = run_artifact(
                script_name, module, self._zip_path, self._adapter,
                case_dir=self._case_dir, zip_obj=reader,
                guid_to_bundle=self._guid_to_bundle, shared=shared)
        if earlier:
            for line in _earlier_capture_warnings(reader.touched, earlier):
                self.log.emit(line)
        for line in take_open_notes():
            self.log.emit(line)
        if error:
            failed.add(script_name)
            self._report_error(case_conn, run_id, error)
            return
        if getattr(module, 'replay_fields', None):
            count, rows = self._write_page_rows(case_conn, script_name, module, rows)
        else:
            count = write_artifact_results(case_conn, script_name, rows)
        self._report_done(case_conn, script_name, module, run_id, count,
                          time.monotonic() - started)
        self._register_attachment_links(case_conn, script_name, module, rows, label)

    def _run_on_pool(self, case_conn, jobs):
        """Run *jobs* on worker processes (parallel_reports.run_job), each
        report's table merged into caseresults.db here as its job finishes.
        Returns the jobs not run (worker processes could not be used): the
        caller runs them here."""
        import pickle
        import shutil
        import tempfile
        from concurrent.futures import as_completed
        from parent_watch import spawn_pool
        try:
            pickle.dumps((self._adapter, self._guid_to_bundle))
        except Exception as exc:
            self.log.emit(f"Running the reports one at a time ({exc}).")
            return jobs
        temp_dir = tempfile.mkdtemp(prefix='.report_parts-', dir=self._case_dir)
        modules = {name: mod for job in jobs for name, mod in job.items}
        workers = parallel_reports.pool_size(len(jobs))
        left = []
        try:
            try:
                pool = spawn_pool(workers)
            except Exception as exc:
                self.log.emit(f"Running the reports one at a time ({exc}).")
                return jobs
            n = sum(len(job.items) for job in jobs)
            self.log.emit(f"Running {n} reports on {workers} worker processes "
                          f"(results are listed as each finishes)…")
            with pool:
                futures = {}
                for job in jobs:
                    spec = {'platform': self._platform, 'names': job.names,
                            'zip_path': self._zip_path, 'case_dir': self._case_dir,
                            'adapter': self._adapter, 'guid_to_bundle': self._guid_to_bundle,
                            'temp_dir': temp_dir, 'failed': []}
                    futures[pool.submit(parallel_reports.run_job, spec)] = job
                for future in as_completed(futures):
                    job = futures[future]
                    try:
                        results = future.result()
                    except Exception as exc:
                        results = [{'name': name, 'error': "the worker process stopped "
                                    f"({type(exc).__name__}: {exc})", 'count': 0,
                                    'log': [], 'seconds': None} for name in job.names]
                    for result in results:
                        self._take_result(case_conn, modules[result['name']], result)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return left

    def _take_result(self, case_conn, module, result):
        """One report a worker process ran: logged, its table merged, its
        run_log row, extras and attachment links saved as _run_here does."""
        from artifact_db import merge_artifact_table
        script_name = result['name']
        label = getattr(module, 'name', script_name)
        self.log.emit(f"Finished: {label}")
        run_id = self._start_log(case_conn, script_name, module)
        if run_id is not None and result.get('seconds') is not None:
            # run_at is when the worker started it, so run_log keeps how
            # long each report takes (parallel_reports.last_durations)
            try:
                started = datetime.now(timezone.utc) - timedelta(seconds=result['seconds'])
                case_conn.execute('UPDATE run_log SET run_at=? WHERE id=?',
                                  (started.strftime('%Y-%m-%dT%H:%M:%S'), run_id))
                case_conn.commit()
            except Exception:
                pass
        for line in result.get('log') or ():
            self.log.emit(line)
        if result.get('error'):
            self._report_error(case_conn, run_id, result['error'])
            return
        try:
            if 'rows' in result:
                count, rows = self._write_page_rows(case_conn, script_name, module, result['rows'])
                links = None
            else:
                count = merge_artifact_table(case_conn, script_name, result['part'])
                rows, links = None, result.get('links')
        except Exception as exc:
            self._report_error(case_conn, run_id, f"saving the report failed: {exc}")
            return
        self._report_done(case_conn, script_name, module, run_id, count, result.get('seconds'))
        if rows is not None:
            self._register_attachment_links(case_conn, script_name, module, rows, label)
        elif result.get('links_error'):
            self.log.emit(f"  Attachment linking skipped: {result['links_error']}")
        else:
            try:
                from db_utils import save_attachment_links
                save_attachment_links(case_conn, script_name, links or [])
                if links:
                    self.log.emit(f"  Linked {len(links)} attachment(s) to this report.")
            except Exception as exc:
                self.log.emit(f"  Attachment linking skipped: {exc}")

    def _register_attachment_links(self, case_conn, script_name: str, module,
                                    rows: list[dict], label: str) -> None:
        """File Browser "Linked Report" column — added 2026-10-12, direct
        request: see app/artifact_db.build_attachment_links' own
        docstring for the full design. Reuses the parser's `media_fields`
        declaration, and must run with this EXACT *rows* list (same
        order) write_artifact_results was just called with, for the
        SAME reason that function's own docstring explains — row_id
        here has to agree with the real table's own freshly-assigned
        rowid. Best effort, 
        never allowed to fail the parser run itself."""
        try:
            from artifact_db import build_attachment_links
            from db_utils import save_attachment_links
            # link_fields names the column holding the ARCHIVE file a row
            # came from, when media_fields points at a decoded copy on disk
            # instead (Chrome cache parsers); [] means "no per-row archive
            # file, don't link". Absent: media_fields, as before.
            link_fields = getattr(module, 'link_fields', None)
            if link_fields is None:
                link_fields = getattr(module, 'media_fields', None)
            links = build_attachment_links(script_name, rows, link_fields, label,
                                           getattr(module, 'photo_uuid_fields', None))
            save_attachment_links(case_conn, script_name, links)
            if links:
                self.log.emit(f"  Linked {len(links)} attachment(s) to this report.")
        except Exception as exc:
            self.log.emit(f"  Attachment linking skipped: {exc}")


def parsers_for_case(platform, zip_names, adapter, guid_to_bundle):
    """(available, load_errors): the parser scripts of *platform* whose files
    this archive has, deleted-records reports left out (they run with their
    main report). Qt-free and safe on a worker thread: it tests every parser
    against every archive name, 3.9 s on the IOS17 case, which froze the
    window when the Run Artifact Parsers dialog did it while opening
    (v0.50.150 test, 2026-12-14). _open_artifact_runner runs it off the
    window and keeps the answer for the case."""
    guid_to_bundle = guid_to_bundle or {}
    from artifact_runner import (load_artifacts, _resolve_app_group_base,
                                 _resolve_app_bundle_base, _resolve_glob_subpath)
    all_artifacts, load_errors = load_artifacts(platform)

    def _exists(candidates):
        return any(c in zip_names for c in candidates)

    def _mod_matches(mod):
        matches_entry = getattr(mod, 'matches_archive_entry', None)
        if matches_entry is not None:
            return any(matches_entry(name) for name in zip_names)
        if getattr(mod, 'device_wide', False):
            # Scans every app on the device rather than one app's own
            # files. A device-wide report stays listed on every case
            # of its platform unless it names existence_check_paths:
            # a substring that must occur in some archive entry, so a
            # report whose files are absent (notification history on
            # an image that never wrote that folder) is not offered.
            needles = tuple(getattr(mod, 'existence_check_paths', ()) or ())
            if not needles:
                return True
            return any(
                needle in name
                for needle in needles
                for name in zip_names
            )
        # The parser's base folder and files are resolved exactly as
        # run_artifact resolves them (app_path, app_group or
        # app_bundle_id; a glob in a file path), so the list and the run
        # can't disagree. Until 2026-11-17 a glob was checked literally
        # (never matched) and app_bundle_id had no branch: both kinds of
        # parser were left out of this list (iOS Instagram, LINE).
        app_base = None
        if hasattr(mod, 'files'):
            if hasattr(mod, 'app_path'):
                app_base = mod.app_path.strip('/')
            elif hasattr(mod, 'app_group'):
                app_base = _resolve_app_group_base(mod.app_group, guid_to_bundle)
                if app_base is None:
                    return False
            elif hasattr(mod, 'app_bundle_id'):
                app_base = _resolve_app_bundle_base(mod.app_bundle_id, guid_to_bundle,
                                                    adapter, zip_names)
                if app_base is None:
                    return False
        if app_base is not None:
            # A parser that enumerates a whole directory itself rather
            # than declaring fixed files (e.g. chrome_cache.py) names
            # existence_check_paths instead; files itself is empty.
            check_paths = (list(mod.files.values())
                           or list(getattr(mod, 'existence_check_paths', ())))
            for sub in check_paths:
                resolved = _resolve_glob_subpath(app_base, sub, adapter, zip_names)
                if resolved is None:
                    continue
                if _exists(adapter.user_candidates(f"{app_base}/{resolved.lstrip('/')}")):
                    return True
            return False
        return any(
            _exists(adapter.user_candidates(ui_path))
            for ui_path in getattr(mod, 'target_paths', [])
        )

    # A deleted-records report is not a choice of its own: it runs with
    # its main report (with_deleted_reports), named on that report's row.
    available = [
        (script_name, mod)
        for script_name, mod in all_artifacts
        if not getattr(mod, 'deleted_of', None) and _mod_matches(mod)
    ]
    return available, load_errors


# The list parsers_for_case gives, kept in casecache.db (blobs) so the Run
# Artifact Parsers dialog opens at once, also on a reopened case: worked out
# in the background when the case has opened (_art_find_runner_parsers).
_RUNNER_LIST_KEY = 'artifact_runner_parsers'


_RUNNER_LIST_VERSION = 1


def runner_list_ident(platform, zip_names, adapter, guid_to_bundle):
    """What the saved list depends on: the archive's file list (the file
    table, named per parse, and its counts), the adapter's layout, the GUID
    map and every script of the platform (name, size, time). None when the
    file list is not a file table: then nothing is saved."""
    table = getattr(zip_names, 'table', None)
    if table is None or not getattr(table, 'path', None):
        return None
    import hashlib
    from artifact_runner import _scripts_signature
    return hashlib.sha1(repr((
        _RUNNER_LIST_VERSION, platform, os.path.basename(table.path),
        table.n_files, len(zip_names),
        getattr(adapter, 'format', None), getattr(adapter, 'user_prefix', None),
        getattr(adapter, 'sys_prefix', None), getattr(adapter, 'old_layout', None),
        sorted(repr(kv) for kv in (guid_to_bundle or {}).items()),
        _scripts_signature(platform))).encode()).hexdigest()


def parsers_for_case_saved(case_dir, platform, zip_names, adapter, guid_to_bundle):
    """parsers_for_case, from the list saved for this case when it still
    matches (runner_list_ident), else worked out and saved. Qt-free, for a
    worker thread."""
    import json
    from artifact_runner import load_artifacts
    from db_utils import _open_cache_db, load_blob, save_blob
    ident = runner_list_ident(platform, zip_names, adapter, guid_to_bundle) if case_dir else None
    if ident is not None:
        try:
            with closing(_open_cache_db(case_dir)) as db:
                raw = load_blob(db, _RUNNER_LIST_KEY, ident)
        except Exception:
            raw = None
        if raw is not None:
            try:
                names = set(json.loads(raw))
                all_artifacts, load_errors = load_artifacts(platform)
                available = [(sn, m) for sn, m in all_artifacts if sn in names]
                if len(available) == len(names):
                    return available, load_errors
            except Exception:
                pass
    matched = parsers_for_case(platform, zip_names, adapter, guid_to_bundle)
    if ident is not None:
        try:
            with closing(_open_cache_db(case_dir)) as db:
                save_blob(db, _RUNNER_LIST_KEY, ident,
                          json.dumps([sn for sn, _m in matched[0]]).encode())
        except Exception:
            pass
    return matched


class ArtifactRunnerDialog(QDialog):
    parsers_completed = Signal()

    def __init__(self, zip_path, zip_names, adapter, case_dir,
                 is_android, parent=None, guid_to_bundle: dict | None = None,
                 matched=None):
        super().__init__(parent)
        self.setWindowTitle("Run Artifact Parsers")
        self.setMinimumSize(620, 640)
        self._worker = None
        self._guid_to_bundle = guid_to_bundle or {}

        platform = 'android' if is_android else 'ios'
        self._platform = platform

        if matched is None:
            matched = parsers_for_case(platform, zip_names, adapter, self._guid_to_bundle)
        available, load_errors = matched

        layout = QVBoxLayout(self)

        # Surface parser scripts that failed to import (e.g. a dependency that
        # wasn't bundled into the frozen build).  Without this they'd silently
        # disappear from the list, making it look like nothing matched.
        if load_errors:
            err_lines = "\n".join(f"  • {fn}: {msg}" for fn, msg in load_errors)
            warn = note_label(
                "⚠ Some parser scripts could not be loaded and are unavailable:\n"
                f"{err_lines}", style=ERROR_STYLE)
            layout.addWidget(warn)

        if not available:
            layout.addWidget(QLabel(
                "No parsers are available — see the errors above."
                if load_errors else
                "No artifact parsers matched files in the loaded archive."))
            close_btn = QPushButton("Close")
            close_btn.clicked.connect(self.reject)
            layout.addWidget(close_btn)
            return

        layout.addWidget(QLabel(f"Parsers matched ({platform.upper()}) — select to run:"))

        # Load run history for all available parsers in one DB open
        run_history: dict[str, dict] = {}
        if case_dir:
            try:
                with closing(_open_results_db(case_dir)) as rdb:
                    for _sn, _m in with_deleted_reports(available):
                        _last = load_last_run(rdb, f'artifact_{_sn}')
                        if _last:
                            run_history[_sn] = _last
            except Exception:
                pass

        # Category → App → Report (artifact_categories.py). Ticking a
        # category or app ticks everything under it.
        tree = QTreeWidget()
        tree.setColumnCount(2)
        tree.setHeaderLabels(["Report", "Last run"])
        tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        tree.header().setStretchLastSection(False)
        show_item_checkboxes(tree)
        self._tree = tree
        self._checkboxes: list[tuple[QTreeWidgetItem, str, object]] = []
        bold = QFont()
        bold.setBold(True)
        tristate = (Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled)

        def _parent(owner, text, count):
            it = QTreeWidgetItem(owner, [f"{text}  ({count})"])
            it.setFlags(tristate)
            it.setFont(0, bold)
            it.setCheckState(0, Qt.CheckState.Unchecked)
            return it

        def _leaf(owner, script_name, mod):
            last = run_history.get(script_name)
            label = getattr(mod, 'name', None) or script_name
            companions = list(getattr(mod, 'deleted_reports', None) or ())
            n_unref = sum(1 for d in companions if getattr(d, 'unreferenced_of', None))
            n_deleted = len(companions) - n_unref
            extra = [f"{n} {kind} report{'s' if n > 1 else ''}"
                     for n, kind in ((n_deleted, 'deleted-records'), (n_unref, 'unreferenced-files')) if n]
            if extra:
                label += f"  (+ {' and '.join(extra)})"
            it = QTreeWidgetItem(owner, [label, ""])
            it.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable)
            deleted = list(getattr(mod, 'deleted_reports', None) or ())
            if deleted:
                it.setToolTip(0, "Runs with its deleted-records reports (one per table) and files no row names: "
                              + "; ".join(getattr(d, 'name', d.__name__) for d in deleted))
            # Default to unchecked for parsers already run to completion in
            # this case — they don't need re-running. Never-run and
            # incomplete parsers stay ticked, as does one whose
            # deleted-records reports have not all run to completion.
            done = all((run_history.get(sn) or {}).get('complete')
                       for sn in [script_name] + [d.__name__ for d in deleted])
            it.setCheckState(0, Qt.CheckState.Unchecked if done else Qt.CheckState.Checked)
            if last:
                rows = last['output_rows'] or 0
                run_at = _local_date(last['run_at'])
                if last['complete']:
                    it.setText(1, f"last run {run_at} · {rows:,} rows")
                    it.setForeground(1, QColor('grey'))
                else:
                    it.setText(1, f"last run {run_at} · incomplete")
                    it.setForeground(1, QColor('#b8860b'))
            self._checkboxes.append((it, script_name, mod))

        for cat, apps in artifact_categories.arrange(platform, available):
            n = sum(len(members) for _app, members in apps)
            cat_item = _parent(tree, cat, n)
            for app, members in apps:
                owner = _parent(cat_item, app, len(members)) if app else cat_item
                for script_name, mod in members:
                    _leaf(owner, script_name, mod)
            cat_item.setExpanded(True)
        layout.addWidget(tree, 1)
        self._sync_required_reports()
        tree.itemChanged.connect(lambda *_: self._sync_required_reports())

        pick = QHBoxLayout()
        for text, state in (("Tick all", Qt.CheckState.Checked),
                            ("Untick all", Qt.CheckState.Unchecked)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, st=state: self._set_all_checked(st))
            pick.addWidget(b)
        pick.addStretch()
        layout.addLayout(pick)

        layout.addWidget(QLabel("Log:"))
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setFixedHeight(170)
        self._log.setFont(QFont("Courier", 10))
        layout.addWidget(self._log)

        btn_row = QHBoxLayout()
        self._run_btn   = QPushButton("Run")
        self._close_btn = QPushButton("Close")
        self._run_btn.clicked.connect(self._run)
        self._close_btn.clicked.connect(self.reject)
        btn_row.addStretch()
        btn_row.addWidget(self._run_btn)
        btn_row.addWidget(self._close_btn)
        layout.addLayout(btn_row)

        self._zip_path        = zip_path
        self._adapter         = adapter
        self._case_dir        = case_dir

    def _set_all_checked(self, state):
        with QSignalBlocker(self._tree):
            for item, _, _ in self._checkboxes:
                item.setCheckState(0, state)

    def _sync_required_reports(self):
        items = {name: item for item, name, _ in self._checkboxes}
        available = {name: module for _, name, module in self._checkboxes}
        selected = [(name, module) for item, name, module in self._checkboxes
                    if item.checkState(0) == Qt.CheckState.Checked]
        with QSignalBlocker(self._tree):
            for name, _ in with_required_reports(selected, available):
                items[name].setCheckState(0, Qt.CheckState.Checked)

    def _run(self):
        self._sync_required_reports()
        selected = [
            (sn, mod)
            for it, sn, mod in self._checkboxes
            if it.checkState(0) == Qt.CheckState.Checked
        ]
        if not selected:
            return

        self._run_btn.setEnabled(False)
        self._close_btn.setEnabled(False)
        self._log.clear()

        self._worker = ArtifactRunnerWorker(
            selected, self._zip_path, self._adapter,
            self._case_dir, self._platform,
            guid_to_bundle=self._guid_to_bundle,
        )
        self._worker.log.connect(self._log.appendPlainText)
        self._worker.done.connect(self._on_done)
        self._worker.start()

    def _on_done(self):
        self._run_btn.setEnabled(True)
        self._close_btn.setEnabled(True)
        self.parsers_completed.emit()

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)
