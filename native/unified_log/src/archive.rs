//! Where the log files come from: a staged folder, or the case's ZIP read in
//! place (no copy). A ZIP archive is described by a manifest the app writes:
//!
//! ```json
//! {"zip": "/path/EXTRACTION_FFS.zip",
//!  "files": [["Persist/0000000000000001.tracev3", header_offset, compress_size, file_size, method, crc32], ...]}
//! ```
//!
//! Each path is the file's place in the log layout (`Persist/…tracev3`,
//! `timesync/…`, `0A/…` UUIDText, `dsc/…`). The entry's data offset is read
//! from its own local header; stored (0) and deflated (8) entries are read,
//! and the size and CRC-32 of every file read are checked.

use flate2::read::DeflateDecoder;
use macos_unifiedlogs::chunks::{ChunkPreamble, ChunkTag, PREAMBLE_SIZE};
use macos_unifiedlogs::header::{RAW_HEADER_CHUNK_SIZE, RawHeaderChunk};
use macos_unifiedlogs::traits::{FileProvider, SourceFile};
use std::collections::{BTreeMap, HashMap};
use std::fs::File;
use std::io::{self, Error, ErrorKind, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use uuid::Uuid;

const TRACE_DIRS: [&str; 4] = ["HighVolume", "Persist", "Signpost", "Special"];
const LIVE_DATA: &str = "logdata.LiveData.tracev3";

#[derive(Clone, Debug)]
enum Backing {
    Loose(PathBuf),
    Zipped { header_offset: u64, compress_size: u64, size: u64, method: u16, crc: u32 },
}

pub struct Archive {
    zip: Option<PathBuf>,
    files: BTreeMap<String, Backing>,
    uuidtext: HashMap<Uuid, String>,
    dsc: HashMap<Uuid, String>,
    tracev3: Vec<String>,
}

fn is_hex(text: &str) -> bool {
    !text.is_empty() && text.chars().all(|c| c.is_ascii_hexdigit())
}

pub fn is_tracev3(path: &str) -> bool {
    match path.split_once('/') {
        None => path == LIVE_DATA,
        Some((folder, name)) => TRACE_DIRS.contains(&folder) && !name.contains('/') && name.ends_with(".tracev3"),
    }
}

impl Archive {
    /// A staged folder, or a `.json` manifest for a ZIP read in place.
    pub fn open(path: &Path) -> io::Result<Self> {
        if path.is_dir() {
            Ok(Self::from_folder(path))
        } else {
            Self::from_manifest(path)
        }
    }

    fn from_folder(root: &Path) -> Self {
        let mut files = BTreeMap::new();
        let mut add = |relative: String, path: PathBuf| {
            files.insert(relative, Backing::Loose(path));
        };
        let live = root.join(LIVE_DATA);
        if live.is_file() {
            add(LIVE_DATA.to_string(), live);
        }
        for folder in std::fs::read_dir(root).into_iter().flatten().flatten() {
            let name = folder.file_name().to_string_lossy().into_owned();
            let path = folder.path();
            if !path.is_dir() {
                continue;
            }
            for file in std::fs::read_dir(&path).into_iter().flatten().flatten() {
                if file.path().is_file() {
                    add(format!("{name}/{}", file.file_name().to_string_lossy()), file.path());
                }
            }
        }
        Self::index(None, files)
    }

    fn from_manifest(path: &Path) -> io::Result<Self> {
        let manifest: serde_json::Value = serde_json::from_reader(File::open(path)?)?;
        let bad = |what: &str| Error::new(ErrorKind::InvalidData, format!("log manifest: {what}"));
        let zip = PathBuf::from(manifest["zip"].as_str().ok_or_else(|| bad("no zip path"))?);
        let mut files = BTreeMap::new();
        for item in manifest["files"].as_array().ok_or_else(|| bad("no files"))? {
            let row = item.as_array().filter(|row| row.len() == 6).ok_or_else(|| bad("bad file row"))?;
            let number = |i: usize| row[i].as_u64().ok_or_else(|| bad("bad number"));
            let relative = row[0].as_str().ok_or_else(|| bad("bad path"))?.to_string();
            files.insert(relative, Backing::Zipped {
                header_offset: number(1)?,
                compress_size: number(2)?,
                size: number(3)?,
                method: u16::try_from(number(4)?).map_err(|_| bad("bad method"))?,
                crc: u32::try_from(number(5)?).map_err(|_| bad("bad crc"))?,
            });
        }
        Ok(Self::index(Some(zip), files))
    }

    fn index(zip: Option<PathBuf>, files: BTreeMap<String, Backing>) -> Self {
        let mut uuidtext = HashMap::new();
        let mut dsc = HashMap::new();
        for relative in files.keys() {
            let Some((folder, name)) = relative.split_once('/') else { continue };
            if name.contains('/') {
                continue;
            }
            if folder == "dsc" && name.len() == 32 && is_hex(name) {
                if let Ok(uuid) = Uuid::parse_str(name) {
                    dsc.insert(uuid, relative.clone());
                }
            } else if folder.len() == 2 && is_hex(folder) && name.len() == 30 && is_hex(name) {
                if let Ok(uuid) = Uuid::parse_str(&format!("{folder}{name}")) {
                    uuidtext.insert(uuid, relative.clone());
                }
            }
        }
        let mut archive = Self { zip, files, uuidtext, dsc, tracev3: Vec::new() };
        archive.tracev3 = archive.ordered_tracev3();
        archive
    }

    /// The library's order: by each file's header start time (unreadable
    /// headers last, in folder then name order), LiveData at the very end.
    fn ordered_tracev3(&self) -> Vec<String> {
        let mut paths: Vec<String> = TRACE_DIRS.iter()
            .flat_map(|folder| self.files.keys().filter(move |path| {
                path.split_once('/').is_some_and(|(f, _)| f == *folder) && is_tracev3(path)
            }))
            .cloned()
            .collect();
        paths.sort_by_cached_key(|path| self.sort_key(path).unwrap_or((u64::MAX, u64::MAX)));
        if self.files.contains_key(LIVE_DATA) {
            paths.push(LIVE_DATA.to_string());
        }
        paths
    }

    fn sort_key(&self, path: &str) -> Option<(u64, u64)> {
        let buffer = self.read_prefix(path, PREAMBLE_SIZE + RAW_HEADER_CHUNK_SIZE).ok()?;
        let (body, preamble) = ChunkPreamble::parse(&buffer).ok()?;
        if preamble.tag != ChunkTag::Header {
            return None;
        }
        let (_, header) = RawHeaderChunk::parse(body).ok()?;
        Some((header.unknown_time, header.continous_time))
    }

    /// Trace files in decoding order, as layout paths.
    pub fn tracev3_paths(&self) -> Vec<String> {
        self.tracev3.clone()
    }

    /// The format-string files (UUIDText and dsc).
    pub fn support_paths(&self) -> Vec<String> {
        self.uuidtext.values().chain(self.dsc.values()).cloned().collect()
    }

    pub fn size(&self, path: &str) -> u64 {
        match self.files.get(path) {
            Some(Backing::Loose(file)) => file.metadata().map(|m| m.len()).unwrap_or(0),
            Some(Backing::Zipped { size, .. }) => *size,
            None => 0,
        }
    }

    fn zip_reader(&self, header_offset: u64, compress_size: u64) -> io::Result<io::Take<File>> {
        let zip = self.zip.as_ref().ok_or_else(|| Error::other("no zip"))?;
        let mut file = File::open(zip)?;
        file.seek(SeekFrom::Start(header_offset))?;
        let mut header = [0u8; 30];
        file.read_exact(&mut header)?;
        if header[..4] != *b"PK\x03\x04" {
            return Err(Error::new(ErrorKind::InvalidData, format!("no ZIP local header at {header_offset}")));
        }
        if u16::from_le_bytes([header[6], header[7]]) & 1 != 0 {
            return Err(Error::new(ErrorKind::InvalidData, "encrypted ZIP entry"));
        }
        let name = u64::from(u16::from_le_bytes([header[26], header[27]]));
        let extra = u64::from(u16::from_le_bytes([header[28], header[29]]));
        file.seek(SeekFrom::Start(header_offset + 30 + name + extra))?;
        Ok(file.take(compress_size))
    }

    /// The first *limit* bytes of a file (fewer if it is shorter).
    fn read_prefix(&self, path: &str, limit: usize) -> io::Result<Vec<u8>> {
        let mut out = Vec::with_capacity(limit);
        match self.files.get(path) {
            Some(Backing::Loose(file)) => { File::open(file)?.take(limit as u64).read_to_end(&mut out)?; }
            Some(Backing::Zipped { header_offset, compress_size, method, .. }) => {
                let raw = self.zip_reader(*header_offset, *compress_size)?;
                match method {
                    0 => { raw.take(limit as u64).read_to_end(&mut out)?; }
                    8 => { DeflateDecoder::new(raw).take(limit as u64).read_to_end(&mut out)?; }
                    _ => return Err(Error::new(ErrorKind::Unsupported, format!("ZIP method {method}"))),
                }
            }
            None => return Err(Error::from(ErrorKind::NotFound)),
        }
        Ok(out)
    }

    /// The whole file. A zipped file's size and CRC-32 are checked.
    pub fn read(&self, path: &str) -> io::Result<Vec<u8>> {
        match self.files.get(path) {
            Some(Backing::Loose(file)) => std::fs::read(file),
            Some(Backing::Zipped { header_offset, compress_size, size, method, crc }) => {
                let raw = self.zip_reader(*header_offset, *compress_size)?;
                let capacity = usize::try_from(*size).map_err(Error::other)?;
                let mut out = Vec::with_capacity(capacity);
                match method {
                    0 => { raw.take(*size).read_to_end(&mut out)?; }
                    8 => { DeflateDecoder::new(raw).take(size + 1).read_to_end(&mut out)?; }
                    _ => return Err(Error::new(ErrorKind::Unsupported, format!("ZIP method {method}"))),
                }
                if out.len() as u64 != *size || crc32fast::hash(&out) != *crc {
                    return Err(Error::new(ErrorKind::InvalidData, format!("{path}: size or CRC does not match the ZIP")));
                }
                Ok(out)
            }
            None => Err(Error::from(ErrorKind::NotFound)),
        }
    }
}

pub struct ArchiveFile<'a> {
    archive: &'a Archive,
    path: String,
}

