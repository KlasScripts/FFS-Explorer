# FFS Explorer — what runs, and when

Every stage the app runs, by where it happens. Each one says what it does.
The archive itself is never changed: everything is read from the zip in
place, and results go in the case folder (`casecache.db` can be rebuilt;
`caseresults.db` holds the examiner's work and is never deleted by the
app). Nothing here waits on the window: long work runs in the background
(ASSUMPTIONS.md A-101), and the window shows progress.

## 1. Starting the app

| Stage | What it does |
|---|---|
| Startup log | Writes a startup and error log (Tools ▸ Open Log Folder), from before anything heavy loads. |
| Freeze logger | Watches the window; any stop over 0.5 s is logged with what was running. |
| Parser list | Loads every parser script once, in the background, so the report tree and Run Artifact Parsers have them ready. Loaded again only when a script file changes. |
| Background threads | Starts the app's background worker threads now, so a case open never waits for one to start. |

## 2. Opening a case (first open)

The first open of an archive reads it once and saves what it learns, so
later opens are quick.

| Stage | What it does |
|---|---|
| Case folder | Chooses or creates the case folder for this archive. |
| Central directory copy (`.zcd`) | Copies the zip's file directory into the case folder, so the archive opens fast even from a network share. |
| Same archive check | On a reopen: checks the zip at this path is the one the case was made from (by content, not name). Refuses to open if not. |
| Archive index (`.ffsidx`) | Builds a compact index of every entry in the zip (names, offsets, sizes, times), in a separate process. Names are read as A-80 says (UTF-8, backslashes kept). |
| Repeated paths | Gives a file stored twice in the zip a "[capture 1 of 2]" name, so both copies are kept (A-72). |
| Metadata parse | In a separate process: works out the format (Cellebrite or GrayKey, iOS or Android), reads each file's times, sizes and attributes, maps app container GUIDs to bundle ids (container plists, LaunchServices), builds the folder tree and folder sizes. |
| File table (`.ffsfiles`) | Saves the file list and folder contents as one mapped file in the case folder, with each folder's position, so it is read in place, not loaded. Marks every file under a User Media location, so the User Media list never walks the case. |
| Folder file counts | Counts how many files each folder holds (the Files column), saved beside the folder sizes. |
| Header-scan counts | Counts how many files each header-scan tier would read, for Process Case and the header-scan banner. |
| Empty folders, LevelDB folders | Notes which entries are empty folders and which folders are LevelDB/IndexedDB, once. |
| Snapshot | Saves all of the above, so a reopen only reads it. |
| Parse failure | A parse that fails on the archive's data stops with the error. Only a failure of the parse process itself is tried again in the app. |

## 3. Opening a case (every open)

