"""Make a small copy of a full file system zip for testing: what the app
reads as user data stays, app programs, the system and most media go.

    venv/bin/python scripts/reduce_image.py IMAGE.zip                (shows the saving only)
    venv/bin/python scripts/reduce_image.py IMAGE.zip --out DIR --test-data "Josh Hickman iOS 17"
                                                  (writes DIR/IMAGE_REDUCED_TEST_IMAGE.zip)

FOR TEST IMAGES (GROUND TRUTH DATA) ONLY, NEVER FOR A CASE: most of the
phone's files are left out. So:
  - the image itself is only read, never changed, and the copy can't be
    written into its folder or over another file
  - writing needs --test-data, saying which test image this is, and the
    sentence it asks for typed in full (--confirm gives it in a script)
  - the copy says what it is in its name and in the zip itself, and the app
    shows that in red whenever it is opened (app/reduced_image.py)
  - this script is not part of the released app
It does not replace a test on the full image either: speed, very large
folders and "was any file missed" need that one.

What is removed, by the first rule that fits:
  system      the iOS system partition and every folder the app itself
              leaves out as holding no user data (config/scan_rules_*.json,
              each with its reason): app installs, Apple's downloads, ...
              Small files that name the device or an app stay (KEEP_NAMES).
  program     program code anywhere else (.apk, .so, .dex, ...)
  media       pictures, video and sound beyond the first few of each folder
              (--pictures, --videos, --sounds); known by their first bytes
              when the name does not say. A video or sound of a kept
              picture's name (a Live Photo) is the one kept.
  logs        Unified Log files (.tracev3) but the newest --logs of each folder
  unknown     files of 64 KB and more with no content known here (map tiles,
              encrypted caches, compiled rules), and text in cache folders,
              but the first --others of each folder
  large       any other file over --large MB that is not a database
Databases with their -wal and -journal files, Biome streams (SEGB), plists,
archives, text and every small file stay.

The format stays: a GrayKey image gives a GrayKey one, a Cellebrite image a
Cellebrite one. A kept file is copied as it is stored, with everything the
zip holds about it: dates, GrayKey's extra fields (owner, inode, extended
attributes, hashes) in both places it stores them and its trailer after the
data. Cellebrite's metadata.msgpack is kept whole; the app ignores what it
says of files that are not there. Then every CRC is checked, and the app's
own reader must give the same metadata for every kept file (--no-check
leaves both out). Beside the copy, a .json of the
same name says what the source was, the settings, and every file removed and why."""
import argparse
import json
import os
import struct
import sys
import zipfile
import zlib
from bisect import bisect_right
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'app'))

from reduced_image import MARK, is_reduced

KEEP_NAMES = frozenset((
    'info.plist', 'itunesmetadata.plist', 'bundlemetadata.plist', 'systemversion.plist',
    '.com.apple.mobile_container_manager.metadata.plist', 'build.prop', 'default.prop',
    'localtime'))            # the phone's time zone, in a folder the app else leaves out
PICTURES = frozenset('jpg jpeg png heic heif gif webp bmp tif tiff dng avif ktx cr2 nef'.split())
VIDEOS = frozenset('mp4 mov m4v 3gp 3g2 avi mkv webm mts mpg mpeg'.split())
SOUNDS = frozenset('mp3 m4a aac wav caf amr ogg opus flac aiff aif m4r m4b m4p'.split())
PROGRAMS = frozenset('apk apks xapk so dex odex vdex oat art jar dylib car metallib'.split())
DATABASES = frozenset('db sqlite sqlite3 sqlitedb storedata realm wal shm journal ldb log '
                      'edb sst'.split())
EOCD, EOCD64, LOC64 = b'PK\x05\x06', b'PK\x06\x06', b'PK\x06\x07'
CONFIRM = 'this is test data, not a case'
SMALL_UNKNOWN = 64 * 1024        # below this a file without a known name is just kept


