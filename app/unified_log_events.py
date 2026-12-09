"""Single-worker Unified Log artifact extraction from an existing logarchive."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import subprocess
from threading import Event, Thread

from db_utils import open_unified_log_db


# iLEAPP scripts/artifacts/logarchive.py, logarchive_airdrop.
# SQLite LIKE folds ASCII characters only.
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_AIRDROP_TERMS = (
    "airdrop id",
    "sharingdaemon state",
    "scanning mode",
    "startsending",
    "new incoming transfer",
    "alertlog: idx:",
    "activating com.apple.sharing.sharesheet",
)


RESULT_TABLES = {
    "airdrop": "unified_log_airdrop",
    "important": "unified_log_important",
    "shared": "unified_log_shared",
}


def save_log_rows(records, db, capture_id, rule, *, prefiltered):
    """Replace one capture's selected rows after a complete decoder run."""
    table = RESULT_TABLES[rule]
    if rule != "airdrop" and not prefiltered:
        raise ValueError("Combined Unified Log records must be selected by the native helper")
    db.execute(f"""
        CREATE TABLE IF NOT EXISTS {table} (
            capture_id TEXT NOT NULL,
            decoder_row INTEGER NOT NULL,
            timestamp TEXT,
            process TEXT,
            pid INTEGER,
            subsystem TEXT,
            category TEXT,
            message TEXT NOT NULL,
            trace_id TEXT,
            evidence TEXT,
            labels TEXT,
            stages TEXT,
            PRIMARY KEY (capture_id, decoder_row)
        )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS unified_log_scans (capture TEXT PRIMARY KEY)")
    count = 0
    with db:
        db.execute(f"DELETE FROM {table} WHERE capture_id = ?", (capture_id,))
        columns = {column[1] for column in db.execute(f"PRAGMA table_info({table})")}
        for column in ("labels", "stages"):
            if column not in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        for decoder_row, record in enumerate(records, 1):
            message = str(record.get("message", ""))
            if not prefiltered:
                folded = message.translate(_ASCII_LOWER).partition("\0")[0]
                if not any(term in folded for term in _AIRDROP_TERMS):
                    continue
            db.execute(
                f"INSERT INTO {table} (capture_id, decoder_row, timestamp, process, pid, subsystem, "
                "category, message, trace_id, evidence, labels, stages) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (capture_id, decoder_row, record.get("timestamp"),
                 record.get("process"), record.get("pid"), record.get("subsystem"),
                 record.get("category"), message, record.get("trace_id", record.get("traceID")),
                 record.get("evidence"),
                 json.dumps(record["labels"]) if record.get("labels") else None,
                 json.dumps(record["stages"]) if record.get("stages") else None),
            )
            count += 1
        if rule == "shared":
            db.execute(f"""CREATE INDEX IF NOT EXISTS {table}_airdrop
                ON {table} (capture_id, timestamp, decoder_row) WHERE labels IS NOT NULL""")
        db.execute("INSERT OR IGNORE INTO unified_log_scans VALUES (?)", (capture_id,))
    return count


def extract_airdrop(records, db, capture_id, *, prefiltered=False):
    return save_log_rows(records, db, capture_id, "airdrop", prefiltered=prefiltered)


def iter_logarchive(binary, archive, workers=None, rule="airdrop", window=None, index_path=None,
                    cancelled=None, arguments=(), on_stderr=None):
    """Stream the reference decoder's JSONL without creating a decoded copy.

    *arguments* follow the mode (the search term); *on_stderr* gets each line
    the helper writes to stderr (its search summary), read on its own thread."""
    command = [
        str(binary), "--mode", "log-archive", "--input", str(archive),
        "--format", "jsonl",
    ]
    if workers is not None:
        command = [str(binary), str(archive), str(workers), rule, *map(str, arguments)]
    if window is not None:
        command.extend(map(str, window))
    if index_path is not None:
        command.append(str(index_path))
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, encoding="utf-8",
        stderr=subprocess.PIPE if on_stderr is not None else None,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        if on_stderr is not None:
            def drain():
                for line in process.stderr:
                    on_stderr(line.rstrip("\n"))
            Thread(target=drain, daemon=True).start()
        stop = Event()
        watcher = None
        if cancelled is not None:
            def stop_if_cancelled():
                while not stop.wait(0.1):
                    if cancelled():
                        if process.poll() is None:
                            process.kill()
                        return

            watcher = Thread(target=stop_if_cancelled, daemon=True)
            watcher.start()
        try:
            for line in process.stdout:
                if cancelled is not None and cancelled():
                    return
                if line.strip():
                    yield json.loads(line)
            return_code = process.wait()
            if return_code and not (cancelled is not None and cancelled()):
                raise RuntimeError(f"Unified Log decoder exited with status {return_code}")
        finally:
            stop.set()
            if watcher is not None:
                watcher.join()
            if process.poll() is None:
                process.kill()
                process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="An existing .logarchive directory")
    parser.add_argument("database", type=Path, help="Destination SQLite database")
    parser.add_argument("--decoder", required=True, type=Path, help="Mandiant unifiedlog_iterator")
    parser.add_argument("--capture-id", required=True, help="Stable identifier for this capture")
    args = parser.parse_args()
    if not args.archive.is_dir():
        parser.error("archive must be an existing directory")
    with closing(open_unified_log_db(args.database)) as db:
        with closing(iter_logarchive(args.decoder.resolve(), args.archive.resolve())) as records:
            count = extract_airdrop(records, db, args.capture_id)
    print(f"Saved {count:,} Unified Log AirDrop rows")


if __name__ == "__main__":
    main()
