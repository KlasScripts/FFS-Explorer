mod archive;
mod candidate;
mod json_rules;
mod predicate;
mod search;

use chrono::SecondsFormat;
use macos_unifiedlogs::cache::{StringCatalog, StringStorage};
use macos_unifiedlogs::log_entry::LogEntry;
use macos_unifiedlogs::logarchive::load_timesync_data;
use macos_unifiedlogs::timesync::TimestampResolver;
use macos_unifiedlogs::tracev3::{OversizeCache, visit_tracev3};
use regex::bytes::Regex;
use rusqlite::{Connection, ffi, params};
use serde_json::json;
use std::collections::{BTreeMap, HashSet};
use std::error::Error;
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::time::Duration;
use std::sync::mpsc::channel;
use std::thread;

const AIRDROP_PATTERN: &str = r"(?i-u:AirDrop ID|SharingDaemon State|Scanning mode|startSending|New incoming transfer|alertLog: idx:|Activating com\.apple\.sharing\.sharesheet)";

fn matches_airdrop(pattern: &Regex, message: &str) -> bool {
    // SQLite LIKE stops matching at the first embedded NUL.
    pattern.is_match(message.split_once('\0').map_or(message, |(head, _)| head).as_bytes())
}

type TraceRanges = BTreeMap<PathBuf, (i64, i64)>;

const IMPORTANT_QUERY: &str = concat!(
    "WITH logarchive(event_message, process_image_path, subsystem, category) ",
    "AS (VALUES (?1, ?2, ?3, ?4)) SELECT EXISTS (",
    include_str!("ileapp_important.sql"),
    ")"
);

// Each focused report reads its own label prefix from the shared scan's labels.
const SHARED_RULES: [&str; 3] = [
    include_str!("../rules/airdrop.json"),
    include_str!("../rules/app_launches.json"),
    include_str!("../rules/url_opens.json"),
];

/// Decode *files* (layout paths) of *archive* in order. Oversize payloads
/// and format strings are read from the whole archive. *done* is told each
/// file's size once it is decoded.
/// Decode the files *next* hands out (their index in *files*) until it gives
/// none, calling *done*(index, size) after each whole file.
fn visit_files(
    archive: &archive::Archive,
    files: &[String],
    mut next: impl FnMut() -> Option<usize>,
    mut done: impl FnMut(usize, u64),
    mut callback: impl for<'a, 'b> FnMut(LogEntry<'a, 'b>) -> std::ops::ControlFlow<()>,
) -> io::Result<()> {
    let resolver = TimestampResolver::new(load_timesync_data(archive)?);
    let storage = StringStorage::new(archive);
    let strings = StringCatalog::new(&storage);
    let oversize_cache = OversizeCache::with_provider(archive);
    while let Some(index) = next() {
        let file = &files[index];
        let data = archive.read(file)?;
        let size = data.len() as u64;
        if visit_tracev3(&data, &resolver, &strings, &oversize_cache,
                         Rc::new(PathBuf::from(file)), &mut callback).is_break() {
            return Ok(());
        }
        done(index, size);
    }
    Ok(())
}

/// Progress lines on stderr while the trace files are decoded, about four a
/// second: {"progress": {"files_done", "files_total", "bytes_done", "bytes_total"}}.
struct Progress {
    files_done: AtomicU64,
    bytes_done: AtomicU64,
    files_total: u64,
    bytes_total: u64,
    finished: AtomicBool,
}

