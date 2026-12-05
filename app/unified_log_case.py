"""Shared capture discovery, temporary input staging, and case storage."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tarfile
from tempfile import TemporaryDirectory

from unified_log_events import extract_airdrop, iter_logarchive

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


def _stage_sysdiagnose(source, folder):
    seen = set()
    capture_root = None
    with tarfile.open(fileobj=source, mode="r|*") as archive:
        for member in archive:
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
                shutil.copyfileobj(contents, output)
    # Read through the ZIP member trailer so its CRC is checked even if TAR
    # parsing stopped at the end-of-archive marker.
    while source.read(1024 * 1024):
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


def _scan(db, binary, capture, source, entries, open_entry):
    with TemporaryDirectory(prefix="ffs-unified-") as temporary:
        folder = Path(temporary)
        if entries is None:
            with open_entry(source) as member:
                if not _stage_sysdiagnose(member, folder):
                    return False
        else:
            for relative, name in entries.items():
                target = folder / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with open_entry(name) as member, target.open("wb") as output:
                    shutil.copyfileobj(member, output)
        with closing(iter_logarchive(binary, folder, workers=min(8, os.cpu_count() or 1))) as records:
            extract_airdrop(records, db, capture, prefiltered=True)
    return True


def report_rows(paths, rule):
    """Run the shared scan as needed and return rows for the requested rule."""
    if rule != "airdrop":
        raise ValueError("Unknown Unified Log rule")
    binary = _helper()
    if not binary.is_file():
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
    version = sha256(binary.read_bytes()).hexdigest()
    adapter = paths["_adapter"]
    captures = _captures(paths["_zip_names"])
    rows = []
    found = False
    database = Path(paths["_case_dir"]) / "unified_log_events.sqlite"
    with closing(sqlite3.connect(database, timeout=60)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS unified_log_scans (capture TEXT PRIMARY KEY)")
        for source, entries in sorted(captures.items()):
            capture = sha256(f"{rule}:{version}:{source}".encode()).hexdigest()
            completed = db.execute(
                "SELECT 1 FROM unified_log_scans WHERE capture = ?", (capture,)
            ).fetchone()
            if not completed:
                if not _scan(db, binary, capture, source, entries, paths["_open_zip_entry"]):
                    continue
            found = True
            for timestamp, process, pid, subsystem, category, message, evidence in db.execute("""
                SELECT timestamp, process, pid, subsystem, category, message, evidence
                FROM unified_log_airdrop WHERE capture_id = ? ORDER BY timestamp, decoder_row
            """, (capture,)):
                relative = (evidence or "").replace("\\", "/")
                physical = source if entries is None else entries.get(relative)
                rows.append({
                    "timestamp": datetime.fromisoformat(timestamp).timestamp() if timestamp else None,
                    "process": process, "pid": pid, "subsystem": subsystem,
                    "category": category, "message": message, "trace_file": relative,
                    "source_path": adapter.ui_path_from_physical(physical) if physical else None,
                })
    if not found:
        raise ValueError("No readable Unified Log capture was found")
    return rows
