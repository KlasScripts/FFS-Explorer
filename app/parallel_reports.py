"""parallel_reports.py — Run Artifact Parsers on several worker processes
(F-165, owner design 2026-12-18). Qt-free.

A run's reports are put into jobs (`plan_jobs`). A report, its deleted-records
reports, the report it requires and the reports sharing work with it
(`shares_work` in config/artifact_categories.json, e.g. Chrome Cache Media and
Pages parse one cache) are always one job, run in order in one process, as
the one-thread runner did.

- Ordinary jobs run on a pool of spawn workers (`run_job`). Each worker writes
  each report to a temporary SQLite file of its own; the runner thread merges
  that table into caseresults.db (`artifact_db.merge_artifact_table`), so only
  the app's process writes the case database. Writing it from the workers
  lost tables to "database is locked", also with a 60 s wait (test,
  2026-12-18).
- A report with `replay_fields` (cache pages) sends its rows back instead:
  the page check needs the window's web views. Its rows are few.
- Jobs marked `"run": "first"` (the Unified Log, the longest by far) start
  before the others, so the rest run beside it instead of after it
  (until 2026-12-19 it ran last, alone).

The other jobs start longest first, by each report's last run time in
run_log. A run of one job runs it in the app's process.
"""
import os
import sqlite3
import time

import artifact_categories
from zip_cd_cache import capture_marker


class RecordingZipView:
    """Wraps the CachedZipView a parser run reads through and records every
    entry name it asks for: every artifact_runner read goes through
    getinfo(), so this sees which files a parser touched without changing
    any parser."""

    def __init__(self, view):
        self._view = view
        self.touched: set[str] = set()

    def getinfo(self, name):
        self.touched.add(name)
        return self._view.getinfo(name)

    def __getattr__(self, attr):
        return getattr(self._view, attr)


def earlier_capture_warnings(touched, earlier: dict) -> list[str]:
    """Run-log lines for files a parser read that have an earlier capture in
    the zip (ASSUMPTIONS.md A-72): the file itself, or its -wal/-shm/
    -journal, since an earlier capture of a sidecar holds an earlier state
    of the same database. *earlier* maps a real entry name to the names
    zip_cd_cache gave its earlier copies. Parsers read only the latest copy;
    this tells the examiner the others exist (owner's decision, run log
    only, 2026-10-20)."""
    lines = []
    seen = set()
    for name in sorted(touched):
        for cand in (name, name + '-wal', name + '-shm', name + '-journal'):
            if cand in seen or cand not in earlier:
                continue
            seen.add(cand)
            copies = ', '.join(c.rsplit('/', 1)[-1] for c in earlier[cand])
            caps = ', '.join(capture_marker(c).strip(' []') for c in earlier[cand])
            lines.append(
                f"  WARNING: an earlier capture of {cand.lstrip('/')} exists "
                f"({caps}). This parser read only the latest copy. You may "
                f"wish to review the earlier one: {copies}")
    return lines


def earlier_captures(infos) -> dict:
    """Real entry name -> the names of its earlier captures (A-72). Empty for
    almost every archive."""
    from zip_cd_cache import is_capture_alias
    earlier: dict[str, list[str]] = {}
    for info in infos:
        if is_capture_alias(info.filename):
            earlier.setdefault(info.orig_filename, []).append(info.filename)
    return earlier


# ── planning ────────────────────────────────────────────────────────────

class Job:
    """Reports run in order in one process."""

    def __init__(self, items):
        self.items = items              # [(script_name, module)], run order
        self.first = False              # started before the others
        self.expected = 0.0             # seconds, from the last runs

    @property
    def names(self):
        return [name for name, _m in self.items]


def plan_jobs(platform: str, items, durations: dict | None = None) -> list[Job]:
    """Split *items* (the run's reports in run order: with_required_reports
    then with_deleted_reports) into jobs. Two reports share a job when one
    is the other's deleted report or required report, or both name the same
    `shares_work`. Each job keeps the run order. Jobs marked to run first
    come first, in run order; then the others, longest expected first
    (*durations*: script -> seconds), a job unknown to *durations* counting
    as a long one."""
    durations = durations or {}
    names = [name for name, _m in items]
    index = {name: i for i, name in enumerate(names)}
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    shares = {}
    for i, (name, mod) in enumerate(items):
        for other in (getattr(mod, 'deleted_of', None), getattr(mod, 'requires_report', None)):
            if other in index:
                join(i, index[other])
        group = artifact_categories.run_options(platform, name, mod).get('shares_work')
        if group:
            if group in shares:
                join(i, shares[group])
            else:
                shares[group] = i

    grouped: dict[int, list] = {}
    for i, item in enumerate(items):
        grouped.setdefault(find(i), []).append(item)
    jobs = []
    for root in sorted(grouped):
        job = Job(grouped[root])
        job.first = any(artifact_categories.run_options(platform, n, m).get('run') == 'first'
                        for n, m in job.items)
        known = [durations[n] for n in job.names if n in durations]
        job.expected = sum(known) if len(known) == len(job.names) else float('inf')
        jobs.append(job)
    rest = sorted((j for j in jobs if not j.first), key=lambda j: -j.expected)
    return [j for j in jobs if j.first] + rest


