//! Message search: a byte pre-scan of decompressed trace blocks, then the full
//! decoder only on trace files that may hold the term.
//!
//! A record is returned when its decoded message contains the term (Unicode
//! case-insensitive; ' ’ ‘ treated as one character). The pre-scan looks for
//! the forms a value can be stored in: UTF-8, UTF-16 (both byte orders, as in
//! binary plists), and a GUID's 16 raw bytes. A term that also occurs in the
//! format strings (uuidtext, dsc) may be fixed message wording, so then every
//! trace file is decoded. A term that spans fixed wording and a value can be
//! missed by the pre-scan; `exact` decodes every file.
//!
//! A long value is stored in an oversize record, which the log line points to
//! by (data_ref, first_proc_id, second_proc_id), possibly from another trace
//! file. When the term is found in an oversize record, every file holding a
//! log line that points to that record is decoded too (boot UUID not compared:
//! a superset).

use macos_unifiedlogs::chunk::{ChunksReader, TopChunk};
use macos_unifiedlogs::chunks::ChunkTag;
use macos_unifiedlogs::chunks::firehose::RawFirehose;
use macos_unifiedlogs::chunks::firehose::body::RawFirehoseBody;
use macos_unifiedlogs::chunks::oversize::RawOversize;
use std::collections::HashSet;
use regex::Regex;
use regex::bytes::Regex as BytesRegex;
use std::path::{Path, PathBuf};
use std::thread;

const APOSTROPHES: [char; 3] = ['\'', '\u{2019}', '\u{2018}'];

pub struct Search {
    message: Regex,
    raw: BytesRegex,
    wording: BytesRegex,
}

fn char_variants(c: char) -> Vec<char> {
    if APOSTROPHES.contains(&c) {
        return APOSTROPHES.to_vec();
    }
    let mut out = vec![c];
    for v in c.to_lowercase().chain(c.to_uppercase()) {
        if !out.contains(&v) {
            out.push(v);
        }
    }
    out
}

fn text_pattern(term: &str) -> String {
    let mut pattern = String::from("(?i)");
    for c in term.chars() {
        if APOSTROPHES.contains(&c) {
            pattern.push_str("['\u{2019}\u{2018}]");
        } else {
            pattern.push_str(&regex::escape(&c.to_string()));
        }
    }
    pattern
}

fn byte_alternatives(options: &[Vec<u8>]) -> String {
    let mut parts: Vec<String> = options.iter()
        .map(|bytes| bytes.iter().map(|b| format!("\\x{b:02X}")).collect())
        .collect();
    parts.sort();
    parts.dedup();
    if parts.len() == 1 { parts.remove(0) } else { format!("(?:{})", parts.join("|")) }
}

fn utf16_pattern(term: &str, little_endian: bool) -> String {
    let mut pattern = String::from("(?s-u:");
    for c in term.chars() {
        let options: Vec<Vec<u8>> = char_variants(c).into_iter().map(|v| {
            let mut units = [0u16; 2];
            v.encode_utf16(&mut units).iter().flat_map(|unit| {
                if little_endian { unit.to_le_bytes() } else { unit.to_be_bytes() }
            }).collect()
        }).collect();
        pattern.push_str(&byte_alternatives(&options));
    }
    pattern.push(')');
    pattern
}

/// A GUID typed as 32 hex digits, with or without dashes and braces.
fn guid_bytes(term: &str) -> Option<Vec<u8>> {
    let hex: String = term.trim().trim_matches(|c| c == '{' || c == '}')
        .chars().filter(|&c| c != '-').collect();
    if hex.len() != 32 || !hex.chars().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    (0..16).map(|i| u8::from_str_radix(&hex[i * 2..i * 2 + 2], 16).ok()).collect()
}