| Stage | What it does |
|---|---|
| Snapshot load | Reads the saved snapshot and maps the file table and index. |
| Older case names | Once, for a case made by an older version: updates stored paths to the current name rule (A-80). |
| Unpacked archives | Adds archives unpacked by Process Case back into the tree and file list, each as a folder of its files. Re-records any whose records were lost in a cache rebuild. |
| LevelDB folders | Re-adds LevelDB/IndexedDB folders decoded in an earlier session as browsable records. |
| Embedded media | Adds media found inside databases, plists and web cache records under their container, as children. |
| Time columns | Works out which time columns this archive has (Created, Changed, Modified, Accessed only when present). |
| File types and case results | In the background: the header-scan types, EXIF/video metadata, duplicate groups, report attachment links, the Photos.sqlite index and the time zone settings. |
| Folder file counts | Reads the counts saved at the first open (a case made before they were saved is counted once, in the background). |
| Folder list | Every folder path, saved, so ticking a large branch is instant. |
| Archive reader | Prepares the zip reader for viewing and exporting files. |
| Folder tree | Shown once the jobs it uses are done (types, empty folders, file counts, folder list, archive reader); filled in slices. The rest finish after. |
| User Media list | In the background: every picture and video in the user-media locations (read from the file table's marks), minus the ignore list and files marked seen. Fills the "User Media (N)" count. |
| Device information | Reads the device's name, model, OS version and similar, and labels the case. Shows a banner when the OS version is newer or older than the evidence locations were checked against. |
| iOS System Check | In a separate process, once per case: signs of jailbreaking or sideloading, and how much of the system partition the extraction holds. Shown at open only when signs are found. |
| Process Case | On a new case, opens Process Case (below) once everything above is done. Nothing runs until you press Run. |

## 4. Process Case

Run from Process Case. They run in this order; the integrity check and the
duplicate detection run beside the others. Each stage can be ticked or
unticked and run again later. All of them but LevelDB indexing (whose
decoding already runs in worker processes) run in a process of their own,
started when you press Run and ended when the run ends, so the window
stays responsive; if that process cannot start they run in the window's
process as before, and a stage whose process ends mid-run is reported as
not finished.

A stage whose results can't be saved (a full disk) stops with the reason and is
not recorded as complete; the other stages go on. Run it again once the cause
is fixed.

| Stage | What it does |
|---|---|
| Check data integrity | Computes the SHA-256 of the zip and compares it with the value recorded at capture (Cellebrite `.ufd`, GrayKey `.pdf` report, next to the zip). A mismatch means the data changed since acquisition. |
| Index LevelDB/IndexedDB folders | Decodes every LevelDB/IndexedDB folder not yet covered (Chrome/WebKit local storage, app caches) so Keyword Search finds records inside them. |
| Header scan | Reads the first bytes of files to find their real type, whatever the extension says. Tier 1: unknown-extension files in app/user-accessible areas. Tier 2: every file in those areas. Tier 3: every file in the user partition. Off: types by extension only. |
| Unpack archives | Finds zip and gzip files in app containers, iCloud/Files, Mail and SMS, and unpacks each into the case folder so search, parsers and media stages see their files. App developer content (Lottie animations, Android libraries) is left packed and listed. An archive that would unpack to over 20 GB, over 1000 times its size, or fill the drive is not unpacked and is listed as failed. |
| Embedded media | Finds pictures and videos inside SQLite BLOB cells and plist data, live and recovered (freed pages, free blocks, WAL history), and opens browser web cache records (Chrome and other Chromium apps) to show the cached picture or video with its source URL. Scope: app/user-accessible areas or the whole user partition. Can skip databases on the known-noise list. A file it could not, or not fully, scan is counted at the end and listed with the reason under Not Fully Scanned…. Runs after unpacking, so databases inside archives are included. |
| Media metadata | Reads EXIF from photos and container metadata from videos (taken time, camera, GPS, duration, size, software) for every picture, graphic and video in scope, including unpacked and embedded ones. Shown as "(EXIF)" columns. Every text field is also kept for Keyword Search. |
| Duplicate detection | Groups files by size and CRC32 across the whole archive, then confirms each group by MD5. Files proven identical by a shared inode, or by GrayKey's recorded SHA-256, need no read. By default only groups with a picture or video are confirmed; the rest show as possible duplicates. Shown as Duplicate Count and MD5 columns. |
| Stage timing | When the performance log is on (Preferences ▸ Performance, on by default): each stage's time, cores and disk use, appended to `stage_timing.tsv` in the case folder. |

## 5. Artifact parsers (Tools ▸ Run Artifact Parsers)

Selecting AirDrop also selects **Unified Logs — Selected Records** when the archive contains Unified Logs. The parent runs first and stores the shared selection in the case database. AirDrop reads its matching records from that database and combines them in one report with Photos and Biome observations.

**Several reports at once.** The reports run on worker processes, one per core but one (the CPU-heavy worker setting, Preferences ▸ Performance), longest first by each report's last run time. A report always runs in the same worker as its deleted-records reports, the report it needs, and any report sharing work with it (Chrome Cache Media and Pages parse the cache once). Each worker writes a report to a temporary file in the case folder; the app copies that table into `caseresults.db` as each report finishes, so only the app writes the case database, and the log lists each report with how long it took. The Unified Log reports start first, because they take longest by far, and the other reports run beside them. A run of one report runs it in the app's own process.

For each report chosen:

| Stage | What it does |
|---|---|
| Find the app | Locates the app's container (bundle id or package name) and the files the parser declares. |
| Extract | Copies those files from the zip into the case folder, each database with its `-wal`/`-journal` beside it, declared or not. Evidence databases are opened read-only, in the committed view (WAL applied). |
| Run | Runs the parser script; it returns the report's rows. |
| Deleted records | For a report that declares deleted tables: the deleted and older records of those tables, each as its own report (one carve per database). |
| Cache page check | For cache page reports: each rebuilt page is loaded once as a preview and once as an offline replay; a page blank in both is left out. Done by the app's window (web views), so a worker sends these reports' rows back to the app. |
| Save | Writes the rows to `caseresults.db` (from a worker's temporary file, in one step), with the parser's version and a run log entry holding when the report started and finished. |
| Attachment links | Records which files the report's rows point to, for the File Browser's Linked Report column. |
| Report extras | Saves what opening the report needs: row count, which columns have values, media paths, and the Chat Groups index. |

## 6. Using the case

**Unified Log context on the Timeline.** A timestamp on an iOS file, report or Timeline row can open a Unified Log window spanning two minutes and thirty seconds on each side. The decoder reads the acquired logs on demand, in place in the archive (only a sysdiagnose capture is unpacked first), and interleaves dated records with file and artifact events. Red boundary rows mark the limits of the displayed log window. The case database retains selected report records and observed trace time ranges. The loaded window stays in memory while Timeline filters change. The selected time, loaded and matching log counts, and matching file and artifact count remain visible. Choose Unified Log as the source for a log-only view. Remove the window to release it, or confirm replacement when requesting a different time.


| Stage | What it does |
|---|---|
| File Browser listing | A folder's (or the ticked selection's) files are listed in slices; rows are built as they are drawn. Sort and filter run in the background over the whole list. |
| Selection | Ticks, half ticks and the "Selected Only" tree are worked out from the folders holding ticked files, not each file. The Selected Only branch is planned in the background and only what is shown open is built. |
| Media Browser list | The list for the view (duplicates hidden, seen files hidden, the Pictures/Videos/Graphics filter and its sort) is made in the background; the grid shows a page at a time. |
| Thumbnails | Read, decoded and shrunk in separate processes (pictures, HEIC, JPEG 2000, video first frames), kept in `casecache.db`. The next page is prepared while you view this one. |
| App icons | Each app that has a report gets its icon in the report tree, read from the phone (iOS: the app's own bundle; Android: the launcher's icon cache). Only those apps are looked up, in the background the first time the tree shows them, and kept in `casecache.db` (an app with no icon on the phone is noted, not looked up again). |
| Report view | Rows are read from the database a page at a time as they are shown. Sort and filter run in the background. The version banner says when a newer parser version exists or the last run failed. |
| Red flags | For chat reports: ranks chats by keyword lists and patterns (several categories in one session, request then media, media-heavy chats, unexplained deletions), in a separate process, kept until the report or keyword lists change. |
| Database tab | Opens a database's committed view; shows the WAL difference and recovered (deleted/older) records, carved in a separate process and kept per database. |
| Format viewers | Hex, plist, SQLite, SEGB, JSON, XML, LevelDB/IndexedDB, Android binary XML, raw protobuf: each decoded on view, read-only. |
| Timeline | Built in the background from every report's declared time columns, the User Media files' own times, web cache media and unpacked archives (detailed mode: every other file too). Rebuilt only when something it uses changed; queries run in the background. |
| Keyword Search | Searches file contents in separate processes (the term as typed, inside base64, phone-number forms, and accent and encoding forms), unpacked archives, the LevelDB index and media metadata text; or file and folder names only. Results are saved per case. |
| Import Bookmarks | Reads a CSV/XLSX of paths or hashes and bookmarks the matching files. |
| Export | Copies the chosen files out of the archive to a folder you pick. |

## 7. Closing

| Stage | What it does |
|---|---|
| Close | The window disappears first, then background work is stopped and the logs are written. |