def last_durations(conn) -> dict:
    """script -> seconds its last complete run took (run_log), for ordering."""
    out = {}
    try:
        rows = conn.execute(
            "SELECT run_type, (julianday(completed_at) - julianday(run_at)) * 86400 "
            "FROM run_log WHERE run_type LIKE 'artifact_%' AND complete = 1 "
            "AND completed_at IS NOT NULL ORDER BY id")
        for run_type, seconds in rows:
            if seconds is not None and seconds >= 0:
                out[run_type[len('artifact_'):]] = float(seconds)
    except sqlite3.Error:
        pass
    return out


# ── the worker side ─────────────────────────────────────────────────────

def _modules(platform):
    from artifact_runner import load_artifacts
    modules, _errors = load_artifacts(platform)
    by_name = {}
    for name, mod in modules:
        by_name[name] = mod
        for d in getattr(mod, 'deleted_reports', None) or ():
            by_name.setdefault(d.__name__, d)
    return by_name


def run_job(spec: dict) -> list[dict]:
    """Run one job's reports in this worker process. *spec*: platform,
    names (run order), zip_path, case_dir, adapter, guid_to_bundle,
    temp_dir, failed (prerequisites that already failed). One result per
    report: name, error, count, seconds, log (lines), and either part (the
    temporary database holding its table) with links (attachment links), or
    rows (a report with replay_fields: its page check is the window's)."""
    import zip_cd_cache
    from artifact_runner import run_artifact, take_open_notes
    from artifact_db import write_artifact_results, build_attachment_links
    by_name = _modules(spec['platform'])
    infos = zip_cd_cache.load(spec['zip_path'], spec['case_dir'])
    if infos is None:
        raise RuntimeError("Local .zcd cache not available")
    view = zip_cd_cache.CachedZipView(spec['zip_path'], infos)
    earlier = earlier_captures(infos)
    failed = set(spec.get('failed') or ())
    shared = {}
    results = []
    for name in spec['names']:
        mod = by_name.get(name)
        started = time.monotonic()
        result = {'name': name, 'error': None, 'count': 0, 'log': []}
        if mod is None:
            result['error'] = "parser script not found in the worker"
        elif getattr(mod, 'requires_report', None) in failed:
            result['error'] = f"Required report {mod.requires_report} failed"
        else:
            reader = RecordingZipView(view) if earlier else view
            try:
                rows, error = run_artifact(name, mod, spec['zip_path'], spec['adapter'],
                                           case_dir=spec['case_dir'], zip_obj=reader,
                                           guid_to_bundle=spec['guid_to_bundle'],
                                           shared=shared)
            except Exception as exc:          # run_artifact catches its own; belt and braces
                rows, error = [], f"{type(exc).__name__}: {exc}"
            if earlier:
                result['log'] += earlier_capture_warnings(reader.touched, earlier)
            result['log'] += take_open_notes()
            if error:
                result['error'] = error
            elif getattr(mod, 'replay_fields', None) and rows:
                result['rows'] = rows
                result['count'] = len(rows)
            else:
                part = os.path.join(spec['temp_dir'], f"{name}.sqlite")
                conn = sqlite3.connect(part)
                try:
                    conn.execute("PRAGMA journal_mode=OFF")
                    conn.execute("PRAGMA synchronous=OFF")
                    result['count'] = write_artifact_results(conn, name, rows)
                finally:
                    conn.close()
                result['part'] = part
                link_fields = getattr(mod, 'link_fields', None)
                if link_fields is None:
                    link_fields = getattr(mod, 'media_fields', None)
                try:
                    result['links'] = build_attachment_links(
                        name, rows, link_fields, getattr(mod, 'name', name),
                        getattr(mod, 'photo_uuid_fields', None))
                except Exception as exc:
                    result['links_error'] = str(exc)
            del rows
        if result['error']:
            failed.add(name)
        result['seconds'] = time.monotonic() - started
        results.append(result)
    return results


def pool_size(n_jobs: int) -> int:
    """Worker processes for a run: the CPU-heavy setting (Preferences ▸
    Performance), at most one per job."""
    try:
        import process_stages
        cpu = process_stages.CPU_PROCESSES
    except Exception:
        cpu = max(1, (os.cpu_count() or 2) - 1)
    return max(1, min(cpu, n_jobs))
