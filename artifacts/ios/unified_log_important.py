"""Shared selection of Unified Log records for artifact reports."""
from unified_log_case import matches_archive_entry, report_rows

name = "Unified Logs — Selected Records"
category = "Device & App Info"
description = (
    "Unified Log records selected by the pinned iLEAPP filter or the AirDrop rules. "
    "Rows preserve the log message and may include diagnostics or state snapshots."
)
app_path = "db/diagnostics"
files = {}
core_fields = ["timestamp", "process", "pid", "subsystem", "category", "message", "trace_file", "source_path"]
hidden_fields = ["log_record_id"]
timestamp_fields = {"timestamp": "s"}
timeline_skip = {"timestamp": "The combined rules include diagnostic rows and repeated state snapshots"}
link_fields = ["source_path"]


def run(paths):
    return report_rows(paths, "shared")