impl Search {
    pub fn new(term: &str) -> Result<Self, regex::Error> {
        let term = term.trim();
        let mut text = text_pattern(term);
        if let Some(bytes) = guid_bytes(term) {
            // A GUID is shown dashed in messages however it was typed.
            let hex: String = bytes.iter().map(|b| format!("{b:02X}")).collect();
            let dashed = format!("{}-{}-{}-{}-{}", &hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..]);
            text = format!("(?i)(?:{}|{}|{})", &text[4..], regex::escape(&dashed), hex);
        }
        let mut raw = vec![format!("(?:{text})"), utf16_pattern(term, true), utf16_pattern(term, false)];
        if let Some(bytes) = guid_bytes(term) {
            raw.push(format!("(?s-u:{})", byte_alternatives(&[bytes])));
        }
        Ok(Self {
            message: Regex::new(&text)?,
            raw: BytesRegex::new(&raw.join("|"))?,
            wording: BytesRegex::new(&text)?,
        })
    }

    pub fn message_matches(&self, message: &str) -> bool {
        self.message.is_match(message)
    }

    /// Whether a log line or dump in the file holds the term (true), and the
    /// keys of oversize records holding it.
    pub fn scan_file(&self, data: &[u8]) -> (bool, Vec<OversizeKey>) {
        let mut oversize = Vec::new();
        let mut hit = false;
        for chunk in ChunksReader::new(data) {
            let Ok(TopChunk::Chunkset(mut reader)) = chunk else { continue };
            while let Some(record) = reader.next() {
                let Ok(record) = record else { break };
                if !self.raw.is_match(record.data) {
                    continue;
                }
                // Keep scanning a file with a hit: a later oversize record in it
                // may be what a line in another file points to.
                if record.preamble.tag != ChunkTag::Oversize {
                    hit = true;
                    continue;
                }
                match RawOversize::parse(record.data) {
                    Ok((_, o)) => oversize.push((o.data_ref_index, o.first_proc_id, o.second_proc_id)),
                    Err(_) => hit = true,
                }
            }
        }
        (hit, oversize)
    }

    /// True when the term occurs in a format-string file (uuidtext or dsc).
    pub fn in_wording(&self, archive: &Path, workers: usize) -> bool {
        let mut files = Vec::new();
        let Ok(entries) = std::fs::read_dir(archive) else { return true };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            let is_uuidtext = name.len() == 2 && name.chars().all(|c| c.is_ascii_hexdigit());
            if (is_uuidtext || name == "dsc") && entry.path().is_dir() {
                if let Ok(inner) = std::fs::read_dir(entry.path()) {
                    files.extend(inner.flatten().map(|f| f.path()).filter(|p| p.is_file()));
                }
            }
        }
        self.any_file(&files, workers, |data| self.wording.is_match(data))
    }

    /// The trace files that may hold the term, scanned on *workers* threads,
    /// and how many were added because they point to a matching oversize record.
    pub fn prescan(&self, files: &[PathBuf], workers: usize) -> (Vec<PathBuf>, usize) {
        let results = parallel(files, workers, |file| match std::fs::read(file) {
            Ok(data) => self.scan_file(&data),
            Err(_) => (true, Vec::new()),
        });
        let mut hits = HashSet::new();
        let mut keys = HashSet::new();
        for (file, (hit, oversize)) in files.iter().zip(results) {
            if hit || !oversize.is_empty() {
                hits.insert(file.clone());
            }
            keys.extend(oversize);
        }
        let mut linked = 0;
        if !keys.is_empty() {
            let rest: Vec<PathBuf> = files.iter().filter(|f| !hits.contains(*f)).cloned().collect();
            let refs = parallel(&rest, workers, |file| {
                std::fs::read(file).map_or(true, |data| points_to(&data, &keys))
            });
            for (file, yes) in rest.into_iter().zip(refs) {
                if yes {
                    hits.insert(file);
                    linked += 1;
                }
            }
        }
        let mut hits: Vec<PathBuf> = hits.into_iter().collect();
        hits.sort();
        (hits, linked)
    }

    fn any_file(&self, files: &[PathBuf], workers: usize, test: impl Fn(&[u8]) -> bool + Sync) -> bool {
        let workers = workers.max(1).min(files.len().max(1));
        let test = &test;
        thread::scope(|scope| {
            let jobs: Vec<_> = (0..workers).map(|worker| {
                scope.spawn(move || {
                    files.iter().skip(worker).step_by(workers)
                        .any(|file| std::fs::read(file).map_or(false, |data| test(&data)))
                })
            }).collect();
            jobs.into_iter().any(|job| job.join().unwrap_or(true))
        })
    }
}