class Entry:
    """One central-directory record, kept as its raw bytes."""
    __slots__ = ('name', 'raw', 'offset', 'offset_at', 'csize', 'size', 'crc', 'method', 'flags',
                 'start')           # where the directory begins, after the last file


def read_directory(f) -> list:
    """Every entry of the zip, in its own order."""
    f.seek(0, 2)
    end = f.tell()
    f.seek(max(0, end - 66_000))
    tail = f.read()
    at = tail.rfind(EOCD)
    if at < 0:
        raise SystemExit('not a zip, or not a complete one (no end record)')
    count, size, start = struct.unpack('<HII', tail[at + 10:at + 20])
    if (count == 0xFFFF or 0xFFFFFFFF in (size, start)) and tail[at - 20:at - 16] == LOC64:
        f.seek(struct.unpack('<Q', tail[at - 12:at - 4])[0])
        rec = f.read(56)
        if rec[:4] != EOCD64:
            raise SystemExit('the zip64 end record is not where the zip says')
        count, size, start = struct.unpack('<QQQ', rec[32:56])
    f.seek(start)
    raw, pos, entries = f.read(size), 0, []
    while raw[pos:pos + 4] == b'PK\x01\x02':
        e = Entry()
        e.start = start
        (e.flags, e.method) = struct.unpack('<HH', raw[pos + 8:pos + 12])
        e.crc, e.csize, e.size, n, x, c = struct.unpack('<IIIHHH', raw[pos + 16:pos + 34])
        e.offset, e.offset_at = struct.unpack('<I', raw[pos + 42:pos + 46])[0], None
        whole = 46 + n + x + c
        e.raw = raw[pos:pos + whole]
        name = e.raw[46:46 + n]
        e.name = name.decode('utf-8' if e.flags & 0x800 else 'cp437', 'replace')
        _read_zip64(e, 46 + n, x)
        entries.append(e)
        pos += whole
    if len(entries) != count:
        raise SystemExit(f'the zip says {count:,} entries, {len(entries):,} could be read')
    return entries


def _read_zip64(e: Entry, at: int, length: int) -> None:
    """Sizes and offset too big for their own fields, from the zip64 extra
    field; notes where the offset stands so it can be changed there."""
    end = at + length
    while at + 4 <= end:
        kind, size = struct.unpack('<HH', e.raw[at:at + 4])
        at += 4
        if kind == 1:
            for field in ('size', 'csize', 'offset'):
                if getattr(e, field) == 0xFFFFFFFF:
                    setattr(e, field, struct.unpack('<Q', e.raw[at:at + 8])[0])
                    if field == 'offset':
                        e.offset_at = at
                    at += 8
            return
        at += size


def data_start(f, e: Entry) -> int:
    f.seek(e.offset)
    head = f.read(30)
    if head[:4] != b'PK\x03\x04':
        raise SystemExit(f'no file header where the zip says for {e.name!r}')
    n, x = struct.unpack('<HH', head[26:30])
    return e.offset + 30 + n + x


def first_bytes(f, e: Entry, n: int = 64) -> bytes:
    f.seek(data_start(f, e))
    data = f.read(min(e.csize, 4096))
    if e.method == 8:
        try:
            return zlib.decompressobj(-15).decompress(data, n)
        except zlib.error:
            return b''
    return data[:n] if e.method == 0 else b''


