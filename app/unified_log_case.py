"""Shared capture discovery, temporary input staging, and case storage."""

from contextlib import closing, nullcontext
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory

from airdrop_log_summary import airdrop_peer, summarize_airdrop
from db_utils import open_unified_log_db
from unified_log_activity import ACTIVITY_FILTERS, AIRDROP_LABEL_FILTER, activity_fields, airdrop_labels
from unified_log_events import RESULT_TABLES, iter_logarchive, save_log_rows

_TRACE_DIRS = {"HighVolume", "Persist", "Signpost", "Special"}


def _trace(path):
    parent, _, name = path.rpartition("/")
    return path == "logdata.LiveData.tracev3" or (
        parent in _TRACE_DIRS and name.endswith(".tracev3")
    )


def _member(path):
    folder, _, name = path.partition("/")
    if (not path or any(part in ("", ".", "..") for part in path.split("/"))
            or "\\" in path or ":" in path):
        return False
    return _trace(path) or ("/" not in name and bool(name) and (
        folder in {"timesync", "dsc"}
        or len(folder) == 2 and all(char in "0123456789abcdefABCDEF" for char in folder)
    ))


def _sysdiagnose(path):
    name = path.rsplit("/", 1)[-1].lower()
    return name.startswith("sysdiagnose") and name.endswith((".tar.gz", ".tgz"))


def matches_archive_entry(path):
    return _sysdiagnose(path) or (
        path.endswith(".tracev3") and ("/diagnostics/" in "/" + path or ".logarchive/" in path)
    )


def _captures(names):
    groups = {}
    nested = {}
    for name in names:
        if _sysdiagnose(name):
            nested[name] = None
        root, separator, relative = name.partition("/diagnostics/")
        if not separator or root.rsplit("/", 1)[-1] != "db":
            root, separator, relative = name.partition(".logarchive/")
            root += ".logarchive"
        if separator and _member(relative):
            groups.setdefault(root, {})[relative] = name
    for name in names:
        root, separator, relative = name.partition("/uuidtext/")
        if separator and root in groups and _member(relative):
            groups[root][relative] = name
    return {**{root: files for root, files in groups.items() if any(map(_trace, files))}, **nested}


def _copy_member(contents, output, cancelled):
    while not cancelled():
        block = contents.read(1024 * 1024)
        if not block:
            return True
        output.write(block)
    return False


def _stage_sysdiagnose(source, folder, cancelled=lambda: False):
    seen = set()
    capture_root = None
    with tarfile.open(fileobj=source, mode="r|*") as archive:
        for member in archive:
            if cancelled():
                return False
            root, separator, relative = member.name.partition(".logarchive/")
            if not (separator and member.isfile() and _member(relative)):
                continue
            if capture_root is None:
                capture_root = root
            if capture_root != root or relative in seen:
                raise ValueError("Ambiguous Unified Log capture inside sysdiagnose")
            seen.add(relative)
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as contents, target.open("wb") as output:
                if not _copy_member(contents, output, cancelled):
                    return False
    # Read through the ZIP member trailer so its CRC is checked even if TAR
    # parsing stopped at the end-of-archive marker.
    while not cancelled() and source.read(1024 * 1024):
        pass
    return any(map(_trace, seen))


def _helper():
    executable = "ffs-unified-log" + (".exe" if sys.platform == "win32" else "")
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "unified_log" / executable
    override = os.environ.get("FFS_UNIFIED_LOG_HELPER")
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[1] / "native/unified_log/target/release" / executable


def _stage_capture(source, entries, open_entry, folder, cancelled=lambda: False):
    if entries is None:
        with open_entry(source) as member:
            return _stage_sysdiagnose(member, folder, cancelled)
    for relative, name in entries.items():
        if cancelled():
            return False
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with open_entry(name) as member, target.open("wb") as output:
            if not _copy_member(member, output, cancelled):
                return False
    return True


def _write_manifest(entries, open_entry, path):
    """Describe a capture's files in the case archive for the helper, which
    then reads them in place by offset (no copy). False when the opener
    cannot give each entry's place (the capture is then copied instead)."""
    info = getattr(open_entry, "info", None)
    zip_path = getattr(open_entry, "zip_path", None)
    if entries is None or info is None or not zip_path:
        return False
    rows = []
    for relative, name in entries.items():
        entry = info(name)
        if entry.compress_type not in (0, 8) or entry.flag_bits & 1:
            return False        # the helper reads stored and deflated entries only
        rows.append([relative, entry.header_offset, entry.compress_size, entry.file_size,
                     entry.compress_type, entry.CRC])
    Path(path).write_text(json.dumps({"zip": str(zip_path), "files": rows}), encoding="utf-8")
    return True