pub type OversizeKey = (u32, u64, u32);

/// True when a log line in the trace file points to one of the oversize *keys*.
fn points_to(data: &[u8], keys: &HashSet<OversizeKey>) -> bool {
    for chunk in ChunksReader::new(data) {
        let Ok(TopChunk::Chunkset(mut reader)) = chunk else { continue };
        while let Some(record) = reader.next() {
            let Ok(record) = record else { break };
            if record.preamble.tag != ChunkTag::Firehose {
                continue;
            }
            let Ok((_, firehose)) = RawFirehose::parse(record.data) else { return true };
            for entry in firehose.entries() {
                let data_ref = match entry.parse_body() {
                    Ok(RawFirehoseBody::NonActivity(body)) => body.data_ref,
                    Ok(RawFirehoseBody::Signpost(body)) => body.data_ref,
                    _ => None,
                };
                if data_ref.is_some_and(|r| keys.contains(&(r, firehose.first_proc_id, firehose.second_proc_id))) {
                    return true;
                }
            }
        }
    }
    false
}

/// *test* applied to each file on *workers* threads, results in file order.
fn parallel<T: Send>(files: &[PathBuf], workers: usize, test: impl Fn(&PathBuf) -> T + Sync) -> Vec<T> {
    let workers = workers.max(1).min(files.len().max(1));
    let test = &test;
    let mut out: Vec<Option<T>> = (0..files.len()).map(|_| None).collect();
    thread::scope(|scope| {
        let jobs: Vec<_> = (0..workers).map(|worker| {
            scope.spawn(move || {
                files.iter().enumerate().skip(worker).step_by(workers)
                    .map(|(i, file)| (i, test(file))).collect::<Vec<_>>()
            })
        }).collect();
        for job in jobs {
            for (i, value) in job.join().expect("pre-scan worker panicked") {
                out[i] = Some(value);
            }
        }
    });
    out.into_iter().map(|value| value.expect("every file scanned")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn message_match_ignores_case_and_apostrophe_form() {
        let search = Search::new("bob's iphone").unwrap();
        assert!(search.message_matches("Sending to Bob\u{2019}s iPhone now"));
        assert!(search.message_matches("BOB'S IPHONE"));
        assert!(!search.message_matches("Bobs iPhone"));
    }

    #[test]
    fn raw_forms_cover_utf8_utf16_and_guid_bytes() {
        let search = Search::new("Bob\u{2019}s").unwrap();
        assert!(search.raw.is_match("x bob's y".as_bytes()));
        let le: Vec<u8> = "BOB\u{2019}S".encode_utf16().flat_map(u16::to_le_bytes).collect();
        let be: Vec<u8> = "bob\u{2019}s".encode_utf16().flat_map(u16::to_be_bytes).collect();
        assert!(search.raw.is_match(&le) && search.raw.is_match(&be));

        let guid = Search::new("fa6707ba-893b-4770-88c9-205d95e2a62d").unwrap();
        let bytes = [0xFA, 0x67, 0x07, 0xBA, 0x89, 0x3B, 0x47, 0x70, 0x88, 0xC9, 0x20, 0x5D, 0x95, 0xE2, 0xA6, 0x2D];
        assert!(guid.raw.is_match(&[&[0u8, 1][..], &bytes[..], &[2][..]].concat()));
        assert!(guid.message_matches("asset FA6707BA-893B-4770-88C9-205D95E2A62D deleted"));
        assert!(guid_bytes("not a guid").is_none());
        let bare = Search::new("{fa6707ba893b477088c9205d95e2a62d}").unwrap();
        assert!(bare.message_matches("asset FA6707BA-893B-4770-88C9-205D95E2A62D deleted"));
        assert!(bare.message_matches("id=fa6707ba893b477088c9205d95e2a62d"));
    }

    #[test]
    fn special_characters_are_literal() {
        let search = Search::new("a.b*(c)").unwrap();
        assert!(search.message_matches("x a.b*(c) y"));
        assert!(!search.message_matches("aXb*(c)"));
    }
}