impl Progress {
    fn report(&self) {
        eprintln!("{}", json!({"progress": {
            "files_done": self.files_done.load(Ordering::Relaxed), "files_total": self.files_total,
            "bytes_done": self.bytes_done.load(Ordering::Relaxed), "bytes_total": self.bytes_total,
        }}));
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = std::env::args_os().collect();
    if !(3..=7).contains(&args.len()) {
        return Err("usage: ffs-unified-log ARCHIVE WORKERS [airdrop|airdrop-exact|shared [RANGE_INDEX]|important|important-exact|json RULES|json-exact RULES|window START_MS END_MS [EXCLUDED_TRACES]|search TERM [exact]]".into());
    }
    let rule = args.get(3).and_then(|argument| argument.to_str()).unwrap_or("airdrop");
    let window = if rule == "window" && args.len() >= 6 {
        let start = args[4].to_string_lossy().parse::<i64>()?;
        let end = args[5].to_string_lossy().parse::<i64>()?;
        if start > end {
            return Err("Unified Log window start comes after its end".into());
        }
        Some(start..=end)
    } else {
        if (args.len() > 5 && rule != "search") || rule == "window" || (rule == "search" && args.len() > 6) {
            return Err("Unified Log window requires start and end UTC milliseconds".into());
        }
        None
    };
    let range_index = if rule == "shared" { args.get(4) } else { None };
    let uses_sql = matches!(rule, "shared" | "important" | "important-exact");
    let uses_candidate = matches!(rule, "shared" | "important");
    let rules = match (rule, args.get(4)) {
        ("airdrop", None) => Some(json_rules::Rules::compile(include_str!("../rules/airdrop.json"))?),
        ("shared", _) => Some(json_rules::Rules::compile_all(&SHARED_RULES)?),
        ("json" | "json-exact", Some(path)) => {
            Some(json_rules::Rules::compile(&std::fs::read_to_string(path)?)?)
        }
        ("window" | "search", _) => None,
        ("airdrop-exact" | "important" | "important-exact", None) => None,
        _ => return Err("unknown Unified Log mode or missing JSON rule file".into()),
    };
    if uses_candidate {
        // SAFETY: this runs in the helper at startup, before any connection or worker exists.
        // Allocation statistics are unused and their global lock serializes query workers.
        let status = unsafe { ffi::sqlite3_config(ffi::SQLITE_CONFIG_MEMSTATUS, 0_i32) };
        if status != ffi::SQLITE_OK {
            return Err(format!("SQLite memory configuration failed ({status})").into());
        }
    }
    let search = if rule == "search" {
        let term = args.get(4).and_then(|term| term.to_str()).filter(|term| !term.trim().is_empty())
            .ok_or("Unified Log search needs a non-empty UTF-8 term")?;
        let exact = match args.get(5).and_then(|flag| flag.to_str()) {
            None => false,
            Some("exact") => true,
            Some(_) => return Err("Unified Log search accepts only 'exact' after the term".into()),
        };
        Some((search::Search::new(term)?, exact))
    } else {
        None
    };
    let archive = archive::Archive::open(Path::new(&args[1]))?;
    let timesync = load_timesync_data(&archive)?;
    let mut files = archive.tracev3_paths();
    if let Some(exclusions) = args.get(6) {
        let excluded: HashSet<String> = serde_json::from_reader(std::fs::File::open(exclusions)?)?;
        files.retain(|file| !excluded.contains(file));
        if files.is_empty() {
            return Ok(());
        }
    }
    let requested_workers = args[2].to_string_lossy().parse::<usize>()?;
    let mut value_files: Option<HashSet<String>> = None;
    if let Some((term, exact)) = &search {
        let started = std::time::Instant::now();
        let total = files.len();
        let wording = !exact && term.in_wording(&archive, requested_workers);
        let mut linked = 0;
        if !exact && !wording {
            (files, linked) = term.prescan(&archive, &files, requested_workers);
        } else if wording {
            // Every file is decoded, but a message is built only where the file
            // holds the term as a value or the record's template contains it.
            let (hits, _) = term.prescan(&archive, &files, requested_workers);
            value_files = Some(hits.into_iter().collect());
        }
        eprintln!("{}", json!({"search": {
            "trace_files": total, "decoded_files": files.len(), "exact": exact, "oversize_linked_files": linked,
            "in_format_strings": wording, "prescan_ms": started.elapsed().as_millis() as u64,
        }}));
        if files.is_empty() {
            return Ok(());
        }
    }
    let workers = requested_workers.min(files.len());
    if workers == 0 {
        return Err("at least one trace file and worker are required".into());
    }
    let pattern = Regex::new(AIRDROP_PATTERN)?;
    let candidate = if uses_candidate {
        candidate::Candidate::compile(include_str!("ileapp_important.sql"))
    } else {
        None
    };
    // The query in Rust (predicate.rs) for shared and important;
    // important-exact keeps SQLite, the reference. FFS_UL_CHECK_PREDICATE=1
    // asks both on every record, keeps SQLite's answer and reports any
    // disagreement on stderr.
    let predicate = (uses_sql && rule != "important-exact")
        .then(|| predicate::Predicate::compile(include_str!("ileapp_important.sql")))
        .flatten();
    let check_predicate = predicate.is_some()
        && std::env::var_os("FFS_UL_CHECK_PREDICATE").is_some_and(|v| v == "1");
    let checked = AtomicU64::new(0);
    let disagreed = AtomicU64::new(0);
    let (checked, disagreed) = (&checked, &disagreed);
    // Files in path order, handed out one at a time from a shared queue (a
    // worker that finishes early takes the next file), and each file's rows
    // written out in that order: the output is the same for any worker count
    // (until 2026-12-19 fixed batches per worker set the order of rows with
    // the same timestamp, and the slowest batch set the time).
    let mut files = files;
    files.sort();
    let files = &files;
    let progress = Progress {
        files_done: AtomicU64::new(0),
        bytes_done: AtomicU64::new(0),
        files_total: files.len() as u64,
        bytes_total: files.iter().map(|file| archive.size(file)).sum(),
        finished: AtomicBool::new(false),
    };
    let progress = &progress;
    let queue = AtomicUsize::new(0);
    let queue = &queue;
    let stop = AtomicBool::new(false);
    let stop = &stop;
    // (file index, its rows) for each decoded file
    let (file_rows, finished_files) = channel::<(usize, Vec<serde_json::Value>)>();
    let mut stdout = BufWriter::new(io::stdout().lock());
    let ranges = thread::scope(|scope| -> io::Result<TraceRanges> {
        struct Finish<'a>(&'a Progress);
        impl Drop for Finish<'_> {
            fn drop(&mut self) {
                self.0.finished.store(true, Ordering::Relaxed);
            }
        }
        let _finish = Finish(progress);
        if search.is_some() {
            scope.spawn(move || {
                while !progress.finished.load(Ordering::Relaxed) {
                    progress.report();
                    thread::park_timeout(Duration::from_millis(250));
                }
            });
        }
        let jobs: Vec<_> = (0..workers).map(|_| {
            let file_rows = file_rows.clone();
            let archive = &archive;
            let pattern = &pattern;
            let timesync = &timesync;
            let candidate = &candidate;
            let predicate = &predicate;
            let rules = &rules;
            let window = &window;
            let search = &search;
            let value_files = &value_files;
            // Unbounded, so no worker waits for the files before its own
            // to be written out (a 128-row bound made a broad search on
            // CTF23 4x slower, 12 s to 48 s).
            scope.spawn(move || -> io::Result<TraceRanges> {
                let rows_of_file = std::cell::RefCell::new(Vec::new());
                let mut ranges = TraceRanges::new();
                let db = (uses_sql && (predicate.is_none() || check_predicate))
                    .then(Connection::open_in_memory)
                    .transpose().map_err(io::Error::other)?;
                let mut selection = db.as_ref().map(|db| db.prepare(IMPORTANT_QUERY))
                    .transpose().map_err(io::Error::other)?;
                let mut worker_error = None;
                // The entry's file, worked out once per file, not per entry:
                // strip_prefix and hashing a Path walk its components, and
                // did so for every entry (a fifth of a broad search's time).
                let mut file: Option<(Rc<PathBuf>, bool)> = None;
                // Each worker can resolve oversize payloads anywhere in the archive.
                let next = || {
                    if stop.load(Ordering::Relaxed) {
                        return None;
                    }
                    let index = queue.fetch_add(1, Ordering::Relaxed);
                    (index < files.len()).then_some(index)
                };
                let mut file_failed = false;
                let done = |index, size| {
                    progress.files_done.fetch_add(1, Ordering::Relaxed);
                    progress.bytes_done.fetch_add(size, Ordering::Relaxed);
                    let rows = rows_of_file.take();
                    if file_rows.send((index, rows)).is_err() {
                        file_failed = true;
                        stop.store(true, Ordering::Relaxed);
                    }
                };
                let visited = visit_files(archive, files, next, done, |entry| {
                    if file.as_ref().is_none_or(|(path, _)| !Rc::ptr_eq(path, &entry.evidence)) {
                        let has_values = value_files.as_ref().is_some_and(|values| {
                            entry.evidence.to_str().is_some_and(|path| values.contains(path))
                        });
                        file = Some((Rc::clone(&entry.evidence), has_values));
                    }
                    let (relative, has_values) = file.as_ref().expect("set above");
                    let (relative, has_values) = (relative.as_path(), *has_values);
                    let timestamp = ((window.is_some() || search.is_some() || range_index.is_some())
                        && timesync.contains_key(&entry.boot_uuid)).then(|| entry.timestamp());
                    if let Some(timestamp) = timestamp.filter(|_| range_index.is_some()) {
                        let stamp = timestamp.timestamp_millis();
                        if let Some(bounds) = ranges.get_mut(relative) {
                            bounds.0 = bounds.0.min(stamp);
                            bounds.1 = bounds.1.max(stamp);
                        } else {
                            ranges.insert(relative.to_path_buf(), (stamp, stamp));
                        }
                    }
                    let labels = rules.as_ref().map(|rules| rules.matches(&entry, rule == "json-exact"));
                    let selected_by_airdrop = labels.as_ref().is_some_and(|results| !results.is_empty());
                    let selected = if let Some(window) = window {
                        timestamp.is_some_and(|stamp| window.contains(&stamp.timestamp_millis()))
                    } else if let Some((term, _)) = search {
                        let build = value_files.is_none() || has_values
                            || entry.format_string.is_none_or(|template| term.message_matches(template));
                        build && term.message_matches(&entry.message())
                    } else if selected_by_airdrop {
                        true
                    } else if uses_sql || labels.is_none() {
                        let message = entry.message();
                        if candidate.as_ref().is_some_and(|gate| {
                            !gate.matches(&message, entry.process, entry.subsystem, entry.category)
                        }) {
                            return std::ops::ControlFlow::Continue(());
                        }
                        let fast = predicate.as_ref().map(|predicate| predicate.matches(
                            &message, entry.process, entry.subsystem, entry.category));
                        match (&mut selection, fast) {
                            (Some(query), fast) => match query.query_row(
                                params![message.as_str(), entry.process, entry.subsystem, entry.category],
                                |row| row.get::<_, bool>(0),
                            ) {
                                Ok(selected) => {
                                    if let Some(fast) = fast {
                                        checked.fetch_add(1, Ordering::Relaxed);
                                        if fast != selected {
                                            disagreed.fetch_add(1, Ordering::Relaxed);
                                            eprintln!("{}", json!({"predicate_disagrees": {
                                                "sqlite": selected, "message": message.as_str(),
                                                "process": entry.process, "subsystem": entry.subsystem,
                                                "category": entry.category}}));
                                        }
                                    }
                                    selected
                                }
                                Err(error) => {
                                    worker_error = Some(io::Error::other(error));
                                    return std::ops::ControlFlow::Break(());
                                }
                            },
                            (None, Some(fast)) => fast,
                            (None, None) => matches_airdrop(pattern, &message),
                        }
                    } else {
                        false
                    };
                    if selected {
                        let message = entry.message();
                        let mut row = json!({
                            "timestamp": timesync.contains_key(&entry.boot_uuid)
                                .then(|| entry.timestamp().to_rfc3339_opts(SecondsFormat::Nanos, true)),
                            "process": entry.process,
                            "pid": entry.pid,
                            "subsystem": entry.subsystem,
                            "category": entry.category,
                            "message": message.as_str(),
                            "evidence": relative,
                        });
                        if window.is_some() || search.is_some() {
                            row["event_type"] = json!(format!("{:?}", entry.event_type));
                            row["log_type"] = json!(format!("{:?}", entry.log_type));
                            row["timestamp_ms"] = json!(timestamp.map(|value| value.timestamp_millis()));
                        }
                        if let Some(labels) = labels {
                            let mut names = Vec::new();
                            let mut stages = Vec::new();
                            for result in labels {
                                if !names.contains(&result.label) {
                                    names.push(result.label);
                                }
                                if let Some(stage) = result.stage {
                                    if !stages.contains(&stage) {
                                        stages.push(stage);
                                    }
                                }
                            }
                            row["labels"] = json!(names);
                            row["stages"] = json!(stages);
                        }
                        rows_of_file.borrow_mut().push(row);
                    }
                    std::ops::ControlFlow::Continue(())
                });
                if visited.is_err() || worker_error.is_some() || file_failed {
                    // the others stop at their next file; the run fails below
                    stop.store(true, Ordering::Relaxed);
                }
                visited?;
                if let Some(error) = worker_error {
                    return Err(error);
                }
                if file_failed {
                    return Err(io::Error::new(io::ErrorKind::BrokenPipe, "result reader closed"));
                }
                Ok(ranges)
            })
        }).collect();
        drop(file_rows);
        // Each file's rows in file order, as soon as every file before it is in.
        let mut waiting = BTreeMap::new();
        let mut next_file = 0;
        let mut written = Ok(());
        for (index, rows) in finished_files {
            waiting.insert(index, rows);
            while let Some(rows) = waiting.remove(&next_file) {
                next_file += 1;
                if written.is_ok() {
                    written = rows.iter().try_for_each(|row| -> io::Result<()> {
                        serde_json::to_writer(&mut stdout, row)?;
                        writeln!(stdout)
                    });
                    if written.is_err() {
                        stop.store(true, Ordering::Relaxed);
                    }
                }
            }
        }
        let mut ranges = TraceRanges::new();
        let mut failure = None;
        for job in jobs {
            let worker_ranges = match job.join().map_err(|_| io::Error::other("decoder worker panicked"))
                .and_then(|result| result) {
                Ok(worker_ranges) => worker_ranges,
                Err(error) => {
                    failure.get_or_insert(error);
                    continue;
                }
            };
            for (trace, (first, last)) in worker_ranges {
                ranges.entry(trace).and_modify(|bounds| {
                    bounds.0 = bounds.0.min(first);
                    bounds.1 = bounds.1.max(last);
                }).or_insert((first, last));
            }
        }
        written?;
        if let Some(error) = failure {
            return Err(error);
        }
        if next_file != files.len() {
            return Err(io::Error::other(format!(
                "decoded {next_file} of {} trace files", files.len())));
        }
        stdout.flush()?;
        Ok(ranges)
    })?;
    if search.is_some() {
        progress.report();
    }
    if check_predicate {
        eprintln!("{}", json!({"predicate_check": {
            "records": checked.load(Ordering::Relaxed),
            "disagreements": disagreed.load(Ordering::Relaxed)}}));
    }
    if let Some(path) = range_index {
        serde_json::to_writer(std::fs::File::create(path)?, &ranges)?;
    }
    if let Some(rules) = &rules {
        rules.report_template_coverage();
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn important_rules_check_both_message_and_metadata() {
        let candidate = candidate::Candidate::compile(include_str!("ileapp_important.sql"))
            .expect("the pinned predicate must support the candidate filter");
        let db = Connection::open_in_memory().unwrap();
        let mut stmt = db.prepare(IMPORTANT_QUERY).unwrap();
        for (message, process, subsystem, category, expected) in [
            ("Take screenshot", "", "", "", true),
            ("Unrelated message", "", "", "", false),
            ("Unrelated message", "", "com.apple.sharing", "AirDrop", true),
            ("Unrelated message", "", "different.subsystem", "AirDrop", false),
        ] {
            let actual = stmt.query_row(params![message, process, subsystem, category],
                                        |row| row.get::<_, bool>(0)).unwrap();
            assert_eq!(actual, expected);
            assert!(!actual || candidate.matches(message, Some(process), Some(subsystem), Some(category)));
        }
    }

    #[test]
    fn candidate_falls_back_for_unknown_sql() {
        assert!(candidate::Candidate::compile("SELECT * FROM logarchive WHERE NOT category = 'call'").is_none());
        assert!(candidate::Candidate::compile("SELECT * FROM logarchive WHERE event_message LIKE '%'").is_none());
    }

    #[test]
    fn matches_legacy_like_before_nul_and_preserves_case_rules() {
        let pattern = Regex::new(AIRDROP_PATTERN).unwrap();
        assert!(matches_airdrop(&pattern, "aIrDrOp Id\0tail"));
        assert!(!matches_airdrop(&pattern, "prefix\0AirDrop ID"));
        assert!(!matches_airdrop(&pattern, "\0startSending"));
        assert!(!matches_airdrop(&pattern, "ſtartSending"));
    }
}
