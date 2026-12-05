"""AirDrop-related activity from Apple Unified Logs."""
from unified_log_case import matches_archive_entry, report_rows

name = "AirDrop — Unified Logs"
category = "Media & Files"
description = (
    "AirDrop-related messages matching iLEAPP's rules. Activity and state "
    "messages alone do not establish that a file transferred."
)
app_path = "db/diagnostics"
files = {}
core_fields = ["timestamp", "process", "pid", "subsystem", "category", "message", "trace_file", "source_path"]
timestamp_fields = {"timestamp": "s"}
timeline_skip = {"timestamp": "AirDrop rules include repeated sharing state snapshots"}
link_fields = ["source_path"]


def run(paths):
    return report_rows(paths, "airdrop")
