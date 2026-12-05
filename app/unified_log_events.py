"""Single-worker Unified Log artifact extraction from an existing logarchive."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess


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


def extract_airdrop(records, db, capture_id, *, prefiltered=False):
    """Replace one capture's AirDrop results after a complete decoder run."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS unified_log_airdrop (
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
            PRIMARY KEY (capture_id, decoder_row)
        )
    """)
    db.execute("CREATE TABLE IF NOT EXISTS unified_log_scans (capture TEXT PRIMARY KEY)")
    count = 0
    with db:
        db.execute("DELETE FROM unified_log_airdrop WHERE capture_id = ?", (capture_id,))
        for decoder_row, record in enumerate(records, 1):
            message = str(record.get("message", ""))
            if not prefiltered:
                folded = message.translate(_ASCII_LOWER).partition("\0")[0]
                if not any(term in folded for term in _AIRDROP_TERMS):
                    continue
            db.execute(
                "INSERT INTO unified_log_airdrop VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (capture_id, decoder_row, record.get("timestamp"),
                 record.get("process"), record.get("pid"), record.get("subsystem"),
                 record.get("category"), message, record.get("trace_id", record.get("traceID")),
                 record.get("evidence")),
            )
            count += 1
        db.execute("INSERT OR IGNORE INTO unified_log_scans VALUES (?)", (capture_id,))
    return count


def iter_logarchive(binary, archive, workers=None):
    """Stream the reference decoder's JSONL without creating a decoded copy."""
    command = [
        str(binary), "--mode", "log-archive", "--input", str(archive),
        "--format", "jsonl",
    ]
    if workers is not None:
        command = [str(binary), str(archive), str(workers)]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, encoding="utf-8",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            for line in process.stdout:
                if line.strip():
                    yield json.loads(line)
            return_code = process.wait()
            if return_code:
                raise RuntimeError(f"Unified Log decoder exited with status {return_code}")
        finally:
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
    with closing(sqlite3.connect(args.database)) as db:
        with closing(iter_logarchive(args.decoder.resolve(), args.archive.resolve())) as records:
            count = extract_airdrop(records, db, args.capture_id)
    print(f"Saved {count:,} Unified Log AirDrop rows")


if __name__ == "__main__":
    main()
