"""report_api.py — the one list of what a report script (artifacts/<platform>/
<name>.py) can declare, and the keys allowed inside the nested declarations.
The app reads only these; a name or key not listed here is ignored by the
app, so tests/test_report_api.py fails a report that uses one (a typo such as
`timline_fields` would otherwise drop its times silently). Add a declaration
here, with its meaning, in the same change that makes the app read it.
How to use each: WRITING_ARTIFACT_PARSERS.md. Qt-free.
"""

# Module-level names a report sets. {name: what it does}
DECLARATIONS = {
    # identity and placement
    'name': "The report's display name.",
    'description': "What the report shows and its limits, shown above the table.",
    'warning': "A caution shown in the report header.",
    'category': "Category in Run Artifact Parsers and the Artifact Viewer (else from config/artifact_categories.json).",
    'app_group_label': "The app group the report is listed under.",
    'group_sort_key': "Order within its app group (int, default 100).",
    'is_group_overview': "The report an app node opens when the node is clicked.",
    'icon_app_id': "Bundle id / package whose icon the report shows (else from app_bundle_id / app_path).",
    # where its files are
    'app_path': "The app's container (Android data/data/<package>, iOS path); files are relative to it.",
    'app_bundle_id': "iOS: the app's bundle id, resolved to its data container.",
    'app_group': "iOS: the App Group id whose shared container holds the files.",
    'files': "{key: path} files the report needs, copied out before run().",
    'optional_files': "{key: path} files used when present.",
    'device_wide': "Reads the whole archive (a CaseContext) rather than one app's files.",
    'existence_check_paths': "Substrings one archive entry must contain for the report to be offered.",
    'requires_nested_extraction': "Embedded zips to extract before run().",
    'target_paths': "Paths the report reads directly from the archive.",
    'files_folder': "Folder name for the report's copied files (else the script name).",
    'requires_report': "Another report this one needs run first (its script name).",
    # columns
    'core_fields': "Columns shown by default, in order.",
    'hidden_fields': "Plumbing columns never shown.",
    'column_labels': "{column: header text}.",
    'timestamp_fields': "{column: unit} for raw time columns (s, ms, cocoa_s, cocoa_ns, webkit_us).",
    'byte_fields': "Columns holding byte counts, shown as sizes.",
    'media_fields': "Columns holding a picture/file path: thumbnails, Attachment hex.",
    'media_compare': "Open a row's pictures side by side.",
    'webpage_thumbnail_fields': "Media columns rendered as web pages, not images.",
    'link_fields': "Columns holding the archive file each row links to (File Browser Linked Report).",
    'photo_uuid_fields': "Columns holding a Photos ZUUID, linked to the asset's files (B-102).",
    'replay_fields': "Cached-page columns offered as an offline replay.",
    # time
    'timeline_fields': "{column: spec} what each time means on the Timeline (see TIMELINE_KEYS).",
    'timeline_skip': "{column: reason} times that are not events. Every timestamp_fields column is in one of the two.",
    # record location
    'record_source': "Where each row's bytes are, for Record hex (dict or list; see RECORD_SOURCE_KEYS).",
    'unified_log_context': "Rows offer 'Unified Log context' around their time.",
    # the Biome recipe (segb_records.biome_report_rows: no run() needed)
    'biome_stream': "Biome stream name(s) the report reads.",
    'biome_columns': "{column: schema field path} the columns made from each record.",
    'biome_labels': "{column: (source column, {value: label})} a readable column made from another.",
    'biome_where': "{column: value} only records whose column has that value.",
    'biome_records': "Record states read (default Written).",
    'biome_segments': "Segments read: 'local' (default) and/or 'tombstone'.",
    'biome_typedef': "A typedef to decode with instead of the built-in schema.",
    # the SQLite recipe (sql_recipe.sql_report_rows: no run() needed)
    'sql_file': "The files key of the database the query runs on.",
    'sql_query': "The SELECT (its columns are the report's), or a list tried in order for older schemas.",
    'sql_table': "The main table, for Record hex (the query selects rowid AS raw_rowid).",
    'sql_attach': "{schema name: files key, or '_case_db' / '_case_cache'} another database the query joins, as schema.table; an optional file not there is not attached.",
    'sql_labels': "{column: (source column, {value: label, '*': other-value text})} a readable column.",
    'sql_paths': "{column: (source column, how)} the archive file a stored path names (archive_path_of).",
    'sql_blob_files': "{column: (BLOB column, file name with {column}s)} the BLOB saved in the report's folder; its path.",
    'sql_media_links': "{column: (BLOB column, table, database column, rowid column)} the embedded-media sweep's file for it.",
    'sql_archive_file': "Instead of sql_file: a database's path in the archive, or a list tried in order (copied out with its -wal/-shm).",
    'sql_optional': "True: an error of the query is a run-log line and no rows (the report can do without it).",
    # the XML recipe (xml_recipe.xml_report_rows: no run() needed)
    'xml_file': "The files key of the XML file (text or ABX).",
    'xml_rows': "An ElementTree path from the root: each element found is a row.",
    'xml_columns': "{column: '@attr' | '@attr:int' | 'tag()' | 'text()' | 'other(@a,@b)'} read from each row's element.",
    # the plist recipe (plist_recipe.plist_report_rows: no run() needed)
    'plist_file': "The files key of the plist.",
    'plist_rows': "The key path of the rows: an array (each dict a row) or a dict (each dict value a row); '' the root.",
    'plist_columns': "{column: 'A/B' | 'A|B' | 'A||B' [':date' | ':text' | ':count' | ':empty'] | 'key()' | 'path()' | 'none()'}.",
    # the JSON recipe (json_recipe.json_report_rows: no run() needed)
    'json_file': "The files key of the JSON file.",
    'json_rows': "The key path of the rows, as plist_rows ('*' every value; 'children**' every node down a key).",
    'json_where': "{key: value} a row must have.",
    'json_columns': "{column: what}, as plist_columns (plus key(n), ancestors(name), offset(), size(), :int, :json).",
    'chromium_profiles': "True: the report is also made for each Chromium-based browser (app/chromium_profiles.py).",
    # messaging
    'chat_groups': "How rows group into chats (see CHAT_GROUPS_KEYS).",
    # deleted and changed records
    'unreferenced_files': "Reports of the files under a folder that no row of this report names (see artifact_runner._unreferenced_files_module).",
    'deleted_tables': "Deleted-records reports made from this one, one per table (see DELETED_TABLE_KEYS).",
    'report_type': "'recovered_records' for a deleted-records report with no run().",
    'recovered_records': "The table spec of a deleted-records report (see RECOVERED_RECORDS_KEYS).",
    # how it is shown
    'view_mode': "'document' to show the rows as a page instead of a table.",
    # functions
    'run': "run(ctx, paths) -> list[dict]: the rows.",
    'matches_archive_entry': "For a device-wide report: does this archive entry belong to it.",
}

