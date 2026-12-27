# FFS Explorer — codebase map

Desktop forensics tool (PySide6) for browsing iOS/Android Full File System
extractions (Cellebrite / GrayKey zips) **without extracting them**: direct
seeks into the archive, plus a per-case folder for caches and results. It is
built around five things:
1. knowing which FFS format you're looking at;
2. scanning file headers so files are typed correctly even when the
   extension lies;
3. recovering media embedded *inside* other files (SQLite BLOBs, plist
   NSData);
4. double-clicking into native mobile formats (plist, SQLite, SEGB, XML,
   JSON, LevelDB/IndexedDB, ABX, raw protobuf) and just seeing the content;
5. a declarative scripting system for writing per-app parsers fast.

Everything else (bookmarks, Media Browser, keyword search, the tree UI) is
built on these.

**Always run with the project venv:** `venv/bin/python ffs-explorer.py`
(system Python lacks PySide6). `ffs-explorer.py` is ~2.6k lines; use the
section map below instead of reading it whole.

## Where things are documented — read this first

| File | Holds |
|---|---|
| **`ASSUMPTIONS.md`** | **Every fact about the data and every design decision**, with its evidence: the FFS formats and paths, what the zip reader relies on, scan scope, recovery limits, review-feature decisions, rejected ideas and why, Qt/build pitfalls. |
| `CLAUDE.md` (this file) | Code map and coding rules only. No facts or decision history. |
| `AGENTS.md` | Shared by every agent (Codex, Grok, Claude): how to use the code graph in `graphify-out/` (`graphify def/callers/importers/tests`) for where-is and who-calls questions. |
| `WRITING_ARTIFACT_PARSERS.md` | How to write a parser, with examples. |
| `STAGES.md` | Every stage the app runs (startup, case open, Process Case, parser runs, using the case, closing), each with what it does. Update it when a stage is added, removed or changed. |
| **Issue log** (ffs-notes repo) | **Open bugs, features, and ideas.** GitHub issues on `KlasScripts/ffs-notes`, plus the `ISSUES.md` inbox there. See "Issue log" below. |
| Thinking write-ups (ffs-notes `research/`) | Older ideas, the processing walkthrough, verification status, and review notes. Evidence only. Open work is the issue log. |

**`ASSUMPTIONS.md` is read-only.**
- Read the relevant entries before changing code they name.
- Never edit it without first agreeing the change with the user: propose
  what to add or correct, and the evidence, in conversation.
- If a change would break or rely on an entry, say so before making it.
- Don't put facts or decision history in this file; they go in
  `ASSUMPTIONS.md`, by agreement.

## Architecture in one paragraph

`ffs-explorer.py` builds the main window (`FastZipBrowser`) and owns archive
loading, the file tree/table, filtering, bookmarks, recents, and worker
lifecycle. Heavy or specialised features live in `app/` as **mixins**
(`HexViewerMixin`, `MediaViewerMixin`, `KeywordSearchMixin`,
`ArtifactViewerMixin`, `TimelineViewerMixin`, `SqliteViewerMixin`, `SegbViewerMixin`,
`LevelDbViewerMixin`, `TimestampDisplayMixin`, `WorkerLifecycleMixin`) that
`FastZipBrowser` inherits.
"The hex tab" means the mixin file, not the main file. Format *detection and
path mapping* (Cellebrite vs GrayKey, iOS vs Android) lives in
`app/adapters/`; other code branches on `ffs_adapter.format` where behaviour
genuinely differs, but raw format sniffing belongs only in the adapters. Long
work runs in `QThread` workers; first-open metadata parsing runs in a
separate **process** (`ffs_metadata.py`) and the embedded-media sweep in a
**process pool** (`embedded_media_scan.scan_job`), since both are CPU-bound.

## Data flow (opening an archive)

1. `FastZipBrowser.start_loading()` → case dir chosen/created.
2. `ZipMetadataWorker` (`app/zip_metadata_worker.py`) → `app/ffs_metadata.py parse_archive_metadata()` in a
   child process: central-directory parse, `ui_metadata` build, folder
   tree/sizes. A snapshot is saved to the case dir (msgpack) so re-opens are
   instant.
3. `FfsAdapter` (`app/adapters/ffs.py`) detects the format and maps `ui_path`
   to the physical zip path, and builds the GUID → bundle-id map for iOS
   containers. The five layouts and their path rules: `ASSUMPTIONS.md` §1–4.
4. Zip reading goes through `zip_cd_cache.py` (a local `.zcd`
   central-directory sidecar, so a network-hosted archive opens fast, and
   `zip_index.py`'s mapped index built from it once per case) plus
   `app/zip_entry.ZipEntry` (direct seek; a compressed entry is inflated
   from its own offset). A reopen first checks the zip at the path is the
   one the case was made from (`zip_cd_cache.matches_archive`, by content).
   What this relies on: `ASSUMPTIONS.md` §5–6.

## Processing and features — where to look

Details and decisions for each are in `ASSUMPTIONS.md` (section in brackets).

- **Header scan** (§8): tiers 0–3; Process Case offers Standard (2) and
  Everything (3) only, Tier 1 survives on older cases. Results go in
  `_header_type_overrides`, which every type-dependent feature reads. Scope
  comes from `scan_rules.py` + `config/scan_rules_{ios,android}.json`.
- **Embedded-media sweep** (§9): `embedded_media_scan.py`, with
  `embedded_media_skip_list.py` and `user_media_ignore_list.py` for noise.
- **Process Case stages** (§8, §10): header scan → nested archives →
  LevelDB indexing → embedded-media sweep → EXIF/video metadata, in that
  order by `ProcessDialog`; the integrity hash, and duplicate detection
  from LevelDB on, run beside the others (A-98). Each stage's work is a
  Qt-free function in `process_stages.py`, run in the run's stage process
  (`stage_host.py`); the dialog's QThread workers only wait for it.
- **Duplicates** (§10, A-69–A-71): `duplicate_scan.py` → `duplicate_files` table
  (`casecache.db`) → `_duplicate_files` / `_duplicate_groups`. The File
  Browser shows every copy (Duplicate Count/MD5 columns); the Media
  Browser's "Hide Duplicates" collapses each group via
  `_collapse_duplicate_paths`, also used by the "User Media (N · M to
  review)" count; bookmarking expands back to every copy
  (`_get_media_paths_for_bookmark`).
- **GrayKey acquisition hashes** (A-73): `graykey._parse_entry` reads the
  `S2`/`S1`/`MD` blocks into metadata `sha256`/`sha1`/`md5`;
  `_META_COL_HEADERS` + `self._meta_col_keys` add the "(GrayKey)" and "Capture" columns;
  `duplicate_scan` groups on the recorded SHA-256 (A-69).
- **Paths stored twice** (A-72): `zip_cd_cache._name_repeated_captures`
  renames every earlier copy via `capture_alias` ("sms [capture 1 of 2].db");
  `info.orig_filename` keeps the stored name for offsets; parsers skip
  `is_capture_alias` names. An earlier GrayKey copy identical to the last is
  not listed (`_suppress_identical_graykey_captures`, decided when the index
  is built; its name still opens the retained copy); saved duplicate rows
  drop it at case open (`_without_hidden_captures` in `ffs-explorer.py`).
- **Review features** (§10): Media Browser buckets and presets
  (`file_browser_presets.py`, shared with the File Browser), hover-scrub,
  "(EXIF)" columns, "Linked Report" column.
- **Format viewers** (§11): bplist, XML, SQLite, SEGB, JSON,
  LevelDB/IndexedDB, ABX, protobuf. All read-only toward the archive.
- **Import Bookmarks** (§14): `spreadsheet_import.py` (Qt-free) +
  `ImportBookmarksWorker`/`ImportBookmarksDialog` in `import_bookmarks_dialog.py`.

## Artifact parser scripting system

A parser is a script in `artifacts/ios/` or `artifacts/android/` with
`run(ctx, paths) -> list[dict]`. A new parser should be mostly
declarations, not plumbing. **Read `WRITING_ARTIFACT_PARSERS.md` first**; the
rules behind it are in `ASSUMPTIONS.md` §12.

Declarations a parser can set (the complete list, with the keys allowed
inside the nested ones, is `app/report_api.py`; `tests/test_report_api.py`
fails a report that uses a name or key not in it, and fails the app if it
reads a report attribute not listed there; a report's own constants start
with `_`):
- `app_path` / `app_group`: where the app's container is.
- `files` / `optional_files`: files to extract.
- `media_fields`: attachment paths (thumbnails, Attachment hex mode).
  A row with more than one picture opens the full-size viewer in row mode: a bar names each picture, a caption names the one shown, and the chosen column is kept across rows. `media_compare = True`: open side by side (rows that are a picture comparison). Put media columns in `core_fields` if the pictures are the evidence.
- `timestamp_fields`: `{field: unit}`, unit one of `s`, `ms`, `cocoa_s`,
  `cocoa_ns`, `webkit_us`.