def _log_input(temporary, source, entries, open_entry, cancelled=lambda: False):
    """What the helper reads for one capture: a manifest of the archive's
    entries (read in place), else the capture copied into *temporary*
    (a sysdiagnose .tar.gz). None when the copy was stopped or failed."""
    manifest = Path(temporary) / "capture.json"
    if _write_manifest(entries, open_entry, manifest):
        return manifest
    folder = Path(temporary) / "capture"
    folder.mkdir()
    return folder if _stage_capture(source, entries, open_entry, folder, cancelled) else None


# Memory one decoder worker needs (its string caches), and the helper's own:
# CTF23 iOS 16.5 peaked at 1.7 GB with 4 workers and 2.8 GB with 10
# (2026-12-19), about 180 MB a worker over 1 GB.
_WORKER_BYTES = 400 * 1024 * 1024
_HELPER_BYTES = 1536 * 1024 * 1024


def decoder_workers() -> int:
    """Decoder threads: one per physical core (the decoding is CPU-bound; the
    output is the same for any count), fewer when free memory would not hold
    them. Was at most 8 until 2026-12-19, which left most of a large
    workstation idle."""
    try:
        from worker_counts import physical_cores
        cores = physical_cores()
    except Exception:
        cores = os.cpu_count() or 1
    try:
        import psutil
        free = psutil.virtual_memory().available
        cores = min(cores, max(1, (free - _HELPER_BYTES) // _WORKER_BYTES))
    except Exception:
        pass
    return max(1, int(cores))


def _scan(db, binary, capture, source, entries, open_entry, rule="airdrop"):
    with TemporaryDirectory(prefix="ffs-unified-") as temporary:
        folder = _log_input(temporary, source, entries, open_entry)
        if folder is None:
            return False
        workers = decoder_workers()
        options = {"index_path": Path(temporary) / "ranges.json"} if rule == "shared" else {}
        with closing(iter_logarchive(binary, folder, workers=workers, rule=rule, **options)) as records:
            save_log_rows(records, db, capture, rule, prefiltered=True)
        if options:
            ranges = json.loads(options["index_path"].read_text())
            with db:
                db.execute("""CREATE TABLE IF NOT EXISTS unified_log_trace_ranges (
                    capture TEXT NOT NULL, trace TEXT NOT NULL,
                    first_ms INTEGER NOT NULL, last_ms INTEGER NOT NULL,
                    PRIMARY KEY (capture, trace)
                )""")
                db.executemany("INSERT OR REPLACE INTO unified_log_trace_ranges VALUES (?, ?, ?, ?)", (
                    (capture, path.replace("\\", "/"), *bounds) for path, bounds in ranges.items()
                ))
    return True


def _require_helper():
    binary = _helper()
    if binary.is_file():
        return binary
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        raise RuntimeError(
            "Unified Log decoder is missing. Extract the full Windows release ZIP "
            "and keep _internal/unified_log/ffs-unified-log.exe beside the app "
            "in its original folder structure."
        )
    raise RuntimeError(
        "Unified Log decoder is missing. In the repository, build it with "
        "cargo build --locked --release --manifest-path native/unified_log/Cargo.toml"
    )


def _excluded_traces(case_dir, capture, start_ms, end_ms):
    database = Path(case_dir) / "unified_log_events.sqlite"
    if not database.is_file():
        return []
    with closing(open_unified_log_db(database, readonly=True)) as db:
        if not db.execute("""SELECT 1 FROM sqlite_master
                             WHERE type = 'table' AND name = 'unified_log_trace_ranges'""").fetchone():
            return []
        return [row[0] for row in db.execute("""SELECT trace FROM unified_log_trace_ranges
            WHERE capture = ? AND (last_ms < ? OR first_ms > ?)""", (capture, start_ms, end_ms))]


def _shared_capture(version, source):
    return sha256(f"shared:{version}:{source}".encode()).hexdigest()


def window_records(zip_path, case_dir, adapter, start_ms, end_ms, cancelled=lambda: False):
    """Decode time-matched records from the original evidence, with no event selection."""
    from artifact_runner import _make_zip_entry_opener
    from zip_cd_cache import CachedZipView, load

    infos = load(zip_path, case_dir)
    if infos is None:
        raise RuntimeError("The case archive index is unavailable")
    view = CachedZipView(zip_path, infos)
    captures = _captures(view.namelist())
    if not captures:
        raise ValueError("No Unified Log capture was found")
    binary = _require_helper()
    version = sha256(binary.read_bytes()).hexdigest()
    open_entry = _make_zip_entry_opener(zip_path, view)
    workers = decoder_workers()
    found = False
    for source, entries in sorted(captures.items()):
        if cancelled():
            return
        excluded = set(_excluded_traces(case_dir, _shared_capture(version, source), start_ms, end_ms))
        if entries is not None and all(not _trace(name) or name in excluded for name in entries):
            found = True
            continue
        cached = _capture_cache_path(case_dir, source)
        cached_ready = entries is None and (cached / ".complete").is_file()
        workspace = (TemporaryDirectory(prefix="ffs-unified-window-")
                     if excluded or not cached_ready else nullcontext())
        with workspace as temporary:
            if cached_ready:
                folder = cached
            else:
                folder = _log_input(temporary, source, entries, open_entry, cancelled)
                if folder is None:
                    if cancelled():
                        return
                    continue
            found = True
            options = {}
            if excluded:
                # Keep excluded traces available for cross-file oversize references.
                plan = Path(temporary) / "exclude.json"
                plan.write_text(json.dumps(sorted(excluded)))
                options["index_path"] = plan
            with closing(iter_logarchive(
                binary, folder, workers=workers, rule="window", window=(start_ms, end_ms),
                cancelled=cancelled, **options
            )) as records:
                for record in records:
                    trace = record.get("evidence", "").replace("\\", "/")
                    physical = source if entries is None else entries.get(trace)
                    record["source_path"] = adapter.ui_path_from_physical(physical) if physical else None
                    yield record
    if not found:
        raise ValueError("No readable Unified Log capture was found")


def _capture_cache_path(case_dir, source):
    return Path(case_dir) / "unified_log_inputs" / sha256(source.encode()).hexdigest()[:16]


def _kept_capture(case_dir, source, entries, open_entry, cancelled):
    """Publish a complete copy for reuse by searches and Timeline windows."""
    root = _capture_cache_path(case_dir, source)
    if (root / ".complete").is_file():
        return root
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=root.name + "-", dir=root.parent) as temporary:
        partial = Path(temporary) / "capture"
        partial.mkdir()
        if not _stage_capture(source, entries, open_entry, partial, cancelled) or cancelled():
            return None
        (partial / ".complete").write_text(source, encoding="utf-8")
        try:
            partial.rename(root)
        except OSError:
            if not (root / ".complete").is_file():
                raise
    return root


def search_records(zip_path, case_dir, adapter, term, exact=True, cancelled=lambda: False,
                   on_summary=None, on_stage=None, on_progress=None):
    """Records whose decoded message contains *term*, from every capture in the
    archive (F-185). *exact* (the default) decodes every trace file; without
    it the helper's quick check decodes only the files whose raw bytes hold
    the term, which misses values written as numbers, hashes, addresses or
    times (they are text only once decoded). The archive's log files are
    read in place; only a sysdiagnose capture is copied (once, kept in the
    case folder). *on_summary* gets the helper's summary per capture,
    *on_stage* a short status text, *on_progress* (capture number, capture
    count, the helper's progress dict) while trace files are decoded."""
    from artifact_runner import _make_zip_entry_opener
    from zip_cd_cache import CachedZipView, load

    infos = load(zip_path, case_dir)
    if infos is None:
        raise RuntimeError("The case archive index is unavailable")
    view = CachedZipView(zip_path, infos)
    captures = _captures(view.namelist())
    if not captures:
        raise ValueError("No Unified Log capture was found")
    binary = _require_helper()
    open_entry = _make_zip_entry_opener(zip_path, view)
    workers = decoder_workers()
    found = False
    for number, (source, entries) in enumerate(sorted(captures.items()), 1):
        if cancelled():
            return
        with TemporaryDirectory(prefix="ffs-unified-search-") as temporary:
            if entries is None:
                if on_stage and not (_capture_cache_path(case_dir, source) / ".complete").is_file():
                    on_stage(f"Copying log capture {number} of {len(captures)} out of its "
                             "sysdiagnose archive (first search only)…")
                folder = _kept_capture(case_dir, source, entries, open_entry, cancelled)
            else:
                folder = _log_input(temporary, source, entries, open_entry, cancelled)
            if cancelled():
                return
            if folder is None:
                continue
            found = True
            if on_stage:
                on_stage(f"Searching log capture {number} of {len(captures)}…")

            def helper_line(line, source=source, number=number):
                if on_summary and line.startswith('{"search"'):
                    on_summary(source, json.loads(line)["search"])
                elif on_progress and line.startswith('{"progress"'):
                    on_progress(number, len(captures), json.loads(line)["progress"])

            with closing(iter_logarchive(
                binary, folder, workers=workers, rule="search",
                arguments=[term, "exact"] if exact else [term],
                cancelled=cancelled, on_stderr=helper_line,
            )) as records:
                for record in records:
                    trace = record.get("evidence", "").replace("\\", "/")
                    physical = source if entries is None else entries.get(trace)
                    record["source_path"] = adapter.ui_path_from_physical(physical) if physical else None
                    record["capture"] = source
                    yield record
    if not found:
        raise ValueError("No readable Unified Log capture was found")


def report_rows(paths, rule):
    """Populate the parent report or read a focused report from the shared scan."""
    airdrop = rule == "airdrop"
    readonly = airdrop or rule in ACTIVITY_FILTERS
    table = RESULT_TABLES["shared"]
    captures = _captures(paths["_zip_names"])
    if not captures:
        # Said first: with no capture, Selected Records is not run at all
        # (its matches_archive_entry finds nothing), and "run it first" sent
        # the examiner to a report that cannot help (IOS17, v0.50.137).
        raise ValueError("No Unified Log capture in this extraction "
                         "(no .tracev3 log files and no sysdiagnose archive)")
    binary = _require_helper()
    version = sha256(binary.read_bytes()).hexdigest()
    adapter = paths["_adapter"]
    rows = []
    found = False
    database = Path(paths["_case_dir"]) / "unified_log_events.sqlite"
    if readonly and not database.is_file():
        raise RuntimeError("Run Unified Logs — Selected Records before this report")
    with closing(open_unified_log_db(database, readonly=readonly)) as db:
        if not readonly:
            db.execute("CREATE TABLE IF NOT EXISTS unified_log_scans (capture TEXT PRIMARY KEY)")
        for source, entries in sorted(captures.items()):
            capture = _shared_capture(version, source)
            completed = db.execute(
                "SELECT 1 FROM unified_log_scans WHERE capture = ?", (capture,)
            ).fetchone()
            if not completed:
                if readonly:
                    raise RuntimeError("Run Unified Logs — Selected Records before this report")
                with db:
                    # Recheck after acquiring the write lock so simultaneous runs
                    # cannot stage and decode the same capture twice.
                    db.execute("BEGIN IMMEDIATE")
                    if not db.execute(
                        "SELECT 1 FROM unified_log_scans WHERE capture = ?", (capture,)
                    ).fetchone() and not _scan(
                        db, binary, capture, source, entries, paths["_open_zip_entry"], "shared"
                    ):
                        continue
            found = True
            label_filter = f"""AND ((labels IS NOT NULL AND EXISTS (
                SELECT 1 FROM json_each(labels) WHERE 1{AIRDROP_LABEL_FILTER}
            )) OR (
                subsystem = 'com.apple.sharing' AND (
                    category LIKE 'AirDrop%' OR (category = 'Daemon' AND message LIKE 'Everyone mode expired%')
                )
            ))""" if airdrop else ACTIVITY_FILTERS.get(rule, "")
            for decoder_row, timestamp, process, pid, subsystem, category, message, evidence, labels, stages in db.execute(f"""
                SELECT decoder_row, timestamp, process, pid, subsystem, category, message,
                       evidence, labels, stages
                FROM {table} WHERE capture_id = ? {label_filter} ORDER BY timestamp, decoder_row
            """, (capture,)):
                relative = (evidence or "").replace("\\", "/")
                physical = source if entries is None else entries.get(relative)
                row = {
                    "timestamp": datetime.fromisoformat(timestamp).timestamp() if timestamp else None,
                    "process": process, "pid": pid, "subsystem": subsystem,
                    "category": category, "message": message, "trace_file": relative,
                    "source_path": adapter.ui_path_from_physical(physical) if physical else None,
                    "log_record_id": f"{capture}:{decoder_row}",
                }
                if airdrop:
                    matched = airdrop_labels(json.loads(labels)) if labels else []
                    event = summarize_airdrop(process, subsystem, category, message, matched)
                    peer = airdrop_peer(process, subsystem, category, message)
                    if event is None and not matched and not peer:
                        continue
                    row["raw_message"] = message
                    row["matched_rule_labels"] = ", ".join(matched)
                    if event:
                        row["message"], row["rule_labels"] = event
                    elif peer:
                        row["message"] = "AirDrop logged peer details for a transfer request"
                        row["rule_labels"] = "Peer details recorded"
                    else:
                        row["message"] = "AirDrop-related text recorded"
                        row["rule_labels"] = "Text match: " + row["matched_rule_labels"]
                    if peer:
                        row.update(peer)
                        row["message"] += f" · {peer['peer_role']} device name: {peer['peer_device_name']}"
                    row["event_stages"] = ", ".join(
                        stage.replace("_", " ").capitalize() for stage in json.loads(stages)
                    ) if stages else ""
                elif readonly:
                    fields = activity_fields(rule, row)
                    if fields is None:
                        continue
                    row = {"timestamp": row.pop("timestamp"), **fields, **row}
                rows.append(row)
    if not found:
        raise ValueError("No readable Unified Log capture was found")
    return rows