def kind_of(f, e: Entry, name: str) -> str:
    """'picture', 'video', 'sound', 'program', 'database' or ''."""
    ext = name.rpartition('.')[2] if '.' in name else ''
    for kind, exts in (('picture', PICTURES), ('video', VIDEOS), ('sound', SOUNDS),
                       ('program', PROGRAMS)):
        if ext in exts:
            return kind
    if ext in DATABASES or name.endswith(('-wal', '-shm', '-journal')):
        return 'database'
    if e.size < SMALL_UNKNOWN:
        return ''
    b = first_bytes(f, e)
    if b.startswith((b'SQLite format 3\0', b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83')):
        return 'database'
    if b.startswith((b'\xff\xd8\xff', b'\x89PNG', b'GIF8', b'BM')) or b[8:12] == b'WEBP':
        return 'picture'
    if b[4:8] == b'ftyp':
        brand = b[8:12]
        return ('picture' if brand in (b'heic', b'heix', b'mif1', b'avif') else
                'sound' if brand.startswith(b'M4A') else 'video')
    if b.startswith(b'\x1aE\xdf\xa3'):
        return 'video'
    if b.startswith((b'ID3', b'OggS', b'fLaC', b'caff', b'#!AMR')) or b[8:12] == b'WAVE':
        return 'sound'
    if b.startswith((b'\x7fELF', b'dex\n', b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')):
        return 'program'
    if (b.startswith((b'bplist', b'\x1f\x8b', b'PK', b'<?xml', b'%PDF')) or b'SEGB' in b
            or 'biome' in e.name.lower()):
        return 'known'
    if b and all(32 <= c < 127 or c in (9, 10, 13) for c in b):
        return 'text'
    return 'unknown'


def choose(f, entries: list, path: str, args) -> list:
    """The reason each entry is removed, '' for one that stays."""
    import scan_rules
    from adapters.ffs import FfsAdapter
    names = frozenset(e.name for e in entries)
    with zipfile.ZipFile(path) as z:
        adapter = FfsAdapter.detect(z, names)
    ui = [adapter.ui_path_from_physical(e.name) for e in entries]
    android = any((p or '').startswith(('data/data/', 'data/system/')) for p in ui)
    platform = 'android' if android else 'ios'
    print(f'{os.path.basename(path)}: {platform}, {adapter.format}, {len(entries):,} entries')
    if not any(p and p.startswith(('data/data/', 'mobile/', 'private/var/mobile/')) for p in ui):
        raise SystemExit('no user data folder recognised: the app would not read this zip')
    excluded = tuple(adapter.prefix_shortcut(p) if not android else p
                     for p in scan_rules.exclude_prefixes(platform))
    excluded += tuple(p.strip('/') + '/' for p in args.drop)
    reasons, media = [''] * len(entries), defaultdict(list)
    logs, others = defaultdict(list), defaultdict(list)
    for i, (e, p) in enumerate(zip(entries, ui)):
        if e.name.endswith('/') or not e.size:
            continue
        low = (p or e.name).lower()
        name = low.rpartition('/')[2]
        if ((p and (p + '/').startswith(excluded))
                or (not android and adapter.is_ios_system_entry(e.name))):
            if name not in KEEP_NAMES:
                reasons[i] = 'system'
            continue
        if p is None:                       # the extraction's own files
            continue
        if name.endswith('.tracev3'):
            logs[low.rpartition('/')[0]].append(i)
            continue
        kind = kind_of(f, e, name)
        if kind == 'program':
            reasons[i] = 'program'
        elif kind in ('picture', 'video', 'sound'):
            media[(low.rpartition('/')[0], kind)].append(i)
        elif kind != 'database' and e.size > args.large * 1_000_000:
            reasons[i] = 'large'
        elif kind == 'unknown' or (kind == 'text' and ('/caches/' in low or '/cache/' in low)):
            others[low.rpartition('/')[0]].append(i)
    for found in others.values():
        for i in sorted(found, key=lambda i: entries[i].name)[args.others:]:
            reasons[i] = 'unknown'
    for found in logs.values():             # named by a rising number
        found.sort(key=lambda i: entries[i].name.lower(), reverse=True)
        for i in found[args.logs:]:
            reasons[i] = 'logs'
    stems = set()
    for (folder, kind), found in sorted(media.items(), key=lambda m: m[0][1]):   # pictures first
        limit = {'picture': args.pictures, 'video': args.videos, 'sound': args.sounds}[kind]
        cap = args.large * 1_000_000

        def rank(i):
            stem = entries[i].name.lower().rpartition('.')[0]
            big = entries[i].size > cap
            return (big, entries[i].size if big else 0, stem not in stems, len(stem), stem)
        found.sort(key=rank)
        stems.update(entries[i].name.lower().rpartition('.')[0] for i in found[:limit])
        for i in found[limit:]:
            reasons[i] = 'media'
    return reasons


def write_reduced(f, entries: list, keep: list, out: str) -> None:
    """The kept entries' own bytes one after another, then their directory
    records with only the position changed."""
    ends = sorted({e.offset for e in entries} | {entries[0].start})
    with open(out + '.part', 'wb') as w:
        records = []
        for e in sorted(keep, key=lambda e: e.offset):
            # Everything up to the next file's header: GrayKey repeats its
            # hashes after the data, past what the zip format puts there.
            at, end = w.tell(), ends[bisect_right(ends, e.offset)]
            f.seek(e.offset)
            left = end - e.offset
            while left:
                b = f.read(min(left, 1 << 22))
                if not b:
                    raise SystemExit(f'the zip ends inside {e.name!r}')
                w.write(b)
                left -= len(b)
            raw = bytearray(e.raw)
            if e.offset_at is None:         # it only ever gets smaller
                raw[42:46] = struct.pack('<I', at)
            else:
                raw[e.offset_at:e.offset_at + 8] = struct.pack('<Q', at)
            records.append((e, raw))
        start = w.tell()
        order = {id(e): n for n, e in enumerate(keep)}
        for _e, raw in sorted(records, key=lambda r: order[id(r[0])]):
            w.write(raw)
        size, n = w.tell() - start, len(keep)
        if n >= 0xFFFF or start + size >= 0xFFFFFFFF:
            at = w.tell()
            w.write(EOCD64 + struct.pack('<QHHIIQQQQ', 44, 45, 45, 0, 0, n, n, size, start))
            w.write(LOC64 + struct.pack('<IQI', 0, at, 1))
        w.write(EOCD + struct.pack('<HHHHIIH', 0, 0, min(n, 0xFFFF), min(n, 0xFFFF),
                                   min(size, 0xFFFFFFFF), min(start, 0xFFFFFFFF),
                                   len(MARK)) + MARK)
    os.replace(out + '.part', out)


def metadata_differences(image: str, reduced: str) -> tuple:
    """(files compared, [paths]): the app's own reader on both zips. The
    copy must be the same format, and each of its files must have the same
    times, owner, inode, extended attributes and hashes as in the image."""
    from adapters.ffs import FfsAdapter
    loaded, layouts = [], []
    for path in (image, reduced):
        with zipfile.ZipFile(path) as z:
            adapter = FfsAdapter.detect(z)
            layouts.append((adapter.format, adapter.user_prefix, adapter.sys_prefix))
            loaded.append(adapter.load_metadata(path, z))
            # Cellebrite's own list names the removed files too: only the
            # files that are in the copy count
            here = {adapter.ui_path_from_physical(n) for n in z.namelist()}
    if layouts[0] != layouts[1]:
        raise SystemExit(f'the format changed: {layouts[0]} is now {layouts[1]}')
    full, small = loaded
    ours = [p for p in small if p in here]
    return len(ours), [p for p in ours if full.get(p) != small[p]]


def gb(n: float) -> str:
    return f'{n / 1e9:8.2f} GB'


def show(entries: list, reasons: list) -> None:
    count, size = Counter(reasons), Counter()
    for e, why in zip(entries, reasons):
        size[why] += e.csize
    total = sum(size.values())
    print(f'  {"now":<22}{len(entries):>9,} files {gb(total)}')
    for why in ('system', 'program', 'media', 'logs', 'unknown', 'large'):
        print(f'  {"- " + why:<22}{count[why]:>9,} files {gb(size[why])}')
    print(f'  {"= reduced":<22}{count[""]:>9,} files {gb(size[""])}   '
          f'{100 - 100 * size[""] / max(total, 1):.0f} % smaller')


def check_allowed(args) -> None:
    """Stops unless the person has said, in words, that this is test data."""
    if not (args.test_data or '').strip():
        raise SystemExit('NOT WRITTEN. This leaves out most of the phone, so it is for test images '
                         'only, never for a case.\nSay which test image it is: --test-data "NAME"')
    if is_reduced(args.image):
        raise SystemExit('NOT WRITTEN. This is a reduced copy already; use the full image.')
    here = os.path.dirname(os.path.realpath(args.image))
    if os.path.realpath(args.out) == here:
        raise SystemExit('NOT WRITTEN. --out must be another folder than the image is in, so the '
                         'two are never mixed up.')
    said = args.confirm
    if said is None:
        print(f'{args.image}\nwill be copied WITHOUT most of its files. Never do this for a case.\n'
              f'To go on, type:  {CONFIRM}')
        try:
            said = input('> ')
        except EOFError:
            said = ''
    if said.strip().lower() != CONFIRM:
        raise SystemExit('NOT WRITTEN: the sentence was not typed.')


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('image')
    ap.add_argument('--out', help='folder for the reduced copy; without it nothing is written')
    ap.add_argument('--test-data', metavar='NAME', help='which public or own test image this is')
    ap.add_argument('--confirm', metavar='SENTENCE', help=argparse.SUPPRESS)
    ap.add_argument('--pictures', type=int, default=5, help='kept per folder (5)')
    ap.add_argument('--videos', type=int, default=1, help='kept per folder (1)')
    ap.add_argument('--sounds', type=int, default=2, help='kept per folder (2)')
    ap.add_argument('--logs', type=int, default=5, help='Unified Log files kept per folder (5)')
    ap.add_argument('--others', type=int, default=5,
                    help='files of unknown content kept per folder (5)')
    ap.add_argument('--large', type=float, default=50, help='MB (50)')
    ap.add_argument('--drop', action='append', default=[], metavar='FOLDER',
                    help='one more folder to leave out, as the File Browser shows it')
    ap.add_argument('--list', type=int, default=0, metavar='N', help='show the N largest kept files')
    ap.add_argument('--no-check', action='store_true')
    args = ap.parse_args()
    if args.out:
        check_allowed(args)
    with open(args.image, 'rb') as f:
        entries = read_directory(f)
        reasons = choose(f, entries, args.image, args)
        show(entries, reasons)
        keep = [e for e, why in zip(entries, reasons) if not why]
        for e in sorted(keep, key=lambda e: -e.csize)[:args.list]:
            print(f'    {e.csize / 1e6:9.1f} MB  {e.name}')
        if not args.out:
            return 0
        os.makedirs(args.out, exist_ok=True)
        base = os.path.join(args.out, os.path.splitext(os.path.basename(args.image))[0] + '_REDUCED_TEST_IMAGE')
        if os.path.exists(base + '.zip'):
            raise SystemExit(f'{base}.zip exists')
        write_reduced(f, entries, keep, base + '.zip')
    if not args.no_check:
        with zipfile.ZipFile(base + '.zip') as z:
            bad = z.testzip()
        if bad:
            raise SystemExit(f'{bad!r} does not match its CRC (in the source too?)')
        compared, differ = metadata_differences(args.image, base + '.zip')
        print(f'  checked: every CRC, and the metadata of {compared:,} files and folders '
              f'({len(differ)} differ)')
        if differ:
            raise SystemExit('metadata differs, first: ' + ', '.join(differ[:5]))
    with open(base + '.json', 'w', encoding='utf-8') as out:
        json.dump({'reduced_from': os.path.basename(args.image), 'test_data': args.test_data,
                   'source_bytes': os.path.getsize(args.image),
                   'not_a_complete_extraction': True,
                   'settings': {k: getattr(args, k) for k in
                                ('pictures', 'videos', 'sounds', 'logs', 'others', 'large', 'drop')},
                   'removed': [{'path': e.name, 'bytes': e.size, 'crc32': f'{e.crc:08x}',
                                'why': why} for e, why in zip(entries, reasons) if why]},
                  out, indent=0, ensure_ascii=False)
    print(f'  written: {base}.zip ({gb(os.path.getsize(base + ".zip")).strip()})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