- `timeline_fields` / `timeline_skip`: what each time means (and the
  source's caution) for the Timeline tab, or why it is not an event; every
  time column must have one (`tests/test_timeline_declared.py`). A meaning
  that is not established is said so in its caution, never guessed. Optional
  `background_events`: Event values the Timeline hides by default.
- `record_source` (with `source_match`/`presence_fields`): which raw cell(s)
  a row came from, for Record hex mode.
- `recoverable_tables`: retired (A-95, 2026-11-21): a main report holds live
  rows only; deleted records go in a `recovered_records` report (below).
- `hidden_fields`, `core_fields`: column visibility.
- `device_wide = True`: scans the whole archive (given a `CaseContext`).
- `requires_nested_extraction`: embedded zips to extract before `run()`.
- `view_mode = "document"`: render as a markdown page.
- `report_type = "recovered_records"` with `recovered_records = [...]`: a
  deleted / changed records report with no `run()` (the loader attaches
  `artifact_runner.recovered_records_report`): per table the columns that
  matter, `version_fields`, optional `labels` / `derived` / `not_found_in`;
  never joined; `deleted_of` names the main report, whose app location and
  files it takes (`artifact_runner._take_from_main_report`); identical
  copies are one row with `copies`; `orphan_of` also lists a media table's live
  rows whose message is gone (status Orphaned). Optional `json_fields` (a JSON-object column split into
  `<field>.<key>`), `field_notes` (a checked caveat per row), `links` (where
  another table's row with this key was found: ids compared, never joined),
  `blob_files` (a BLOB saved as a file for `media_fields`). One table per
  report, each row flagged `damaged` when not whole. Declared in the main
  report as `deleted_tables` (one entry per table, e.g.
  `artifacts/android/whatsapp.py`): `artifact_runner._deleted_table_module`
  makes each a report of its own, and `artifact_viewer.with_deleted_reports`
  runs them whenever the main report runs, on its extracted files
  (`files_folder`); the run dialog doesn't offer them separately. In the
  Artifact Viewer tree each sits under its main report (`deleted_tree_item`).
  `unreferenced_files` (B-14) is made and listed the same way
  (`_unreferenced_files_module`, `deleted_of`): the files under a folder of
  the app that no row of the main report names (`unreferenced_files_report`).
  Optional `stable_id` (columns that never change, e.g. a message's text id)
  stops a row id SQLite gave to a new row making a deleted record look
  Changed; needed when the table's id is not AUTOINCREMENT or Core Data.

Shared helpers in `app/artifact_runner.py` (import directly):
`open_db_readonly` (the only way to open an evidence SQLite file),
`log_note` (a line in the parser run log, e.g. why an optional table was
skipped), `open_archive_db` (a database copied out with its
`-wal`/`-shm` and opened read-only, for a script that picks its databases
itself), `read_ui_bytes`, `archive_files`, `sibling_parser` (another script in the same folder,
e.g. usagestats.py's events), `embedded_media_path` (File Browser path of a BLOB image the sweep
extracts, for `link_fields`), `device_path_to_ui_path` / `resolve_mediastore_uri`
/ `archive_has` (Android paths and MediaStore URIs to archive paths), `open_leveldb` (a folder in the app, or from the archive root with a leading `/`), `decode_plist_blob`, `text_plausible`,
`parse_chromium_dom_storage_key` / `resolve_chromium_session_storage_names`,
`decompress_http_body`, `first_nonempty`, `missing_ref_label`,
`resolve_path_after_marker`. Add a helper only when a second real parser
needs it.

## Case folder databases (`app/db_utils.py`)

- **`casecache.db`**: rebuildable cache, deleted and rebuilt on a schema
  mismatch.
- **`caseresults.db`**: examiner work and findings, never deleted
  automatically.

Which table belongs where and why: `ASSUMPTIONS.md` §13.

## app/ modules

| File | What it is |
|---|---|
| `adapters/ffs.py` | `FfsAdapter`: format/platform detection, path resolution (`resolve`, and back with `ui_path_from_physical`), `container_parents()`, `is_android()`, `is_ios_system_entry()` (the iOS system partition is not included, A-82), `build_app_registry()`, scan-rule accessors. |
| `adapters/graykey.py` | GrayKey zip metadata (timestamps/xattrs from extra fields); UT/UX parsers also used for `zip_extras`. An entry without a UT block gets no time and `no_ut` (never its DOS time, which is local), counted in the warning banner (`missing_ut_warning`, `FastZipBrowser._missing_ut_count`). |
| `csstore.py` | Vendored (MIT) Apple LaunchServices csstore parser, the main source of iOS's `app_registry`. |
| `ffs_metadata.py` | Qt-free first-open parsing (child process); msgpack snapshot pack/unpack; `load_snapshot_from_case`. The parse also works out every folder's file count (`_folder_file_counts`, saved beside the folder sizes) and the file table's User Media bits, so case open only reads them. |
| `db_utils.py` | Case DB open/schema/save-load helpers. Each database's tables and migrations are one ordered list (`_CACHE_SCHEMA`, `_RESULTS_SCHEMA`: a CREATE statement, `('alter', sql)` for an added column, or a data-fix function) run by `_apply_schema`; add a table or migration there, in order. |
| `zip_entry.py` / `zip_reader.py` | `ZipEntry` (the archive-read handle every viewer uses), `ZipReader` (raw offset reads, thread pool), `read_nested_entry` (repacked nested archives, cached index). |
| `zip_cd_cache.py` | `.zcd` central-directory sidecar, `load()` (entries from `zip_index`), `CachedZipView`, `compute_data_offsets`. Tests: `tests/test_zip_offsets.py`, `tests/test_zip_readers.py`. |
| `zip_index.py` | The archive's file directory as one compact, memory-mapped index (`<zip>.ffsidx` in the case folder), built once from the `.zcd`; entries read as zipfile reads them, except the name rule of ASSUMPTIONS.md A-80 (UTF-8 names without the flag; a backslash is kept), with each changed name's old form recorded. Qt-free. Tests: `tests/test_zip_index.py`. |
| `case_names.py` | Updates a case made by an older version to the A-80 names, once per case (`case_settings.zip_name_rule`): path columns in both case DBs, saved folder tree dropped for rebuild, one `run_log` row. Called by `ZipMetadataWorker._update_case_names` before the snapshot is used. Qt-free. Tests: `tests/test_case_names.py`. |
| `ios_system_check.py` | Once per iOS case: signs of jailbreaking or sideloading (a fixed path list: OWASP MASTG, rootless jailbreak folders, package managers, TrollStore; plus `/etc/hosts` lines a stock phone lacks) and how much of the system partition the extraction holds (A-82, A-83). Run by `ZipMetadataWorker._run_system_check` (`run_for_case` in a child process, `run_and_save` in the window's thread if no child can start), stored as a `run_log` row (`ios_system_check`); `FastZipBrowser._show_system_check_dialog` shows it at case open only when signs are found (once per case, after the tree, before Process Case on a new case: `_after_case_ready`), leading with the signs and then what is out of scope; always from Tools ▸ iOS System Check. Qt-free. Tests: `tests/test_ios_system_check.py`. |
| `header_scan.py` | Magic-byte/text file-type detection (`classify_magic`). |
| `file_types.py` | File type by name: the extension sets, the one extension → type table (`_EXT_TO_TYPE`) and `_get_file_type`. Qt-free (the parse process uses it). |
| `header_counts.py` | How many files each header-scan tier reads (`_header_tier_counts`, `_header_candidate_matches`), saved per case in `casecache.db` (`_header_tier_counts_cached`); the first-open parse process counts and saves (`ffs_metadata._save_header_tier_counts`), so case open only reads it. Qt-free. Tests: `tests/test_first_open_speed.py`. |
| `scan_rules.py` | The one scope for the header scan, zips, the embedded-media sweep, User Media, Web Cache Media, the Timeline's detailed files and Keyword Search's All User Data: an exclude list (`config/scan_rules_{ios,android}.json`, each row a folder with no user data, its `why` and `checked`); everything else is in. `include_prefixes()` is `('',)` (the whole partition; match with `folder_match()`), `exclude_rules()` feeds Preferences ▸ Media & Views' "Folders That Aren't User Data…" (`_show_scan_folders_dialog`); `media_folder` rows are only the Selected Only tree's landmarks (`media_folders()`). |
| `evidence_shortcuts.py` | The "Jump to ▾" menu's locations, each with its per-OS-version candidates (newest first; a `{group id}` segment is an iOS app group container found through the GUID map, e.g. Notes' `NoteStore.sqlite` in `group.com.apple.notes`; a `*` pattern opens the folder of its first match, read from every file name, so only a fallback, B-89); `resolve()` picks the first one the extraction has, and the menu greys out an entry with none. Android users are read from the extraction (`android_users`: numeric folders under `data/user`, `data/user_de`, `data/media`, `data/system_ce`, ...); `android_shortcuts(user=u)` gives that user's entries (never a hardcoded 0), shown as a submenu per user other than 0, typed from `data/system/users/<u>.xml` (`user_type_label`, never the name). Paths are Cellebrite-form (no `private/var/`; `prefix_shortcut` adds it on GrayKey). Sources and version notes: `EVIDENCE_LOCATIONS.md`. Qt-free. Tests: `tests/test_evidence_locations.py` (no jump target is in a `scan_rules` excluded folder). |
| `reduced_image.py` | The mark (zip comment) of a reduced test image made by `scripts/reduce_image.py`; the app shows it in red over an open one (`_update_os_coverage_banner`). That script is for test images only, never a case, and is not in the released app: it reads the image, keeps every kept file's content, dates and extra fields (GrayKey blocks and trailers, Cellebrite's msgpack) as the image packs them, and writes a compressed `_UNZIP_BEFORE_USE.zip` to share, samples media, keeps every app, supported or not, except pure media players (`MEDIA_APPS`) or outside `--only GROUP`, and refuses to write without `--test-data` and a typed sentence. Qt-free. |
| `os_coverage.py` | The OS versions whose evidence locations were checked on real images (`CHECKED`) and documented by sources (`DOCUMENTED`); `warning()` gives the banner text shown under the time banner when an extraction is newer, older or of unreadable version. Update `CHECKED` only after checking a real extraction against `EVIDENCE_LOCATIONS.md`. Qt-free. |
| `embedded_media_scan.py` | The embedded-media sweep. What it cannot read goes into `problems` (`note_problem`) and the rest is still found; `processing_registry.problems` keeps it per file. A failure of the computer (disk full) is raised, so the file is scanned again. |
| `media_list_dialogs.py` | View/Edit windows for the embedded-media skip list (`EmbeddedMediaSkipListDialog`; `_ask_skip_reason` asks why when an entry is added), the files the sweep could not fully scan (`NotFullyScannedDialog`) and the shared ignore list (`UserMediaIgnoreListDialog`). |
| `single_file_embedded_media.py` | The File Browser's "Search for Embedded Media" on one file: `SingleFileEmbeddedMediaWorker` (processing-registry check first, "Scan Anyway" forces it) and its non-modal `SingleFileEmbeddedMediaDialog`. |
| `process_stages.py` | Process Case's stages as Qt-free functions (`header_scan`, `unpack_archives`, `leveldb_index`, `embedded_media_sweep`, `media_metadata`, `duplicates`, `integrity_hash`): each reads the case folder and archive, saves its own results, reports through paced `progress` / `cancel_check` callbacks; `ffs-explorer.py`'s stage QThreads only call them. Also the helpers they share (candidate lists, archive discovery), the worker counts (`CPU_PROCESSES`, `DISK_PROCESSES`), and Qt-free versions of what the window worked out for Process Case: `header_type_overrides`, `local_media_metadata_candidates`, `leveldb_folders` / `leveldb_unindexed` / `plan_leveldb_jobs` (here, not in `leveldb_viewer.py`, whose source is its decode version), `due_after_header_upgrade` / `due_after_unpacking`, `MediaGroupConfirmer`. Phase 1 of running Process Case in a child process (phase 2: `stage_host.py`). Tests: `tests/test_process_stages.py`. |
| `stage_host.py` | Process Case's stages in a child process of their own (phase 2): `StageHost.start` once per run (below-normal priority, in a kill-on-close job object with every process it starts, B-100), `call(fn, kwargs, events, cancel_check)` runs a `process_stages` function by name (`STAGES`), its callbacks and cancel crossing as messages, several at once; the file list and folder map go by their mapped file plus changes, big dicts in pieces (`CHUNK`). `HostUnavailable`: the stage runs on its thread in the window's process (`process_stage_workers.py` `_run_stage`); `StageFailed`: reported, never re-run there (`_StageThread`, `ProcessDialog._on_stage_failed`). LevelDB indexing stays on its thread (its jobs hold open `ZipEntry` handles; its decode is already on worker processes). While duplicate hashing may start a pool, it and the sweep or media metadata share one process budget (`PoolBudget`, max of the CPU and disk settings) instead of each starting a full pool. Qt-free. Tests: `tests/test_stage_host.py`, `tests/test_pool_budget.py`. |
| `duplicate_scan.py` | Process Case duplicate detection: size+CRC grouping, MD5 to confirm (inode shortcut where trusted); with `confirm_group` (Process Case's default: groups holding a picture or video) only accepted groups are read, the rest saved as *possible* duplicates (`POSSIBLE` marker in the md5 field): `load_duplicate_files` returns confirmed rows only, `load_possible_duplicates` the rest, shown as "possible N" in the File Browser's Duplicate Count only. Also `proven_copies()`: files proven identical with no read (same size+CRC plus the same GrayKey SHA-256 or trusted inode), used by Header Scan (`_header_copy_map` / `_scan_headers_once_per_copy` in `ffs-explorer.py`) to read each set once and give every copy the result; size+CRC alone is never proof. Also the File Browser's duplicate helpers (`_format_duplicate_cols`, `_duplicate_groups_for`, `_without_hidden_captures`, `_split_duplicate_results`). Qt-free. Tests: `tests/test_header_scan_copies.py`. |
| `embedded_media_skip_list.py` | Known-noise database skip list for the sweep. Each entry has `details` (why, checked), shown in View/Edit List and required when adding (`add_entry(entry, platform, why, checked)`); the shipped file's `withdrawn` map takes a shipped entry back off installs (`_apply_withdrawn`). Tests: `tests/test_skip_list_seed.py`. |
| `source_version.py` | `source_version(path)`: a module's logic version, the hash of its own source, the staleness key of what it made (LevelDB search index, embedded-media sweep registry, App Intelligence scan). Qt-free. |
| `archive_slice.py` | `_LazyZipSlice`: a read/seek/tell/readline view of one entry's bytes in the archive by direct seeks (one handle, or the worker thread's shared one); used by EXIF/video metadata and video thumbnails (`media_metadata_scan`, which re-exports it, `video_decode`, `thumb_decode`). Qt-free. Tests: `tests/test_media_slice_readline.py`. |
| `media_metadata_scan.py` | EXIF/video container metadata extraction (`extract_image_exif`, `extract_video_metadata`). Every text metadata field (`extract_all_text`: all EXIF tags, XMP, IPTC, comments, C2PA, PNG text incl. compressed, TIFF tags, video tags; a PNG's data after its end) goes to `casecache.db` `media_metadata_text` for Keyword Search; `STAGE_RULE` stamps the run. 'taken' is EXIF `DateTimeOriginal` (Exif sub-IFD, never IFD0 `DateTime`) with `taken_offset` from `OffsetTimeOriginal`, or the video container's UTC time; `taken_display` / `taken_utc_seconds` (None without an offset: local time is never used as UTC). `TAKEN_RULE` is stamped on the EXIF run log; an older run makes Process Case offer the stage again. Parsed on worker processes (`scan_all`, threads below 400 files); how many is Preferences ▸ Performance, CPU-heavy (`worker_counts.py`, A-98). Tests: `tests/test_exif_taken.py`. |
| `user_media_ignore_list.py` | The shared ignore list: left out of User Media, Web Cache Media, zip discovery, EXIF, the embedded-media sweep and the Timeline's file sources. Every stage asks `FfsAdapter.ignore_test()` (app entries by bundle id, resolved through the GUID map the adapter carries, `set_guid_map`); the embedded sweep records the list it ran with (`_save_ignore_list_used`) so a view asks for a rerun when an entry is taken off. The header scan still reads ignored files (so they keep their type and stay reviewable). |
| `keyword_lists.py` | Grooming/drug keyword lists: shipped baseline (with sources) + the examiner's own terms and on/off choices (`keyword_lists_user.json`). Qt-free. |
| `keyword_lists_dialog.py` | Tools ▸ Keyword Lists window. |
| `chat_messages.py` | A messaging report's chats as message lists (`load_chat_messages`: grouped by the parser's `chat_groups` declaration, oldest first), for the red flags and the chat views. Qt-free. Tests: `tests/test_chat_parsers_declare.py`. |
| `chat_flags.py` | Red flags: ranks a messaging report's chats by a pattern (categories in one session, request→media, media-heavy, unexplained deletions; rare terms weigh more) with reasons and key messages. Scored in a worker process (`compute_in_process`, run by the viewer's `RedFlagsWorker`) and kept in `casecache.db` `red_flags` under `fingerprint` (report rows, keyword lists, `FLAGS_VERSION`); messages read by `chat_messages.py`. Qt-free. |
| `term_matcher.py` | Tolerant keyword matching (number/symbol swaps, stretched/spaced letters, text-speak, typos with a dictionary guard). Qt-free. |
| `off_window.py` | The one way window code runs work that grows with the case (the rule: the window thread only does work bounded by what is on screen): `run(key, fn, *args, done=, failed=, still_valid=)` on a few long-lived worker threads, result on the window thread, newest run per key wins, `cancel(key)`; `warm_pools` (every pool thread started at app start: a thread started during a case open waits for Python's lock); chunked helpers for worker threads (`sorted_chunked`, `dedupe_chunked`, `set_chunked`, `merged_chunked`: never one call over a case-sized list, which holds Python's lock and freezes the window); `Pace` for a worker's progress signal (at most one per 0.1 s: Qt handles queued signals before its timers, so one per file kept the window busy for minutes in Process Case). A case-sized result goes to the window as `Signal(object)`, never `Signal(dict)` (copied through a Qt map), and is saved by the worker, not the window's done handler. Used by the Media Browser list (`media_viewer._media_list_compute`) and the File Browser's background sort. Tests: `tests/test_off_window.py`. |
| `case_open.py` | `CaseOpenMixin` (inherited by `FastZipBrowser`): opening a case — `start_loading`, `on_metadata_ready`, building the tree, the case-meta load jobs (`_start_case_meta_load`), header-tier counts, the iOS System Check notice, Process Case on a new case (`_open_process_dialog_for_new_case`, `_after_case_ready`), the case lock and open timing (`_CaseLockOverlay`). Moved verbatim from `ffs-explorer.py` (step 2f). |
| `file_preview.py` | `FilePreviewMixin` (inherited by `FastZipBrowser`): what a selection shows in the preview panel — `_load_file_preview` routing a file, a LevelDB virtual entry, an embedded-media item or a nested-archive entry to the right viewer tab, `_render_as_text`, clearing and resyncing the previews. Moved verbatim from `ffs-explorer.py` (step 2j). |
| `process_launch.py` | `ProcessLaunchMixin` (inherited by `FastZipBrowser`): what the window works out before Process Case and opening it — unextracted archives, LevelDB folders and their search coverage, `_index_leveldb_folders_batched`, `_open_process_dialog`. Moved verbatim from `ffs-explorer.py` (step 2k). |
| `mcp_toggle.py` | `McpToggleMixin` (inherited by `FastZipBrowser`): the AI preference's controls and the embedded MCP server's start/stop from the window (consent dialog, `_toggle_mcp_server`, client config, shutdown at close; the server itself is `mcp_control.py`). Moved verbatim from `ffs-explorer.py` (step 2l). |
| `process_results.py` | `ProcessResultsMixin` (inherited by `FastZipBrowser`): what Process Case results do to the open window — header types applied in slices and the header-scan indicator, nested archives and embedded media injected into the tree (older embedded-media names renamed), media metadata, duplicates, attachment links (`_read_attachment_links`, and `_add_report_link_actions`), nested extraction applied; `_set_metadata_many`. Moved verbatim from `ffs-explorer.py` (step 2m); tests patch its names here. |
| `file_actions.py` | `FileActionsMixin` (inherited by `FastZipBrowser`): the File Browser's per-file actions — embedded-media skip list entries scoped to the app (`_app_scoped_skip_entry`, Android user and GUID folders generalised), the User Media ignore list, one file's embedded-media search, extract from the context menu, scan the selected files' headers, the nested-archive time note. Moved verbatim from `ffs-explorer.py` (step 2n). |
| `bookmark_panel.py` | `BookmarkPanelMixin` (inherited by `FastZipBrowser`): the left-column bookmark panel and selection groups — the groups list and colours, New Group / Add to group / Show group (`_show_bookmark_group`), saving the current selection as a group, the Selected Files entry, the user-media counts shown there, the File Browser's bookmark tints. Moved verbatim from `ffs-explorer.py` (step 2e). The bookmark *tree* views and previews are `bookmark_tree.py`. |
| `file_view.py` | `FileViewMixin` (inherited by `FastZipBrowser`): the File Browser's table — the model for the current folder or selection (`_set_file_model`, `_refresh_folder_view[_recursive]`, `_rebuild_file_view_from_checked`, `_new_lazy_model`, rows by `_build_entry_row`), columns and per-folder layouts, the text / date / type filters and filter+sort presets, file selection and double-click, the table's right-click menu (`show_table_context_menu`), and the "Jump to" menu. Moved verbatim from `ffs-explorer.py` (step 2i). |
| `folder_tree.py` | `FolderTreeMixin` (inherited by `FastZipBrowser`): the folder tree — building it (`reload_tree_entirely`, children in batches and on expand), finding and inserting items, navigating to a path (`navigate_tree_to_path`), what a tree click shows (`_on_tree_current_changed`), the tree's right-click menu, background folder file counts, column and splitter fit. Moved verbatim from `ffs-explorer.py` (step 2h). |
| `selection_ticks.py` | `SelectionTicksMixin` (inherited by `FastZipBrowser`): ticking in the tree and the File Browser (whole branches, full-folder collapse, exclusions under a ticked folder, `_set_branch_checked`, `on_tree_item_changed`), the folder tick state, the Selected Files count, the checkbox column, and the dual-root "Selected only" tree (`_selected_only_apply`, `_rebuild_selected_only_children`). Moved verbatim from `ffs-explorer.py` (step 2g); the selection itself is `selection_state.py`. |
| `selection_state.py` | `FileSelection`: the files ticked on their own (`FastZipBrowser._checked_files`, a property that always holds one), keeping each folder's count of ticked files (`parents`) through every in-place change; `scope_of` (the "Selected Only" scope) and `partial_folders_of` (half ticks) work from those folders, not every file. Also the Selected Only plan and the ticked-file count (`_selected_only_plan`, `_top_scope_paths`, `_count_selected_files[_steps]`), and the tree's marker values (`_TREE_PLACEHOLDER`, `_BM_ROOT`, `_SELECTED_ROOT_MARKER`) and column minimum (`_TREE_COL_MIN`). Qt-free. Tests: `tests/test_selection_state.py`. |
| `child_priority.py` | The background child processes (first-open parse, zip index build, iOS system check): `lower_this_process()` (below normal priority, so the window is served first) and `end_now()` (end at once when the work is saved; Python's normal exit freed millions of objects while the window waited). The parse child also runs with garbage collection off. Qt-free. |
| `config_seed.py` | Ships an examiner-editable config list with every install: seed in `_internal/config`, merged once per entry into the file next to the exe. Qt-free. |
| `files_by_google_glide.py` | Files by Google Glide disk-cache linker: rebuild ResourceCacheKey hashes (scan/Recents/grid/list/viewer), link via index → media store → Safe folder → absent ids → carved external.db size/mtime; its queries are declared and read through the SQLite recipe (`sql_archive_file`). Used by the Google Files thumbnail reports. Qt-free. |
| `file_browser_presets.py` | Shared filter+sort presets (File Browser dropdown, Media Browser buttons). |
| `filter_sort_preset_dialog.py` | `FilterSortPresetDialog`: the New/Edit Preset window for those presets. |
| `export_progress_dialog.py` | `ExportProgressDialog`: progress window while files are exported from the archive. |
| `bg_pools.py` | The window's shared thread pools: `_BG_POOL` (general background jobs) and `_CASE_OPEN_POOL` (case-open jobs, one at a time). |
| `app_prefs.py` | App preferences in QSettings: `_load_prefs` / `_save_prefs`, `_apply_worker_processes` (sets every module's worker counts; the zip index build reads `app_prefs._EMBEDDED_MEDIA_PROCESSES`), `_worker_setting_text`, recent-archive labels (`_format_archive_entry`, `CASE_SLOT_OPTIONS`), `_format_tool_ts_local`. |
| `header_scan_helpers.py` | Header scan tiers: labels and coverage, the Tier 3 warning, the scan-folders window, candidate counts, the per-case counts and stopped mark (`HEADER_SCAN_STOPPED_KEY`), staleness. |
| `path_change_check.py` | `_wait_off_window` (a slow job off the window thread behind a wait message) and `_do_path_change_check` (does a case's archive path still hold the same archive). |
| `case_settings_dialog.py` | `CaseSettingsDialog`: the Case Settings window. |
| `preferences_dialog.py` | `PreferencesDialog`: the Preferences window and its tabs. |
| `process_stage_workers.py` | Process Case's stage threads (`_StageThread` and one subclass per stage: header scan, nested archives, integrity, embedded media, media metadata, duplicates, LevelDB index, single-file scan), `_run_stage`, and the integrity check's sidecar-hash reading. |
| `process_dialog.py` | `ProcessDialog`: the Process Case window; picks and runs the stages in order. |
| `zip_metadata_worker.py` | `ZipMetadataWorker`: a case's first open and later loads (the archive parse in a child process, `_ffs_parse_child`; nested and embedded items planned into the tree, `_nested_inject_plan` / `_embedded_inject_plan`), `wait_for_parse_tail`. Tests patch the parse here, not on the main module. |
| `file_table_model.py` | `FileTableModel`: the File Browser's table (rows, column tooltips, sorting) and the metadata column names (`_EXIF_HEADERS`, `_META_COL_HEADERS`), plus the extra columns' names and formatters (Linked Report, Inode, Link Count, Duplicate Count, MD5; `_APPLE_COCOA_EPOCH_OFFSET`). |
| `lazy_selection_model.py` | `LazySelectionModel`: the Show Only Selected table, rows built when first shown; sliced sorting (`_run_in_slices`, `_sorted_in_slices`) and `FRAME_BUDGET_SECS`. |
| `extractor_worker.py` | `ExtractorWorker`: exports files from the archive, with Windows-safe export paths (`_sanitize_export_rel`, `_fs_path`). |
| `dialog_helpers.py` | Shared Qt dialog-construction helpers; no business logic. |
| `startup_log.py` | Bounded startup/error log + crash/stall snapshot (`Tools → Open Log Folder`). A native crash's Python stacks (faulthandler, private `native_crash.raw`, headed with the run id) reach the shareable `crash.log` at the next start as code locations only, and each crash is also kept in `shareable/crashes/` (newest 10), naming that run's dump. Qt-free. Tests: `tests/test_native_crash_log.py`. |
| `crash_dump.py` | Windows only: a minidump (`crash-<run>.dmp`, native stacks of every thread, no heap) on an unhandled exception (access violation) or an abort, written to the private log folder only (stack memory can hold case text; F-176), newest 5 kept; then the process ends at once. `scripts/read_crash_dump.py` prints the fault and the crashed thread's native stack. Qt-free. Tests: `tests/test_crash_dump.py`. |
| `freeze_log.py` | GUI-freeze logger, off by default (`ENABLED`; Preferences ▸ Performance "Log window freezes", applied at once by `startup_log.set_freeze_logging`; the freeze check turns it on for its run): a QTimer beat from `main()`; a watcher thread logs each freeze over 0.5 s to the startup log with the GUI thread's sampled stack, the call it is in (read from the bytecode; `exec()` = inside Qt) and the other busy threads (code locations only, no values); when the watcher itself was shut out it names the thread that used the CPU meanwhile (per-thread CPU time: the lock holder), or says no CPU was free; `beat()` notes a gap the watcher missed; faulthandler dump to crash.log at 15 s; exit watchdog ends a process still alive 20 s after "exiting". Qt-free. |
| `freeze_check.py` | Scripted freeze check, the release gate for window freezes: only with `--freeze-check <plan.json>` (`start_if_asked`, from `main`). Opens the plan's existing case, walks the tree, File Browser, Media Browser pages and kinds, the biggest report (opened and scrolled), the Timeline (a filter typed, then cleared), a Keyword Search; optionally runs parsers and opens their report (`run_parsers`) and runs Process Case on a new case (`process_case`); closes other dialogs that open on their own, and writes every freeze (`freeze_log.listeners`, with the step and the window thread's stack) to the result JSON. Two limits (owner, 2026-12-06): `limit_s` (0.25 s) for every step where the examiner uses the window; `processing_limit_s` (1 s) for `PROCESSING_STEPS` (starting, opening the case), where a short stall is acceptable. Run by `scripts/freeze_check.py` (source, or `--exe` for a build; exit 0 = no freeze over its step's limit). |
| `file_table.py` | The case's file list (ui_metadata) and folder contents (folder_map) as one memory-mapped sidecar in the case folder (`files-<token>.ffsfiles`, named in the load snapshot, SNAPSHOT_VERSION 6): number columns + null bits, one name pool, CRC-32 hash table, each row's folder position (`folder_pos`, built at open for an older table), a USER_MEDIA bit per file under the User Media locations with the locations it was made by (`um_rule`; `user_media_paths` answers only while they match, else the caller walks the folders), same design as `zip_index.py`. `FileList`/`FolderMap` are MutableMappings with a dict on top for runtime additions; entries read from the file are fresh dicts (assign back or use setdefault); `copy()` is cheap; `add_new` sets many entries in one step with the not-stored keys found beforehand (`stored_keys_absent`, the case-open injection plans, B-93). Loops over every file use `fields_of`/`any_set` (columns), not `.items()`. `write()` refuses anything that wouldn't read back exactly, and the snapshot then keeps the dicts. zip_ui_paths is an IN_ZIP bit per file (`ZipPaths`, a read-only Set); the snapshot names the `.ffsidx` instead of storing zip_names when its name set is exactly theirs (checked at pack time, cd_sha256 checked at load). Also in the snapshot, worked out once at parse: the empty-folder list; header-scan counts for the table's files are saved in casecache.db (`_header_tier_counts_cached`). Qt-free. |
| `version.py` | The running release (e.g. `v0.50.21`) for the window title and startup log line: `version.txt` in a frozen build (written by the spec), `git describe` in a source run. Qt-free. Tests: `tests/test_version.py`. |
| `timestamp_display.py` | `TimestampDisplayMixin`: timestamp-mode banner, `format_ts`, Timestamp Display dialog. |
| `worker_lifecycle.py` | `WorkerLifecycleMixin`: `_retire_worker` / `_release_worker` / `_reap_retired_worker` / `_stop_all_workers` for background QThreads (stop without blocking the GUI; keep a reference until finished so Qt does not abort). `closeEvent` stays on `FastZipBrowser` and still calls `_stop_all_workers`. Tests: `tests/test_release_worker.py`. |
| `archive_offset.py` | The device's likely UTC offset from the zip's DOS time (local wall clock) vs its UT mtime (UTC), sampled from the cached index (`detect_from_archive`): a fixed offset, a daylight-saving pattern (two bins an hour apart: no fixed offset offered), or none; plus the IANA zones that give the zip's offset for at least 97% of the sampled files at their own dates, never one picked. Display only (Timestamp Display's "Archive offset (DOS vs UT)" mode, stored in `case_settings` `archive_offset` / `archive_zone_choice`); evidence times stay UT/UTC. Qt-free. Tests: `tests/test_archive_offset.py`. |
| `device_timezone.py` | Best-effort handset/acquisition/system timezone detection. |
| `keyword_search.py` | Search workers (main archive, nested archives, LevelDB index, file/folder names: `NameSearchWorker`, matched in `name_search.py`'s process for a big case; names are Names & Paths and Search All only, Keyword searches contents), `KeywordSearchMixin`, `SqlHitInterpretWorker`. Options (on by default): "Media: metadata only" (pictures/videos searched by their saved `media_metadata_text`, not their bytes; start/end 256 KB without it) and the "All User Data" scope (`user_data_skip`: leaves out the scan rules' exclude folders, the same files as the header scan). Results tree builds a file's hit rows when it is expanded (`_search_show_hits`); results-DB writes go through one writer thread (`_write_results_db`). |
| `name_search.py` | Keyword Search's file and folder name matching (`name_matches`, `_match_name_or_path`, also imported by `keyword_search.py` under the same names): from `PROCESS_MIN_NAMES` names in a process of its own (`find_in_process`, below-normal priority, in `stage_host`'s kill-on-close job), which reads the file list and folder map from their mapped file plus the names added and removed since (a scope list is sent in pieces) and sends back only candidates; `NameSearchWorker` checks those (scope, folder, archive name, skip list). A container GUID's bundle-id spelling goes as a map (`display_map`). `Unavailable`: matched on the worker's thread. Qt-free. Tests: `tests/test_name_search.py`. |
| `keyword_scan.py` | Keyword Search byte matching, run in worker processes (`search_job`: a list of stored entries read by offset, hits back), including the keyword inside base64 (`make_base64_patterns`, each candidate decoded to confirm) and, for a non-ASCII keyword, its case, decomposed (NFD) and Windows-1252 forms (`keyword_forms`), and, for a phone-number keyword, its formatted, no-country-code and reversed forms (`make_phone_patterns`). Qt-free. Tests: `tests/test_keyword_scan.py`. |
| `hex_viewer.py` | Hex tab; Record/Attachment toggle and record-source combo. |
| `jp2_decode.py` | JPEG 2000 decoding (`.jp2`/`.j2k`/`.jpf`/`.jpx`, or the JP2/codestream header) with Pillow's OpenJPEG in a pool of worker processes (`PROCESSES`, the CPU-heavy setting): `decode` (pixels, at a reduced resolution level for thumbnails), `to_png` (for a page rebuilt from a web cache). A worker that dies on a file ends that file's decode only; the pool is replaced. Used by `media_viewer._load_qimage` / `_image_thumbnail` on every platform (Qt has no Windows reader), `ThumbnailWorker` (its own waiting threads, one per worker) and `safari_cache`. Qt-free. Tests: `tests/test_jp2_decode.py`. |
| `media_viewer.py` | Media Browser grid (`MediaFileListModel`/`MediaGridDelegate`), `MediaFullViewDialog`, seen-tracking; the "User Media" and "Web Cache Media" views (`_user_media_paths`, `_web_cache_media_paths`, opened by `_open_view`; a view needs the Standard header scan, `_view_stage_on_record`). Decoding (A-64): `_load_qimage` (full size); thumbnails made in `thumb_decode`'s worker processes by `ThumbnailWorker` (which only reads the cache and hands each file over by offset), cached in `casecache.db` `thumbnails`. Tests: `tests/test_media_decode.py`. |
| `thumb_decode.py` | Every thumbnail (pictures, HEIC, JPEG 2000, video first frame) read, decoded, shrunk and JPEG-encoded in a pool of worker processes (F-177 phase 2, B-86/B-98): `make_thumbnail` (the job: by offset in the archive, a local file or bytes), `submit`/`outcome`/`unpack`, `stuck` (a worker past `TIMEOUT_S` is ended), `BROKEN` (a worker died or was ended: the files in flight are tried again, a file that breaks it on its own is labelled, `ThumbnailWorker._decode_group`), `available()` (a self-test in a worker; if Qt can't decode there, `ThumbnailWorker` decodes on its own threads as before). The decode functions (`_image_thumbnail`, `_heif_to_qimage`, `_jp2_to_qimage`) live here and are imported by `media_viewer`. `PROCESSES` is the CPU-heavy setting. Tests: `tests/test_f177_off_window.py`. |
| `video_decode.py` | A video's first frame (`first_frame`: PyAV, one decoding thread, at most `MAX_PACKETS` packets, display rotation applied), called inside `thumb_decode`'s worker processes; its own pool (`submit`/`result`, `TIMEOUT_S`) is used by the threads fallback (`media_viewer._video_thumbnail`). Never decoded in the window's process (B-86: Windows "Not Responding" for minutes when switching views while videos decoded). `PROCESSES` is the CPU-heavy setting. Qt-free. Tests: `tests/test_video_decode.py`. |
| `decoder_pool.py` | `DecoderPool`: the replaceable spawn worker pool `jp2_decode`, `thumb_decode` and `video_decode` share (started with the module's current `PROCESSES`, dropped when broken or stuck, `shutdown` at close). Qt-free. Tests: `tests/test_shared_helpers_2026_12_14.py`. |
| `parent_watch.py` | B-100: `spawn_pool()` / `spawn_process()` start every worker process the app uses; each worker runs a thread waiting on its parent's sentinel and exits when the app is gone (after a crash or forced exit too). Qt-free. Tests: `tests/test_parent_watch.py`. |
| `sqlite_viewer.py` | Database tab: committed view by default (`prepare_database`, via `sqlite_reader`), WAL before/after, and recovered versions from `sqlite_recovery` (WAL history, journal, unfinished write/delete, carved), carved in the background (`SqliteRecoveryWorker`, via the worker process and `casecache.db`) and kept per table; date-column guesses from one pass without BLOBs (`_sql_column_samples`); prepared databases kept per session (`_PREPARED`, path + size + CRC) so returning is instant. |
| `epoch_guess.py` | Database tab: guesses which epoch format a number column holds (a quick look, not a parser). Qt-free. |
| `epoch_store.py` | Database tab: which columns are times — the examiner's choices, then built-in `config/epoch_formats.json`, then the guess. Qt-free. |
| `segb_records.py` | Shared SEGB report reading and GrayKey capture comparison, and the Biome recipe: a report declaring `biome_stream` / `biome_columns` (with optional `biome_labels`, `biome_where`, `biome_records`, `biome_segments`, `biome_typedef`) gets its rows from `biome_report_rows` (and `run()` / `matches_archive_entry` from `artifact_runner` when it has none); every row has `STANDARD_COLUMNS` (record time, state, segment, `source_path`, `raw_offset`, `raw_length`), so Record hex needs no declaration (`artifact_viewer` default); records in deleted segments a report does not read are counted in its run log. No report decodes Biome itself (`tests/test_biome_recipe.py`). |
| `segb_viewer.py` / `segb_schemas.py` | SEGB/Biome tab and built-in stream schemas. |
| `leveldb_viewer.py` | `LevelDbViewerMixin`: LevelDB/IndexedDB records as virtual files. |
| `leveldb_index_job.py` | Worker-process side of the LevelDB/IndexedDB search index (`index_job`: an already-extracted folder decoded by `leveldb_viewer.run_leveldb_search_index`; `job_bytes` orders the biggest first), run by `LevelDbIndexWorker._run_on_pool`; how many is Preferences ▸ Performance. Kept out of `leveldb_viewer.py` so its decode-version hash is unchanged. Qt-free. Tests: `tests/test_leveldb_index_pool.py`. |
| `artifact_runner.py` / `artifact_db.py` / `artifact_viewer.py` | Parser plugin system: running, storing, viewing. The parser list (`load_artifacts`) is loaded once per platform and kept until a script file changes (`_scripts_signature`). One job's parsers share `paths['_run_shared']` (`run_artifact(shared=)`, a dict per job of a run, `parallel_reports`: reports sharing work name the same `shares_work` in `config/artifact_categories.json` so they run in one job) where backend helpers keep work several reports need — `files_by_google_glide` links once for its three reports, `chrome_cache._parsed_cache` parses the Chrome cache once for Media and Pages (each writes only its own files, `parse_all_entries(keep=)`); scripts never touch it. `paths['_read_zip_many'](names)` reads many entries in order with one offset lookup and a few threads. Bookmarks in a report (2026-12-16): a row bookmarked itself or by an attachment (`load_report_bookmarks`: report-row bookmarks found by their kept values, attachment links joined to bookmark entries) is tinted with its first group's colour and named in a virtual "Bookmarks" column (not in the table; split bands for 2+ groups, `highlight_delegate.paint_bookmark_bands`); "Bookmarked only" narrows the rows; refreshed on every bookmark change. The row a jump lands on is outlined (`LANDED_ROLE`, `paint_landed_outline`) until another report or chat opens or another jump; never saved. |
| `artifact_table_model.py` | The Artifact Viewer's report table: `ArtifactTableModel` (rows from caseresults.db, sorted off the window by `_ReportSortWorker`, row tints, the virtual Bookmarks column: `bookmarks_text`, `BOOKMARKS_HEADER`) and `ArtifactFilterWorker`. Moved verbatim from `artifact_viewer.py` (split step 3a), imported back there under the same names. |
| `artifact_run.py` | Running parsers from the window: `ArtifactRunnerDialog` (Run Artifact Parsers; `parsers_for_case`, `parsers_for_case_saved`, `runner_list_ident`) and `ArtifactRunnerWorker` (runs them through `parallel_reports`, takes each result into caseresults.db), `with_deleted_reports` / `with_required_reports`. Moved verbatim from `artifact_viewer.py` (split step 3b), imported back there; tests patch its names here. |
| `parallel_reports.py` | Run Artifact Parsers on worker processes (F-165): `plan_jobs` puts a run's reports into jobs (a report with its deleted reports, required report and `shares_work` group from `config/artifact_categories.json`; `"run": "first"` jobs, the Unified Log, started before the rest), then longest first by `last_durations` (run_log); a run of one job runs in the app's process; `run_job` runs a job in a spawn worker and writes each report to a temporary SQLite file, which `ArtifactRunnerWorker._take_result` merges into caseresults.db (`artifact_db.merge_artifact_table`, ATTACH + INSERT…SELECT in one transaction; workers never write caseresults.db). A `replay_fields` report sends its rows back for the window's page check. `ArtifactRunnerWorker.parallel = False` runs everything in its thread. Also `RecordingZipView` / `earlier_capture_warnings` (A-72). Qt-free. Tests: `tests/test_parallel_reports.py`. |
| `coredata_model.py` | What a Core Data store says about itself: `entity_properties` / `history_tombstones` read the model in `Z_MODELCACHE` (raw-deflate NSKeyedArchiver); the properties flagged 16 (kept on deletion), in name order, name persistent history's `ZTOMBSTONE0..n` (observed on 820 Photos.sqlite deletions, iOS 14.7-18; not documented by Apple). Qt-free. Tests: `tests/test_coredata_model.py`. |
| `usage_events.py` | Android UsageEvents.Event type codes and names (`EVENT_TYPES`), shared by Usage Stats and Digital Wellbeing (Google, Samsung). Qt-free. |
| `xml_recipe.py` | The XML recipe (text or ABX): a report declaring `xml_file` / `xml_rows` (an ElementTree path, one row per element) / `xml_columns` (`@attr`, `@attr:int`, `tag()`, `text()`, `other(@a,@b)`) gets its rows from `xml_report_rows` (read with `xml_spans`, so each row has `raw_ui_path` and the element's bytes for Record hex; `missing=None` tells an unparsable file from no rows) and, with no `run()`, `run()` and a Record hex entry from `artifact_runner`. Qt-free. Tests: `tests/test_xml_recipe.py`. |
| `json_recipe.py` | The JSON recipe: `json_file` / `json_rows` / `json_where` / `json_columns`, read the plist recipe's way (`plist_recipe.tree_rows` / `document_rows`: `*` levels with `key(n)`, a `children**` descent with `ancestors(name)`, `offset()` / `size()`); with no `run()`, `run()` from `artifact_runner`. Qt-free. Tests: `tests/test_json_recipe.py`. |
| `plist_recipe.py` | The plist recipe: a report declaring `plist_file` / `plist_rows` (key path of an array or dict of rows; `*` levels and a `children**` descent, `tree_rows`) / `plist_columns` (`A/B`, `A|B`, `A||B`, `:date` / `:text` / `:count` / `:empty`, `key()`, `path()`, `none()`) gets its rows from `plist_report_rows` (`decode_plist_blob`; `missing=None` tells an unreadable plist from no rows) and, with no `run()`, `run()` from `artifact_runner`. Qt-free. Tests: `tests/test_plist_recipe.py`. |
| `sql_recipe.py` | The SQLite recipe: a report declaring `sql_file` / `sql_query` (a list is tried in order for older schemas, the run log says which) / `sql_table` / `sql_attach` (another database, joined as `schema.table`; `_case_db` / `_case_cache` attach the case's caseresults.db / casecache.db, e.g. `device_info`, `media_metadata` EXIF, `header_types`; an optional file the archive lacks is not attached, so the next query of a list runs) / `sql_labels` / `sql_paths` (a stored path's archive file, `artifact_runner.archive_path_of`, shared with `stored_paths`) gets its rows from `sql_report_rows` (a second query is a module dict of the same declarations; `"sql_lookup": True` marks one whose columns only feed `run()`, `"sql_optional": True` one whose error is a run-log line and no rows; `sql_session`, opened by `artifact_runner` around each `run()`, opens each database once; `sql_blob_files` (a BLOB saved as a file in the report's folder) / `sql_media_links` (the embedded-media sweep's copy) / `sql_archive_file` (a database by its archive path, or a list of them: the first there; `archive_db_path` gives the copied file, e.g. for carving) / `sql_file: "_case_db"` (caseresults.db); `sql_report_rows(..., missing=None)` tells "not readable" from "no rows"; no report opens a database or runs SQL itself (`tests/test_reports_declare_sql.py`); schema markers (`resolve_markers`: `{A|B}` table, `<Entity>` Core Data entity number, `{T?}` optional join, `a.{C1|C2}` column, `OPTIONAL(a.C)`) for apps whose schema changes every version; a made column sits after its source; a missing table is a run-log line and no rows) and, with no `run()`, `run()` from `artifact_runner` (working columns named `_…` dropped); `sql_table` gives Record hex by default, named as the report. `apply_labels` is shared with the Biome recipe; `select_columns` reads a query's plain columns for the check that a deleted-records report names them as its main report does. Qt-free. Tests: `tests/test_sql_recipe.py`, `tests/test_sql_schema_versions.py`, `tests/test_sql_recipe_reports.py`. |
| `report_api.py` | The reports' API: every declaration a report script can set (`DECLARATIONS`, each with its meaning), those the app sets on reports it makes (`APP_SET`), and the keys allowed inside `timeline_fields`, `record_source`, `chat_groups`, `deleted_tables` and `recovered_records` (`DELETED_TABLE_MODULE_KEYS` is the runner's list). Add a declaration here in the change that makes the app read it. Qt-free. Tests: `tests/test_report_api.py`. |
| `artifact_categories.py` | Category → App → Report arrangement for Run Artifact Parsers and the Artifact Viewer, from `config/artifact_categories.json` (kept out of the parsers so their hash-derived versions don't change); a parser's own `category` / `app_group_label` wins; anything unset is listed under "Other (category not set)", never hidden. Qt-free. Tests: `tests/test_artifact_categories.py` (every shipped parser has a category). |
| `chromium_profiles.py` | Chromium-based browsers (Brave, Edge, Opera, Samsung Internet: `BROWSERS`, each with package, profile root and profile folder, listed once seen on an image): the loader makes every Chrome report declaring `chromium_profiles = True` once per browser (`browser_module`: `files` paths mapped by `profile_path`, deleted_tables renamed `<script>__<browser>`), so Record hex, deleted records and links work unchanged; `paths['_chromium_profile']` for a path built in `run()`. The examiner's own additions: `chromium_browsers.json` (`user_list_path()`, next to the exe when frozen; `user_browsers()`, marked not checked); `artifacts/android/web_browsers.py` lists every browser profile found and whether it is read. Qt-free. Tests: `tests/test_chromium_profiles.py`. |
| `chrome_cache.py` | Chrome HTTP-cache decode shared by the `chrome_cache_*` parsers. |
| `xml_spans.py` | Android XML (text, via expat, or ABX, via `ccl_abx` fix 3) parsed to an ElementTree root plus each element's own bytes (`parse_with_spans`, `span_fields`), for Record hex on XML-sourced reports (B-103). Qt-free. Tests: `tests/test_xml_spans.py`. |
| `plist_spans.py` | Where each top-level value of a plist dict is (`top_level_spans`, binary or XML plist), for Record hex on a report declaring `plist_key_field` (the viewer finds the entry; the decoded plist opens at the key, `ArtifactViewerMixin._art_plist_entry_hex`). Qt-free. Tests: `tests/test_record_hex_file_sources.py`. |
| `photo_assets.py` | Which files are a Photos asset, by ZUUID, from the Photos Metadata report (`zuuid_files`, its `attachment_path`; `live_photo_videos`, the one Live Photo `.MOV` pairing rule, also used by the File Browser's ZUUID column). Also the File Browser's photo columns (`_PHOTO_HEADERS`, `_build_photo_index`, `_compute_photo_flags`). A report naming an asset only by ZUUID declares `photo_uuid_fields`: `build_attachment_links` stores a `zuuid:` key, `db_utils.load_attachment_links` matches it to files when read (unmatched kept under `UNMATCHED_PHOTO_LINKS`), and the report's column paints the photo (`ArtifactTableModel.set_media_id_columns`, `MEDIA_PATH_ROLE`), B-102. Qt-free. Tests: `tests/test_photo_uuid_links.py`. |
| `protobuf_fields.py` | Raw protobuf reading for parser scripts, no schema: `fields` (field, value; `fixed=False` skips fixed 32/64-bit fields), `fields_at` (with each field's offset and length), `grouped`, `first`; strict (damage raises `ValueError`). Used by the Android notification, Usage Stats, Media Trash and Files by Google reports. Qt-free. Tests: `tests/test_shared_helpers_2026_12_14.py`. |
| `safari_shared.py` | Readers shared by the iOS `safari_*` reports: History.db file set and Cocoa time column, read-only SQLite rows tolerant of older schemas, plist helpers. |
| `webkit_cache.py` | WebKit NetworkCache (iOS Safari HTTP cache, `Version 16`) record decoder: `parse_record` (URL, top-level site the resource was loaded under, store time, headers, body inline or `-blob`; `consistent` only when every size adds up), `iter_records` over an extracted folder, `sniff_type` (real type from the body). Foundation for the planned Safari cache reports. Qt-free. Tests: `tests/test_webkit_cache.py`. |
| `firefox_cache.py` | Firefox (Gecko) cache2 entry decoder for Firefox for Android and GeckoView apps (`cache2/entries/<sha1>` and `doomed/<n>`): body, key/URL, fetch count, last fetched/modified, response head; `is_consistent` only when every byte is accounted for. Used by the embedded sweep for Web Cache Media. Qt-free. Tests: `tests/test_browser_caches.py`. |
| `safari_cache.py` | One pass over Safari's WebKit cache in the archive (both locations: `Library/Caches/WebKit/...` iOS 17, `Library/Caches/com.apple.mobilesafari/WebKit/...` iOS 27.2) for the `safari_cache_media` / `safari_cache_pages` reports: media written to the report's files folder (JPEG 2000 also as a PNG display copy), each HTML page as a plain `.mhtml` (`chrome_cache.build_synthetic_mhtml`, exact-URL parts only), pages ↔ media by exact URL, plus media named by a page's own cached scripts/JSON (two steps, `referenced_via_page_data`). Qt-free. Tests: `tests/test_webkit_cache.py`. |
| `replay_store.py` | The cached files a page replay may serve: cache reports (`safari_cache.collect`, `chrome_cache.parse_all_entries`) write every decoded body to `<report files>/replay/` with `index.json` (url → file, type, site, time, copies; largest body per URL); `Store` reads it. Qt-free. Tests: `tests/test_cache_replay.py`. |
| `cache_replay.py` | Replay a cached page with its scripts on (report declaration `replay_fields`, right-click "Open replay (scripts on)", `artifact_viewer._art_add_replay_action`): every http(s) request redirected to `ffscache://` and answered from the replay store only (missing → empty answer, other schemes blocked, all logged and exportable); script clock fixed at the cache time; banner says it is not the evidence. `prepare_web_engine()` runs before the QApplication (`ffs-explorer.py`): registers the scheme and points the whole app's web engine at a dead proxy with DNS prefetch, background networking and non-proxied WebRTC off. Seal checked by `scripts/replay_seal_check.py` (canary listeners, positive control). |
| `cache_page_validation.py` | Cache page reports (`safari_cache_pages`, `chrome_cache_pages`): each rebuilt page is loaded once as the preview and once as the offline replay in a hidden web view on the window thread (`CachePageValidation`, a layout/decoded-media probe, network sealed as in `cache_replay`), `LANES` pages at once (one per physical core, 4 to 16: verdicts identical at 4 and 16 on 481 pages, two changed at 24), each lane with its own preview profile; replay looks every 0.5 s for 2.5 s and is blank only if every look was (`replay_verdict`). A page blank in both is left out of the report (`apply_page_validation`), an unclear one is kept, rows not checked stay `unverified` (`preview_validation` column). Progress "Checked n of N pages" in the run log. Run by `artifact_viewer`. Tests: `tests/test_cache_page_validation.py` (the WebEngine ones need a desktop session). |
| `airdrop_log_summary.py` | Interprets scoped AirDrop log messages for the artifact report while keeping the original message available. |
| `unified_log_activity.py` | Classifies app-open and URL-action observations from selected Unified Log rows. Each report reads the rows the shared scan labelled with its prefix (`App launches: `, `URL opens: `), set by `native/unified_log/rules/app_launches.json` and `url_opens.json` alongside `airdrop.json`; AirDrop keeps only the unprefixed labels. A new focused report needs its rules file in `SHARED_RULES` (`main.rs`) and its terms in `ileapp_important.sql`. |
| `unified_log_case.py` | Discovers captures, runs the shared native decoder, and serves selected records and AirDrop findings from the case database. The decoder reads a capture's files in place in the case archive (`_log_input` writes a manifest of each entry's offset, sizes, method and CRC: `_write_manifest`; the entry opener carries `zip_path` / `info` for it); only a capture inside a sysdiagnose `.tar.gz` (or an entry the helper can't read) is copied, staged temporarily, and for searches kept once in the case folder (`unified_log_inputs/`, `_kept_capture`). Also `search_records` (Keyword Search ▸ Unified Log, F-185): the helper in `search` mode, every trace file decoded unless `exact=False`, progress passed on (`on_progress`). Decoder threads: `decoder_workers` (one per physical core, fewer when free memory would not hold them). The helper hands trace files out from a shared queue and writes each file's records in path order, so its output is the same for any thread count (`main.rs`); the pinned iLEAPP query is evaluated in Rust with SQLite's LIKE/= rules (`src/predicate.rs`; `important-exact` keeps SQLite as the reference, `FFS_UL_CHECK_PREDICATE=1` asks both on every record and reports disagreements). |
| `unified_log_search.py` | Keyword Search ▸ "Unified Log" mode (F-185), a mixin `KeywordSearchMixin` inherits: `UnifiedLogSearchWorker` runs `unified_log_case.search_records` off the window, results in their own sortable table (UTC time with milliseconds, process, PID, record type, subsystem, category, message, trace file), double-click shows the record, menu opens the Timeline around it or the trace file. Every trace file is decoded by default; "Quick" decodes only the files whose raw bytes hold the term and misses values written as numbers, hashes, addresses or times, which the status says (`QUICK_CAUTION`; a search kept before 2026-12-18 was quick). `UnifiedLogSearchDialog`: a non-modal progress window like Keyword Search's (steps, files decoded, records found, time left from bytes decoded), not shown in Search All. Every search is kept in `caseresults.db` (`unified_log_searches`, `unified_log_search_hits`; one per term and mode, a new run replaces it) and listed under Recent in this mode; choosing one shows the kept records without decoding again (`save_search`, `list_searches`, `load_search`). The native side: `native/unified_log/src/archive.rs` (where the log files come from: a staged folder, or a manifest of the ZIP's entries read in place, size and CRC-32 checked; progress lines on stderr in search mode, `main.rs`) and `src/search.rs`: the quick check, a pre-scan of the decompressed trace blocks (UTF-8, UTF-16, a GUID's raw bytes; oversize records followed to the files pointing at them) so only files that may hold the term are decoded; a term also in the format strings decodes every file. Tests: `tests/test_unified_log_search.py`, `tests/test_unified_log_in_place.py`, `cargo test`. |
| `report_search.py` | Keyword Search ▸ "Reports" mode, a mixin `KeywordSearchMixin` inherits: `search_reports` (Qt-free) searches every `artifact_<script>` table in `caseresults.db` (deleted-record reports included) for the term, Unicode case-insensitive with ' ’ ‘ alike; SQLite LIKE narrows each table, the exact test runs on the candidates. `ReportSearchWorker` runs it off the window; results table: report, row time (first `timestamp_fields` column), matched columns (`column_labels`), matched text, the row's first core fields. Double-click opens the row (`_art_jump_to_report_row`); menu adds the Timeline around its time. Recent keeps the term and runs it again (reports are searched in under a second; `search_all.save_recent`). Tests: `tests/test_report_search.py`. Right-click a result: "Open row in report", and for a messaging report "Open row in its chat" (`ArtifactViewerMixin._art_jump_to_chat_row`: the chat from the row's value in the report's own `chat_groups["key"]` column, so every messaging report has it with no code of its own; the File Browser and Media Browser right-click on a file linked to a messaging report row offers it too, `_add_report_link_actions`; the row is selected once the chat's rows are in, `_art_select_once_shown`). |
| `search_all.py` | Keyword Search ▸ "Search All", a mixin `KeywordSearchMixin` inherits: one term as file and folder names (its own table, `_make_name_search_worker`), file content (Keyword mode's run and tree), Unified Log and Reports (their tables). A tab per part over the results, each with its count ('not run', 'not present' for no Unified Log capture, or 'failed', with the reason in its tooltip); a part cut at its 50,000-row limit says so (Unified Log "50,000 of 825,510 shown" from `_ul_found`; Reports "first 50,000, search stopped at the limit"); one part's results at a time, the first part with results until a tab is clicked (owner request 2026-12-16). The Tree / Table dropdown (`search_layout_combo`) switches the tab shown: content as in Keyword mode, names grouped by folder and report rows by report (`_sa_trees`, table by default); the Unified Log is a table only; right-click a tab to open the part in its own mode. The content run stops other searches when it starts, so the other parts start from it (`_sa_content_started`); it overrides the Unified Log and Reports row/done handlers to keep the counts. Recent for Reports and Search All: `caseresults.db` `recent_mode_searches` (`save_recent`, `list_recent`); a Reports entry runs again (seconds); a Search All entry shows file content and the Unified Log from what those modes kept and searches names and reports again (`_sa_restore`). Tests: `tests/test_search_all.py`. Recent: a finished Reports or Search All search keeps the rows it showed (`keep_search` → caseresults.db `kept_search_parts`: report hits, Search All's names) and opens again from them, every tab as it was, nothing searched again; content and Unified Log come from their modes' own stores. Keyword Search saves every hit it shows, including those in unpacked archives and LevelDB records (`search_results.extra`, since 2026-12-16). |
| `bookmark_records.py` | Bookmarks that are not files: report rows, Unified Log records and Keyword Search content hits (`search_hit_record`: file, offset, context; the term kept beside it), in `caseresults.db` `bookmark_records` (same groups as `bookmark_entries`). Each keeps its own copy of the values (a report's rowids change when it is run again) and a fingerprint (no doubles in a group); `find_report_row` finds the row again in the current report by its values. `counts` feeds the tree. Qt-free. Tests: `tests/test_bookmark_records.py`. |
| `bookmark_record_ui.py` | `RecordBookmarkMixin` (inherited by `KeywordSearchMixin`): the Bookmark ▸ group / New Group… menu for report rows (Artifact Viewer `_art_add_bookmark_action`, Reports search), log records (Unified Log search) and content hits (Keyword results' hit rows, `_search_hit_bookmarks`). |
| `bookmark_tree.py` | The bookmark panel as a tree: `BookmarkTree` / `BookmarkItem` (a QTreeWidget and item that also take the panel code's list calls), `BookmarkViewMixin`: each group's branches (Searches = log records and keyword hits, Artifacts > one per report, Files; a hit opens at its offset in the Hex Viewer, `_bm_open_hit`). The Bookmarks centre tab lists every bookmark (files, media, report rows, log records, keyword hits). A click previews that type with the viewer it already uses (`_bm_preview`); a right-click opens it in its own tab (`_bm_go`: File Browser, Media Browser, Artifact Viewer, Keyword Search). A group click (`_bm_activate_group`) opens the Bookmarks tab with every bookmark in the group. On the File Browser, a group that holds only files stays there and shows those files. The click collapses every other group (`_bm_expand_group`); a files-only group stays collapsed, and any other type opens fully, including its reports. A child (`_bm_clicked`) shows only that type. A file row's right-click opens it in the File Browser; a search or artifact row has no menu. The Files child opens those files in the File Browser or the Media Browser (`Open in File Browser`, `Open in Media Browser`); no item offers "Show in Bookmarks tab". Open report (`_bm_open_report`) switches to the Artifact Viewer and shows that report's rows. While a bookmark view is current the Media Browser shows that view's media, not the previous folder's selection (`_bm_take_media_tab`). On the Bookmarks tab the folder tree and the Selected Files row are hidden (`_bm_file_browser_chrome`); the File Browser still shows both. The panel is in the left column, so the same tree serves every tab. Tests: `tests/test_bookmark_tree.py`. |
| `unified_log_events.py` | Unified Log decoder stream and atomic report-row storage. |
| `ufdr.py` | Standalone reader for a Cellebrite report package (`.ufdr`): `report.xml` file records, bookmark tags, entity links and other sections as JSON, original extraction path kept apart from the package's member path, the optional `DbData` database dump and its JSON. Not yet wired into the window (F-173). Reads the report package, never an FFS archive. Qt-free. Tests: `tests/test_ufdr.py`. |
| `ufdr_bookmarks.py` | Command-line exporter: PASX bookmarks (`TagInstances.json`) joined to a UFDR's file records by GUID, into an `.xlsx`, standard library only; fast direct search of the stored XML member with a streaming-parser fallback, unmatched bookmarks kept, `--verify-unique` for a full scan. Benchmark: `scripts/benchmark_ufdr_bookmarks.py`. Qt-free. |
| `nested_archive.py` | Extracts one embedded archive into `case_dir/nested_archives/` (idempotent). An entry's stored `mdate` says its clock (`entry_mdate`/`parse_mdate`): UT and gzip MTIME are UTC; DOS-only is "(local, zone unknown)", never a UTC mtime, shown orange with a tooltip and a note above the table (`_local_time_tip_for_row`, `_update_nested_time_note`). `recover_missing_records` re-records unpacked files whose `casecache.db` rows were lost at a cache rebuild (matched by `stored_name_for`, also under an archive's pre-A-80 path; a gzip's time read from the original `.gz` header by offset), run at case open (`_recover_nested_records`, logged in `run_log`). |
| `sqlite_carve.py` | Byte-level SQLite decoding and carving primitives; `recover_deleted_rows` (reports' `recoverable_tables`, now via `sqlite_recovery`); `locate_live_row`/`locate_offset`/`identify_structure`/`build_page_map`; `rowid_alias_column` (SQLite's exact INTEGER PRIMARY KEY rule). |
| `sqlite_reader.py` | The one way an evidence SQLite file is opened: committed view (WAL applied, hot journal rolled back on a temp copy), checkpoint view (main file alone), `immutable=1` only with no `-wal`/`-journal` beside the file; `stage`, `committed_image`, `journal_pages`; notes for the caller to show. Used by `open_db_readonly`, the Database tab, the carver. Qt-free. Tests: `tests/test_sqlite_reader.py`, fixtures `tests/sqlite_fixtures.py`. |
| `stage_timing.py` | Per-stage time and machine use for Process Case and the first open (`StageLog`, psutil sampled every 2 s; off with Preferences ▸ Performance "Record a performance log", on by default: `stage_timing.ENABLED`): cores busy in the app and its worker processes, most workers at once, machine-wide disk MB/s, worker setting, logical/physical cores. Appended to `stage_timing.tsv` in the case folder; hooked in `ProcessDialog._stage_begin` / `_finish_operations` and `start_loading` / `_after_case_ready`. Never stops a run. Tests: `tests/test_stage_timing.py`. |
| `worker_counts.py` | How many workers each stage uses (A-98): CPU-heavy (sweep, media metadata, LevelDB index) and disk-heavy (Keyword Search, duplicates, header scan); automatic = physical cores − 1 / physical cores ≤ 12; `_apply_worker_processes` in `app_prefs.py` sets the module counts (`zip_reader.THREAD_WORKERS` is the disk count, read at call time). Header scan uses worker processes from 20,000 files (`header_scan.scan_job`); duplicate detection runs beside the later stages (`ProcessDialog._start_dedup_beside`). |
| `sqlite_recovery.py` | The one deleted/older-record carver for reports and the Database tab: per file once (freed pages, WAL frames, journal pages, overflow, free space; memo by page image), per table cheap attribution; methods checkpoint_deleted/older, wal_frame, journal, unfinished_write/delete, freeblock/page_gap, freed_page, overflow, header_signature, header_rebuilt, header_schema; shape/garbage checks; `describe()` labels and `damage()` (why a record is not whole); a record whose table is not certain must fit this table's own pattern and no other table's (`table_shapes`, `_other_tables_fitting`); `RECOVERY_VERSION`; the Database tab carves in one spawned worker process (`records_in_process`: a CPU-bound QThread starved the GUI of the GIL) and keeps results in `casecache.db` `recovered_records` (`cache_get`/`cache_put`, JSON not pickle, keyed by path+size+CRC and `RECOVERY_VERSION`); the embedded-media sweep encodes in its worker processes (`encode_many`) and the window only writes the blobs (`cache_put_encoded`): JSON-encoding in the window's process froze it; `ReportCarver` (the deleted reports' carver: `casecache.db` first, else the worker process, one carve per database per run, shared with the Database tab's cache); `locate_committed_row` (where a live row's committed bytes are, main or WAL: Record mode); `overflow_parts` (that row's overflow pages, main or WAL, for Record mode's Part chooser, B-08). Qt-free. Tests: `tests/test_sqlite_recovery.py`; scored on the SQLite Forensic Corpus (scratch harness). |
| `timeline.py` | Timeline events: the declared time columns of every artifact report (`timeline_fields`), built from `caseresults.db` into `casecache.db` (`timeline_events`, `timeline_sources`, `timeline_meta`; rebuilt when its `fingerprint` changes); `to_unix_seconds` is the one unit conversion, shared with report time columns. Each event has a `kind` (`KIND_BACKGROUND`: an Event value the report lists in `timeline_fields` `background_events`; `KIND_BURST` / `KIND_BURST_MEMBER`: `collapse_bursts` puts `BURST_MIN`+ files written in one folder in the same second under one row); `query`/`count` take `hidden` kinds and `kind_counts` says how many each holds. `file_events` adds every User Media file's own times (Created/Changed/Modified, never Accessed; the times one file shares are one event) and its EXIF/video taken time when that has an offset; proven copies (duplicate scan MD5) with the same time are one event; `script` is `FILES_SCRIPT` and `path` the file. Qt-free. Two more file sources: web cache media (`CACHE_SCRIPT`, the record's times) and one event per unpacked archive (`ARCHIVE_SCRIPT`, its own times; files inside contribute no file-system times); detailed mode (`DETAIL_SCRIPT`, off by default, per-case `case_settings` `timeline_detailed`, the Timeline's "Detailed" checkbox): every other real file under `scan_folders()` minus `scan_excludes()` (`_timeline_detail_paths`). Tests: `tests/test_timeline.py`, `tests/test_timeline_files.py`. |
| `timeline_viewer.py` | `TimelineViewerMixin`: the Timeline centre tab (index 4), its build worker, its query worker (`TimelineQueryWorker`: every list load, and the Source/App lists after a build, off the window thread), filters, the "Background events" and "Each file of a burst" boxes (hidden by default, each showing how many it holds back), Sources list, "Show activity around this time" (`_timeline_show_around`), "Go to" (`_timeline_go_to`), and the jump back to the report row. `_timeline_files_spec` gives the build the User Media list (the Media Browser's locations and types, minus the ignore list; seen files stay in), collected on the worker; a file event's double-click opens it in the File Browser. `_timeline_add_time_menu` is the right-click "🕒 Timeline" submenu (Go to / ±1 day per time) used by the File Browser, Media Browser, Keyword Search, report rows, the Database tab and the Timeline; file times come from the archive metadata (`_timeline_file_times`), never from displayed text. |
| `artifact_media.py` | `MediaThumbnailDelegate`/`WebpageThumbnailRenderer` for report `media_fields` columns. |
| `parser_versions.py` | Parser version tracking and changelog (update banner). |
| `report_columns_store.py` | Per-report column order (persisted) and visibility (session-only); `filled_columns_scan` (which columns have values, whole report and per chat). |
| `report_extras.py` | What opening a report needs beyond its rows, built when the report is made (`build_all`, called by `ArtifactRunnerWorker`) and kept in `casecache.db` `report_extras` under `chat_flags.report_stamp`: row count (row ids are 1..N, never read), filled columns per scope, distinct media paths, the Chat Groups index (report tree) and summary (`build_chat_groups`; bookmark counts added at display, `apply_bookmarks`). A report made before that gets them once on a background thread when opened (`_ReportExtrasWorker`). Qt-free. Tests: `tests/test_report_extras.py`. |
| `app_icons.py` | Each report's app icon in the Artifact Viewer tree, read from the phone for the apps that have a report only, each once per case (`ensure`, on a worker thread via `artifact_viewer._art_app_icons`): iOS from the app's own bundle (Info.plist's icon files; Apple's CgBI PNGs converted), Android from the launcher's `app_icons.db`; kept in `casecache.db` `app_icons` (`app_icons_meta` holds `ICONS_VERSION`). An app with no icon on the phone gets none (stored as a NULL row, not looked up again). `report_app_id`: a report's app from `app_bundle_id`, `data/data/<package>` or `app_group`. Qt-free. Tests: `tests/test_app_icons.py`. |
| `app_intelligence.py` | Per-app scoring for `list_apps`; `build_app_registry_lookup`/`flatten_row` for App Report. |
| `ccl_abx.py` | Vendored Android Binary XML decoder (with local fixes). |
| `ccl_leveldb.py` / `ccl_simplesnappy.py` | Vendored LevelDB reader and Snappy decompressor. |
| `ccl_chromium_indexeddb.py`, `ccl_blink_value_deserializer.py`, `ccl_v8_value_deserializer.py`, `ccl_chromium_indexeddb_structures.py` | Vendored IndexedDB decoder (pinned upstream commit). |
| `ccl_chromium_pickle.py` / `ccl_chromium_snss.py` / `chrome_page_state.py` / `chrome_tabs.py` | Chrome tab/session decode; `chrome_tabs.py` is original code. |
| `validation_store.py` / `parser_validation.py` | Per-parser schema/folder baseline snapshots, compared on demand. |
| `mcp_server.py` | Read-only MCP server over processed case data. |
| `mcp_control.py` | Embedded MCP server lifecycle (localhost, per-start bearer token). |
| `highlight_delegate.py` | Highlights the active search term in views. |
| `spreadsheet_import.py` | Qt-free CSV/XLSX reading and path/hash normalization for Import Bookmarks. |
| `import_bookmarks_dialog.py` | Import Bookmarks window and run: `ImportBookmarksDialog` (file, column mapping, presets) and `ImportBookmarksWorker` (matches each row to the archive, confirms by re-hashing, bookmarks). |

## ffs-explorer.py section map (no line numbers)

Line numbers drift; symbol names only go stale on a rename, which `grep`
catches. To find something:
```
grep -n "def the_symbol_name" ffs-explorer.py          # one symbol
grep -n "^class \|^def \|^    def " ffs-explorer.py     # whole file's structure
```

File order, top to bottom:
- Module-level helpers: device-info readers, photo-flag rules, column
  formatting; the table's filter proxy and delegates.
- Moved to `app/` (this file imports only the names it uses, plus one marked
  block of names the tests reach through it; other code imports from the
  module itself): `ZipMetadataWorker`
  (`zip_metadata_worker.py`), `FileTableModel` (`file_table_model.py`),
  `LazySelectionModel` (`lazy_selection_model.py`), `ExtractorWorker`
  (`extractor_worker.py`), prefs and worker
  counts (`app_prefs.py`), thread pools (`bg_pools.py`), header-scan helpers,
  `CaseSettingsDialog`, `PreferencesDialog`, `ProcessDialog` and its stage
  workers (`process_dialog.py`, `process_stage_workers.py`),
  `ExportProgressDialog`, `FilterSortPresetDialog`, Import Bookmarks, the
  skip-list / ignore-list windows (`media_list_dialogs.py`), the single-file
  embedded-media scan.
- `FastZipBrowser`: the main window. Everything else is a method on it:
  - `__init__`, tab switching (`_on_center_tab_changed`);
  - `_load_file_preview`, which routes a selection to the right mixin tab;
  - the window's parts are mixins in `app/`: the file table and Jump to
    menu (`file_view.py`, `FileViewMixin`), the folder tree
    (`folder_tree.py`, `FolderTreeMixin`), ticking and "Selected only"
    (`selection_ticks.py`, `SelectionTicksMixin`), the bookmark panel
    (`bookmark_panel.py`, `BookmarkPanelMixin`), case open
    (`start_loading` → `on_metadata_ready` → `_start_case_meta_load`:
    `case_open.py`, `CaseOpenMixin`);
  - more mixins moved out (steps 2j–2n): the preview panel
    (`file_preview.py`), opening Process Case (`process_launch.py`), the MCP
    toggle (`mcp_toggle.py`), what Process Case results do to the window
    (`process_results.py`), per-file actions (`file_actions.py`);
  - still here: recents and the banners, `closeEvent` (worker stop/retire
    lives on `WorkerLifecycleMixin` in `worker_lifecycle.py`).
- Module level again: Qt message handler, `__main__`.

## Config & resources

- `config/ffs_archives.json`: recent archives and device labels.
- `config/hardware_models.json`, `photo_flags.json`,
  `report_columns.json`, `parser_versions.json`, `parser_validation.json`,
  `embedded_media_skip_list_{android,ios}.json`, `user_media_ignore_list.json`,
  `scan_rules_{ios,android}.json`, `artifact_categories.json`,
  `epoch_formats.json` (examiner choices in `epoch_formats_user.json`). All follow one
  convention: in `config/` in dev, next to the executable in a frozen build,
  user-editable, cached by mtime+size.
- `user_media_ignore_list.json` and the presets file are checked into the
  repo deliberately: shared knowledge, not personal config.
- `artifacts/`: drop-in parser scripts. `resources/`: icons.

## Build / CI

- CI is `.github/workflows/build-windows-exe.yml` running
  `pyinstaller ffs_explorer.spec`; that spec is the one that matters.
  It builds only for a pushed `v*` tag (or a manual run), passing the tag as
  `FFS_VERSION`: the release zip is named with it
  (`ffs-explorer-windows-v0.50.21.zip`; the exe names stay fixed) and it
  ships as `_internal/version.txt` for the window title (`app/version.py`).
- `.github/workflows/checks.yml` runs on every push: the tests on Windows and
  macOS (`scripts/run_tests.py`, each file in its own process; the same
  command works locally), `ruff check .` (`ruff.toml`) and
  `scripts/check_claude_md.py`. A test may only fail if it is listed with
  its reason in `tests/known_failures.txt`.
- It must bundle `app/ccl_segb` (vendored) and the config seeds.
- Every `app/` module and everything an `artifacts/` script imports is
  added to `hiddenimports` from the source (`scripts/frozen_imports.py`):
  report scripts load at run time, so PyInstaller can't see their imports.
  Tests: `tests/test_frozen_imports.py`.
- Third-party licences ship in a `licenses` folder next to the exe
  (`scripts/collect_licenses.py --strict`, run by the workflow; the zip
  check requires it): runtime Python packages from `requirements.txt` and
  their dependencies, the Rust helper's crates (`cargo metadata`), the
  GPL/LGPL native libraries the wheels bundle, and every vendored file's
  notice, read from the file itself. Vendored code must keep its full
  licence notice in the file (and be listed in `VENDORED_GLOBS`); a credit
  for borrowed rules goes in `CREDITS`. Tests: `tests/test_collect_licenses.py`.
- New dependency or config file: read `ASSUMPTIONS.md` §16 (A-63) first
  (PyAV from source, the `excludes=` trap, `datas=` destinations).

## Keeping this map current (instruction to Claude)

After any change, update this file if the change invalidated it. Triggers:
- a file/module added, removed or renamed;
- responsibility moved between files;
- a case DB table added or changed;
- a new config file or frozen-exe location;
- a section-map symbol renamed, removed or moved.

Routine bugfixes need no update here; they belong in docstrings and commit
messages. A new fact or design decision goes in `ASSUMPTIONS.md`, by
agreement with the user (see the read-only rule above).

`scripts/check_claude_md.py` runs as a pre-commit hook. It auto-fixes
line-number drift in any `` `Symbol` (file.py:NNN) `` anchors and blocks the
commit if the module table is out of sync with `app/`.

## Human verification status (instruction to Claude)

`research/VERIFICATION_STATUS.md` in the ffs-notes repo tracks which parts of
this AI-written codebase a human has walked through and confirmed
(🔴 not reviewed / 🟡 changed since / 🟢 reviewed).
- **Before editing a file or `ffs-explorer.py` section listed as 🟢**, name
  the row and its date first, so the user can decide whether to re-review.
- A real functional change to a 🟢 row should drop it to 🟡.

## Issue log (instruction to Claude, on the Mac and the PC)

Open work is tracked as GitHub issues on `KlasScripts/ffs-notes`. Each title
starts with its id, for example "B-01 Opening a case hangs the window".
`ISSUES.md` in that repo is an inbox: Cursor adds new entries there, and they
are then turned into GitHub issues and deleted from the inbox. Use `gh`.
`ffs-notes/CLAUDE.md` has the conversion steps.

- **Start of a session on FFS-Explorer:** check the `ISSUES.md` inbox, for
  example with `gh api repos/KlasScripts/ffs-notes/contents/ISSUES.md --jq
  .content | base64 -d`. If entries are waiting under `## New`, tell Klas and
  offer to move them to GitHub issues. Read GitHub, not a local clone: Klas
  may add entries from Cursor on the phone, which pushes straight to GitHub,
  sometimes on its own branch or as a pull request
  (`gh pr list -R KlasScripts/ffs-notes`).
- **Before starting a task:** look for an open issue that covers it
  (`gh issue list -R KlasScripts/ffs-notes --search "<words>"`) and name it.
- **When the session fixes an issue:** say "We fixed B-xx (#N). Should I
  close it?" Close it only on a yes, with one line on what shipped and the
  commit or version.
- **When something comes up that will not be done now:** say "Shall I add
  this as an issue?" On a yes, create it with the next free id and raise the
  "Next free ids" line in `ISSUES.md`.
- **When an idea is rejected:** ask before closing its issue as not planned,
  with one line on why.
- Do not keep a second list of open work in this repo.

## Conventions (coding rules)

- **ui_path vs physical path:** `ui_path` is the display path; the physical
  zip name comes only via `FfsAdapter.resolve`. Never mix them.
- **Archive reading:** never read the main FFS archive with raw
  `zipfile.ZipFile(...)`/`.read(name)`. Use `zip_cd_cache.py` + `ZipEntry`,
  or `CachedZipView` for metadata-only reads.
- **Platform and paths:** never hand-roll an Android check
  (`FfsAdapter.is_android(folder_map)`) or a container list
  (`container_parents()`). Use `canonical_app_path()` for any path stored
  across cases (bundle id, never GUID).
- **File types:** one source for file type, `_header_type_overrides`. One
  description of header-scan tiers, `_HEADER_SCAN_TIER_TEXT`.
- **Workers:** create → connect → `_retire_worker` on replace;
  `_stop_all_workers` on close (`WorkerLifecycleMixin`). Never block the
  GUI thread; batch model updates. A background worker owns its own
  archive reader.
- **Read-only evidence:** viewers never write to the archive. Open an
  evidence SQLite file only via `open_db_readonly` (an `ATTACH` needs its
  own `mode=ro` URI). Carve WAL/SHM before any connect.
- **Timestamps:** always UTC and labelled (`"...UTC"` or `+00:00`), never a
  bare `"YYYY-MM-DD HH:MM:SS"`. Never use SQLite `'localtime'` or a bare
  `datetime.fromtimestamp(x)` (no `tz=`) for an evidence timestamp.
  Reports store raw values plus `timestamp_fields`. Tool-provenance times
  (when the examiner did something) are local with an explicit offset.
- **Tab state:** preserved per `_on_center_tab_changed`; the shared preview
  panel needs a per-tab resync (`ASSUMPTIONS.md` A-57).
- **A save that must succeed** goes inside `db_utils.must_save("what")`: an
  error becomes `ResultsNotSaved` and the stage fails with the reason. Never
  `except: pass` around a write; record "complete" or "scanned" only after
  the results are saved. Tests: `tests/test_failed_saves.py`.
- **Escalate, never silently truncate or discard:** say when a list is
  capped; label low-confidence items with the reason.
- **Validation:** check against ground truth, not the tool's own citations.
  Replaying an answer the tool produced proves nothing.
- **Parser honesty:** a parser's `description`/`warning` states real
  limitations plainly.
- **Qt UI and headless tests:** read `ASSUMPTIONS.md` §16 first.

## Optional ground-truth checkpoints

For release reviews and changes that can affect forensic results, use
[GROUND_TRUTH_CHECKPOINTS.md](GROUND_TRUTH_CHECKPOINTS.md) to compare against
independent expectations and a versioned prior run. Run these at milestones
or for affected evidence paths. Keep the outputs outside the repository and
reference the original evidence ZIPs in place.