# Set by the app on the reports it makes; a report script does not set them.
APP_SET = {
    'chromium_of': "Set by artifact_runner on a report made for a Chromium-based browser: the Chrome report it was made from.",
    'chromium_browser': "Set on a report made for a Chromium-based browser: the browser's name.",
    'chromium_profile': "Set on a report made for a Chromium-based browser: its profile folder.",
    'unreferenced_of': "Set by artifact_runner on an unreferenced_files report: its main report.",
    'deleted_of': "The main report a deleted-records report belongs to.",
    'deleted_table_of': "The main report whose deleted_tables entry made this report.",
    'deleted_reports': "The deleted-records reports made from this main report.",
}

TIMELINE_KEYS = {
    'meaning': "Required: what the time is, naming its source column.",
    'app': "Column holding the app.", 'app_name': "Fixed app name.",
    'event': "Column holding the event.", 'event_name': "Fixed event text.",
    'detail': "Columns joined into Detail.",
    'caution': "The source's catch, on every event (and what is not established).",
    'background_events': "Event values hidden unless 'Background events' is ticked.",
}

RECORD_SOURCE_KEYS = {
    'label': "Name in the source picker.",
    'file_key': "The files/optional_files key of the database.",
    'table': "Table name.", 'table_field': "Column holding the table name.",
    'rowid_fields': "Columns holding the row id, tried in order.",
    'presence_fields': "Columns that must be set for the entry to apply to a row.",
    'source_match': "Row 'source' values the entry applies to.",
    'ui_path_field': "Column holding the archive file (file-based reports).",
    'offset_field': "Column holding the byte offset (default raw_offset).",
    'length_field': "Column holding the byte length (default raw_length).",
    'plist_key_field': "Column holding a plist top-level key: the viewer finds the entry.",
}

CHAT_GROUPS_KEYS = {k: "" for k in (
    'key', 'id', 'name', 'sent', 'system', 'media', 'message', 'time', 'participants',
    'members', 'deleted', 'deleted_for_everyone', 'type', 'icon', 'sort', 'issued',
    'expires', 'setting', 'call_field', 'call_pattern')}

# Inside a recovered_records spec (and a deleted_tables entry, which adds the
# report-level keys below). Documented in artifact_runner beside
# recovered_records_report.
RECOVERED_RECORDS_KEYS = {k: "" for k in (
    'file_key', 'table', 'label', 'fields', 'version_fields', 'labels', 'derived',
    'not_found_in', 'json_fields', 'field_notes', 'links', 'blob_files', 'decode',
    'decoded_fields', 'deletion_log', 'stable_id', 'identity', 'orphan_of', 'stored_paths')}

# The report-level declarations a deleted_tables entry may set; copied onto
# the report made from it (artifact_runner._deleted_table_module).
DELETED_TABLE_MODULE_KEYS = (
    'name', 'description', 'warning', 'core_fields', 'hidden_fields', 'files',
    'optional_files', 'timestamp_fields', 'timeline_fields', 'timeline_skip',
    'media_fields', 'link_fields', 'photo_uuid_fields', 'category', 'app_group_label')

DELETED_TABLE_KEYS = RECOVERED_RECORDS_KEYS | {k: "" for k in ('script', *DELETED_TABLE_MODULE_KEYS)}