impl SourceFile for ArchiveFile<'_> {
    fn read(&self) -> io::Result<Vec<u8>> {
        self.archive.read(&self.path)
    }
    fn source_path(&self) -> &str {
        &self.path
    }
}

fn sorted(uuids: impl Iterator<Item = Uuid>) -> std::vec::IntoIter<Uuid> {
    let mut uuids: Vec<Uuid> = uuids.collect();
    uuids.sort();
    uuids.into_iter()
}

impl FileProvider for Archive {
    fn tracev3_files(&self) -> impl Iterator<Item = impl SourceFile> {
        self.tracev3.iter().map(|path| ArchiveFile { archive: self, path: path.clone() })
    }
    fn timesync_files(&self) -> impl Iterator<Item = impl SourceFile> {
        self.files.keys()
            .filter(|path| path.split_once('/').is_some_and(|(folder, name)| {
                folder == "timesync" && !name.contains('/') && name.ends_with(".timesync")
            }))
            .map(|path| ArchiveFile { archive: self, path: path.clone() })
    }
    fn read_uuidtext(&self, uuid: &Uuid) -> io::Result<Vec<u8>> {
        self.uuidtext.get(uuid).map_or(Err(Error::from(ErrorKind::NotFound)), |path| self.read(path))
    }
    fn read_dsc(&self, uuid: &Uuid) -> io::Result<Vec<u8>> {
        self.dsc.get(uuid).map_or(Err(Error::from(ErrorKind::NotFound)), |path| self.read(path))
    }
    fn uuidtext_uuids(&self) -> impl Iterator<Item = Uuid> {
        sorted(self.uuidtext.keys().copied())
    }
    fn dsc_uuids(&self) -> impl Iterator<Item = Uuid> {
        sorted(self.dsc.keys().copied())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::Compression;
    use flate2::write::DeflateEncoder;
    use std::io::Write;

    /// A ZIP local header + data; returns the header's offset.
    fn add_entry(zip: &mut Vec<u8>, name: &str, data: &[u8], method: u16) -> (u64, u64) {
        let stored = if method == 8 {
            let mut encoder = DeflateEncoder::new(Vec::new(), Compression::default());
            encoder.write_all(data).unwrap();
            encoder.finish().unwrap()
        } else {
            data.to_vec()
        };
        let offset = zip.len() as u64;
        zip.extend_from_slice(b"PK\x03\x04");
        zip.extend_from_slice(&[20, 0, 0, 0]);
        zip.extend_from_slice(&method.to_le_bytes());
        zip.extend_from_slice(&[0; 16]);          // time, date, crc, sizes (taken from the manifest)
        zip.extend_from_slice(&(name.len() as u16).to_le_bytes());
        zip.extend_from_slice(&3u16.to_le_bytes());
        zip.extend_from_slice(name.as_bytes());
        zip.extend_from_slice(b"xyz");             // local extra field, not the central one
        zip.extend_from_slice(&stored);
        (offset, stored.len() as u64)
    }

    #[test]
    fn reads_stored_and_deflated_entries_in_place_and_checks_them() {
        let folder = std::env::temp_dir().join(format!("ffs-ul-archive-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let text: Vec<u8> = (0..5000u32).flat_map(|i| i.to_le_bytes()).collect();
        let dsc = b"dsc strings".to_vec();
        let mut zip = b"junk before".to_vec();
        let (a, a_size) = add_entry(&mut zip, "x/Persist/1.tracev3", &text, 8);
        let (b, b_size) = add_entry(&mut zip, "x/uuidtext/dsc/0123", &dsc, 0);
        let zip_path = folder.join("e.zip");
        std::fs::write(&zip_path, &zip).unwrap();
        let uuid = "0123456789ABCDEF0123456789ABCDEF";
        let manifest = |crc: u32| serde_json::json!({"zip": zip_path, "files": [
            ["Persist/1.tracev3", a, a_size, text.len(), 8, crc32fast::hash(&text)],
            [format!("dsc/{uuid}"), b, b_size, dsc.len(), 0, crc],
        ]});
        let path = folder.join("m.json");
        std::fs::write(&path, manifest(crc32fast::hash(&dsc)).to_string()).unwrap();
        let archive = Archive::open(&path).unwrap();
        assert_eq!(archive.read("Persist/1.tracev3").unwrap(), text);
        assert_eq!(archive.read_dsc(&Uuid::parse_str(uuid).unwrap()).unwrap(), dsc);
        assert_eq!(archive.tracev3_paths(), vec!["Persist/1.tracev3".to_string()]);
        assert_eq!(archive.read_prefix("Persist/1.tracev3", 10).unwrap(), text[..10]);
        assert_eq!(archive.size("Persist/1.tracev3"), text.len() as u64);
        // a wrong CRC is an error, never wrong bytes
        std::fs::write(&path, manifest(1).to_string()).unwrap();
        assert!(Archive::open(&path).unwrap().read(&format!("dsc/{uuid}")).is_err());
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn layout_paths() {
        assert!(is_tracev3("Persist/0000000000000001.tracev3"));
        assert!(is_tracev3("logdata.LiveData.tracev3"));
        assert!(!is_tracev3("Other/1.tracev3") && !is_tracev3("Persist/a/1.tracev3"));
    }
}
