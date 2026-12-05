use chrono::SecondsFormat;
use macos_unifiedlogs::filesystem::{LogarchiveProvider, collect_tracev3_paths};
use macos_unifiedlogs::logarchive::{load_timesync_data, visit_logarchive_tracev3_files};
use regex::bytes::Regex;
use serde_json::{Value, json};
use std::error::Error;
use std::io::{self, BufWriter, Write};
use std::path::Path;
use std::thread;

const AIRDROP_PATTERN: &str = r"(?i-u:AirDrop ID|SharingDaemon State|Scanning mode|startSending|New incoming transfer|alertLog: idx:|Activating com\.apple\.sharing\.sharesheet)";

fn matches_airdrop(pattern: &Regex, message: &str) -> bool {
    // SQLite LIKE stops matching at the first embedded NUL.
    pattern.is_match(message.split_once('\0').map_or(message, |(head, _)| head).as_bytes())
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<_> = std::env::args_os().collect();
    if args.len() != 3 {
        return Err("usage: ffs-unified-log ARCHIVE WORKERS".into());
    }
    let archive = Path::new(&args[1]).canonicalize()?;
    let timesync = load_timesync_data(&LogarchiveProvider::new(&archive))?;
    let files = collect_tracev3_paths(&archive);
    let workers = args[2].to_string_lossy().parse::<usize>()?.min(files.len());
    if workers == 0 {
        return Err("at least one trace file and worker are required".into());
    }
    let pattern = Regex::new(AIRDROP_PATTERN)?;
    let mut files_by_size = files;
    files_by_size.sort_by_cached_key(|file| {
        std::cmp::Reverse(file.metadata().map(|metadata| metadata.len()).unwrap_or(0))
    });
    let mut batches = vec![Vec::new(); workers];
    for (index, file) in files_by_size.into_iter().enumerate() {
        batches[index % workers].push(file);
    }
    let mut stdout = BufWriter::new(io::stdout().lock());
    thread::scope(|scope| -> io::Result<()> {
        let jobs: Vec<_> = batches.iter().map(|files| {
            let archive = &archive;
            let pattern = &pattern;
            let timesync = &timesync;
            scope.spawn(move || -> io::Result<Vec<Value>> {
                let mut matches = Vec::new();
                // Each worker can resolve oversize payloads anywhere in the archive.
                visit_logarchive_tracev3_files(archive, files, |_, entry| {
                    let message = entry.message();
                    if matches_airdrop(pattern, &message) {
                        matches.push(json!({
                            "timestamp": timesync.contains_key(&entry.boot_uuid)
                                .then(|| entry.timestamp().to_rfc3339_opts(SecondsFormat::Nanos, true)),
                            "process": entry.process,
                            "pid": entry.pid,
                            "subsystem": entry.subsystem,
                            "category": entry.category,
                            "message": message.as_str(),
                            "evidence": entry.evidence.strip_prefix(archive).unwrap_or(entry.evidence.as_path()),
                        }));
                    }
                })?;
                Ok(matches)
            })
        }).collect();
        for job in jobs {
            for row in job.join().map_err(|_| io::Error::other("decoder worker panicked"))?? {
                serde_json::to_writer(&mut stdout, &row)?;
                writeln!(stdout)?;
            }
        }
        stdout.flush()
    })?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_legacy_like_before_nul_and_preserves_case_rules() {
        let pattern = Regex::new(AIRDROP_PATTERN).unwrap();
        assert!(matches_airdrop(&pattern, "aIrDrOp Id\0tail"));
        assert!(!matches_airdrop(&pattern, "prefix\0AirDrop ID"));
        assert!(!matches_airdrop(&pattern, "\0startSending"));
        assert!(!matches_airdrop(&pattern, "ſtartSending"));
    }
}
