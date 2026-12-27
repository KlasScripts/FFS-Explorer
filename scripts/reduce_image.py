"""Make a small copy of a full file system zip for testing: apps' data and
everything the app reads stays; app programs, the system and most media go.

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
  - every app that is left, and removed, is listed beside it
  - this script is not part of the released app
It does not replace a test on the full image either: speed, very large
folders and "was any file missed" need that one.

An app's own folders (iOS containers, Android data/data, user_de and
Android/data) keep every database, plist, log, text and small file; its
media, map tiles and big files of unknown content are sampled as below
(--apps-whole keeps those too). An app named with --remove-app goes
completely. IMAGE_REDUCED_TEST_IMAGE_APPS.txt lists every app still there,
with what was left out of it, and every app removed. An app's program (its
install) always goes. --only makes a copy with one group of apps (APP_GROUPS:
messaging, browsers, social, ...; 'others' is every app in no group). The
phone's own apps and data (com.apple.*, Android's system) are in every copy.

What is removed, by the first rule that fits:
  app         every folder of an app that only plays bought or streamed music,
              books and films (MEDIA_APPS; --media-apps keeps them), and of
              an app named with --remove-app. No other app is removed for
              being unknown to FFS Explorer: those are what it must handle.
  system      the iOS system partition and every folder the app itself
              leaves out as holding no user data (config/scan_rules_*.json,
              each with its reason): app installs, Apple's downloads, ...
              Small files that name the device or an app stay (KEEP_NAMES).
  program     program code (.apk, .so, .dex, ...)
  maps        map pictures and routing data an app downloaded (MAPS)
  media       pictures, video and sound beyond the first few of each folder
              (--pictures, --videos, --sounds) and AREA times as many of
              each app, or of each place such as DCIM; known by their first
              bytes when the name does not say. A video or sound of a kept
              picture's name (a Live Photo) is the one kept.
  logs        Unified Log files (.tracev3) but the newest --logs of each folder
  unknown     files of 64 KB and more with no content known here (encrypted
              files, compiled rules), and text in cache folders, but the
              first --others of each folder, AREA times as many of each app
  large       any other file over --large MB, never a database, plist or stream
Databases with their -wal and -journal files, Biome streams (SEGB), plists,
archives, text and every small file stay.

The format stays: a GrayKey image gives a GrayKey one, a Cellebrite image a
Cellebrite one. Everything the zip holds about a kept file stays as it is:
dates, GrayKey's extra fields (owner, inode, extended attributes, hashes) in
both places it stores them and its trailer after the data. Cellebrite's
metadata.msgpack is kept whole; the app ignores what it says of files that
are not there. Cellebrite stores files uncompressed: they are compressed
here (--as-stored leaves them), which changes how a file is packed and
nothing else. Then every file is read back against its CRC, and the app's
own reader must give the same metadata for each (--no-check leaves both
out). Beside the copy, a .json of the
same name says what the source was, the settings, and every file removed and why."""
import argparse
import fnmatch
import json
import os
import plistlib
import re
import struct
import sys
import zipfile
import zlib
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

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
AREA = 5
EVIDENCE = ('database', 'known')     # never left out, whatever the size
MAPS = re.compile(r'/maptiles/|/geoservices/|/offlinedata/|/maps/tiles|/offline_?maps?/', re.I)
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


def area_of(folder: str) -> tuple:
    """The app or place a folder belongs to: its container or package, else
    its first folders (mobile/Media/DCIM, data/media/0/Download)."""
    parts = folder.removeprefix('private/var/').split('/')
    if 'containers' in parts:
        return tuple(parts[:parts.index('containers') + 4])
    return tuple(parts[:4 if parts[:1] == ['data'] and parts[1:2] != ['data'] else 3])


def beyond_limit(folders: dict, limit: int) -> set:
    """What to remove of {(folder, ...): [entry numbers, best first]}: all
    but *limit* of each folder and AREA * limit of each area, taking one
    from every folder before a second from any."""
    areas = defaultdict(list)
    for key, found in folders.items():
        areas[area_of(key[0])] += [(n, key[0], i) for n, i in enumerate(found)]
    gone = set()
    for ranked in areas.values():
        ranked.sort()
        kept = [i for n, _folder, i in ranked if n < limit][:AREA * limit]
        gone |= {i for _n, _folder, i in ranked} - set(kept)
    return gone


APP_FOLDER = re.compile(
    r'(?:private/var/)?mobile/Containers/(?:Data|Shared)/\w+/([0-9A-F-]{36})(?:/|$)'
    r'|data/(?:data|user/\d+|user_de/\d+|media/\d+/Android/(?:data|media|obb))/([^/]+)(?:/|$)')
# Parts of the app ids of each group; an app belongs to the first that fits.
APP_GROUPS = {
    'browsers': ('google.chrome', 'com.android.chrome', 'brave', 'duckduckgo', 'msedge', 'microsoft.emmx',
                 'mozilla', 'opera', 'torproject', 'onionbrowser', 'sbrowser', 'vivaldi'),
    'messaging': ('whatsapp', 'telegra', 'signal', 'securesms', 'threema', 'viber', 'kik.', 'naver.line', 'linecorp',
                  'babypenguin', 'com.imo.', 'facebook.messenger', 'facebook.orca', 'discord', 'hammerandchisel', 'groupme', 'skype',
                  'loki', 'session', 'teleguard', 'wickr', 'wearezeta', 'wire.', 'silentcircle',
                  'silentphone', 'chatlyio', 'slack', 'dynamite', 'zoom', 'tachyon', 'burner',
                  'gvdialer', 'googlevoice', 'tencent.mm', 'tencent.xin', 'apps.messaging'),
    'mail': ('gmail', 'google.android.gm', 'protonmail', 'tutao', 'outlook'),
    'social': ('instagram', 'burbn', 'barcelona', 'facebook', 'tweetie', 'twitter', 'musically', 'tiktok',
               'picaboo', 'snapchat', 'reddit', 'bereal', 'mastodon', 'gettr', 'mewe', 'truthsocial',
               'clubhouse', 'alphaexploration', 'imgur', 'life360'),
}
# Apps that only play someone else's content (owner, 2026-12-27). YouTube and
# TikTok are not here: people post, comment and message in them. What was
# played can still show what the user did: a later look at these may want them.
MEDIA_APPS = re.compile(
    r'com\.spotify\.|com\.apple\.music(\.|$)|com\.apple\.android\.music|com\.netflix\.|audible'
    r'|disneyplus|disney\.disney|com\.amazon\.(aiv|avod|mp3)|primevideo|com\.hulu\.|hbomax|hbonow'
    r'|com\.deezer\.|deezer\.android|tidal|pandora', re.I)
PHONE = re.compile(r'(systemgroup\.|group\.|\w{10}\.(groups\.)?)*com\.apple\.|(com\.)?android(\.|$)|com\.(sec|samsung)\.'
                   r'|com\.google\.android\.(gms|gsf|providers|dialer|contacts|calendar|apps\.(photos|wellbeing))', re.I)
CONTAINER_INFO = '.com.apple.mobile_container_manager.metadata.plist'


def read_plist(f, e: Entry) -> dict:
    f.seek(data_start(f, e))
    data = f.read(e.csize)
    try:
        value = plistlib.loads(zlib.decompress(data, -15) if e.method == 8 else data)
        return value if isinstance(value, dict) else {}
    except Exception:                       # unreadable: listed by its folder's name
        return {}


def apps_of(f, entries: list, ui: list) -> tuple:
    """([the app or app group each entry belongs to, None outside], {app id:
    name}). iOS says whose a container is in a file inside it."""
    found = [APP_FOLDER.match(p or '') for p in ui]
    ids, names = {}, {}
    for e, p, m in zip(entries, ui, found):
        if m and m[1] and p.endswith(CONTAINER_INFO) and p.count('/') == m[0].count('/'):
            ids[m[1]] = read_plist(f, e).get('MCMMetadataIdentifier') or m[1]
        elif p and re.search(r'containers/Bundle/Application/[^/]+/[^/]+\.app/Info\.plist$', p):
            info = read_plist(f, e)
            names[info.get('CFBundleIdentifier')] = (info.get('CFBundleDisplayName')
                                                     or info.get('CFBundleName') or '')
    return [ids.get(m[1], m[1]) if m and m[1] else m[2] if m else None for m in found], names


def group_of(app: str) -> str:
    """'phone' for the phone's own, a name of APP_GROUPS, or 'others'."""
    if PHONE.match(app) and 'com.android.chrome' not in app:
        return 'phone'
    low = app.lower()
    for group, parts in APP_GROUPS.items():
        if any(p in low for p in parts):
            return group
    return 'others'


def write_apps(path: str, entries: list, reasons: list, owners: list, names: dict) -> None:
    size, files, gone, less = Counter(), Counter(), set(), defaultdict(Counter)
    for e, why, app in zip(entries, reasons, owners):
        if app:
            size[app] += e.size
            files[app] += not e.name.endswith('/')
            if why == 'app':
                gone.add(app)
            elif why:
                less[app][why] += 1
    with open(path, 'w', encoding='utf-8') as out:
        for title, those in (('APPS STILL HERE (size and files in the full image)', set(size) - gone),
                             ('APPS REMOVED COMPLETELY', gone)):
            out.write(f'{title}: {len(those):,}\n')
            for app in sorted(those, key=lambda a: (-size[a], a)):
                out.write(f'{size[app] / 1e6:10.1f} MB {files[app]:8,} files  {group_of(app):10}{app}'
                          f'{"  (" + names[app] + ")" if names.get(app) else ""}'
                          + (''.join(f', {n:,} {why}' for why, n in less[app].items())
                             .replace(', ', '   left out: ', 1)) + '\n')
            out.write('\n')


def choose(f, entries: list, path: str, args) -> tuple:
    """(the reason each entry is removed, '' for one that stays; and
    apps_of)."""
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
    owners, app_names = apps_of(f, entries, ui)
    named = [re.compile(fnmatch.translate(a), re.I) for a in args.remove_app]
    unwanted = {a for a in set(owners) if a and any(n.match(a) for n in named)}
    if not args.media_apps:
        unwanted |= {a for a in set(owners) if a and MEDIA_APPS.search(a)}
    if args.only:
        unwanted |= {a for a in set(owners) if a and group_of(a) not in ('phone', args.only)}
    for pattern, n in zip(args.remove_app, named):
        if not any(n.match(a) for a in unwanted):
            raise SystemExit(f'--remove-app {pattern}: no such app in this image')
    excluded = tuple(adapter.prefix_shortcut(p) if not android else p
                     for p in scan_rules.exclude_prefixes(platform))
    excluded += tuple(p.strip('/') + '/' for p in args.drop)
    reasons, media = [''] * len(entries), defaultdict(list)
    logs, others = defaultdict(list), defaultdict(list)
    for i, (e, p) in enumerate(zip(entries, ui)):
        if owners[i] in unwanted:
            reasons[i] = 'app'
        if e.name.endswith('/') or not e.size:
            continue
        if owners[i] and (args.apps_whole or reasons[i]):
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
        if MAPS.search('/' + low):
            reasons[i] = 'maps'
            continue
        if name.endswith('.tracev3'):
            logs[low.rpartition('/')[0]].append(i)
            continue
        kind = kind_of(f, e, name)
        if kind == 'program':
            reasons[i] = 'program'
        elif kind in ('picture', 'video', 'sound'):
            media[(low.rpartition('/')[0], kind)].append(i)
        elif kind not in EVIDENCE and e.size > args.large * 1_000_000:
            reasons[i] = 'large'
        elif kind == 'unknown' or (kind == 'text' and ('/caches/' in low or '/cache/' in low)):
            others[low.rpartition('/')[0]].append(i)
    for i in beyond_limit({(folder,): sorted(found, key=lambda i: entries[i].name)
                           for folder, found in others.items()}, args.others):
        reasons[i] = 'unknown'
    for found in logs.values():             # named by a rising number
        found.sort(key=lambda i: entries[i].name.lower(), reverse=True)
        for i in found[args.logs:]:
            reasons[i] = 'logs'
    stems, cap = set(), args.large * 1_000_000
    for kind, limit in (('picture', args.pictures), ('video', args.videos), ('sound', args.sounds)):
        def rank(i):
            stem = entries[i].name.lower().rpartition('.')[0]
            big = entries[i].size > cap
            return (big, entries[i].size if big else 0, stem not in stems, len(stem), stem)
        folders = {key: sorted(found, key=rank) for key, found in media.items() if key[1] == kind}
        gone = beyond_limit(folders, limit)
        for i in gone:
            reasons[i] = 'media'
        stems.update(entries[i].name.lower().rpartition('.')[0]
                     for found in folders.values() for i in found if i not in gone)
    return reasons, owners, app_names


def squeeze(head: bytes, body: bytes, e: Entry) -> tuple:
    """(local header, what follows it, directory record) of one file,
    compressed if it was stored as it is and gets smaller. Only the
    fields that say how it is packed change: method and packed size.
    *body* is everything after the header: data, and what follows it."""
    data, rest = body[:e.csize], body[e.csize:]
    same = head, body, bytearray(e.raw)
    if e.method != 0 or e.csize < 256 or e.csize != e.size:
        return same
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    packed = c.compress(data) + c.flush()
    if len(packed) >= e.csize:
        return same
    head, raw, rest, n = bytearray(head), bytearray(e.raw), bytearray(rest), len(packed)
    for block, at, extra in ((head, 18, 30 + struct.unpack('<H', head[26:28])[0]),
                             (raw, 20, 46 + struct.unpack('<H', raw[28:30])[0])):
        block[at - 10:at - 8] = struct.pack('<H', 8)
        said, size = struct.unpack('<II', block[at:at + 8])
        if said == e.csize:
            block[at:at + 4] = struct.pack('<I', n)
        elif said == 0xFFFFFFFF:            # in the zip64 field, after the size if that is there
            while extra + 4 <= len(block) and block[extra:extra + 2] != b'\x01\x00':
                extra += 4 + struct.unpack('<H', block[extra + 2:extra + 4])[0]
            extra += 4 + (8 if size == 0xFFFFFFFF else 0)
            if block[extra:extra + 8] == struct.pack('<Q', e.csize):
                block[extra:extra + 8] = struct.pack('<Q', n)
            elif any(block[extra:extra + 8]) or block is raw or not e.flags & 8:
                return same                 # zeros: Cellebrite gives it after the data
        elif said or not e.flags & 8:       # 0: given after the data
            return same
    if e.flags & 8:
        at = (4 if rest[:4] == b'PK\x07\x08' else 0) + 4
        for form in ('<I', '<Q'):
            wide = struct.calcsize(form)
            if rest[at:at + 2 * wide] == struct.pack(form, e.csize) + struct.pack(form, e.size):
                rest[at:at + wide] = struct.pack(form, n)
                break
        else:
            return same
    return bytes(head), packed + rest, raw


def write_reduced(f, entries: list, keep: list, out: str, compress: bool = True) -> None:
    """The kept files one after another, then their directory records with
    the position, and for a file compressed here its packing, changed."""
    ends = sorted({e.offset for e in entries} | {entries[0].start})

    def stored(e: Entry) -> tuple:
        # Everything up to the next file's header: GrayKey repeats its
        # hashes after the data, past what the zip format puts there.
        head = data_start(f, e) - e.offset
        f.seek(e.offset)
        block = f.read(ends[bisect_right(ends, e.offset)] - e.offset)
        if len(block) < head + e.csize:
            raise SystemExit(f'the zip ends inside {e.name!r}')
        return block[:head], block[head:], e

    records = {}
    with open(out + '.part', 'wb') as w, ThreadPoolExecutor(os.cpu_count() or 1) as pool:
        todo, waiting, held = iter(sorted(keep, key=lambda e: e.offset)), deque(), 0
        while True:
            while held < 256_000_000 and (e := next(todo, None)) is not None:
                part = stored(e)            # read in order, packed side by side
                held += len(part[1])
                waiting.append((e, len(part[1]), pool.submit(squeeze, *part) if compress else
                                (part[0], part[1], bytearray(e.raw))))
            if not waiting:
                break
            e, size, job = waiting.popleft()
            held -= size
            head, body, raw = job.result() if compress else job
            at = w.tell()
            w.write(head)
            w.write(body)
            if e.offset_at is None:         # it only ever gets smaller
                raw[42:46] = struct.pack('<I', at)
            else:
                raw[e.offset_at:e.offset_at + 8] = struct.pack('<Q', at)
            records[id(e)] = raw
        start = w.tell()
        for e in keep:
            w.write(records[id(e)])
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
    for why in ('system', 'app', 'program', 'maps', 'media', 'logs', 'unknown', 'large'):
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
    ap.add_argument('--remove-app', action='append', default=[], metavar='ID',
                    help='an app to leave out whole, by bundle id, app group or package;\n'
                         '* fits anything: --remove-app "*com.spotify*"')
    ap.add_argument('--media-apps', action='store_true',
                    help='keep music, book and film apps too (Spotify, Netflix, ...)')
    ap.add_argument('--only', choices=[*APP_GROUPS, 'others'],
                    help='only this group of apps, beside the phone\'s own')
    ap.add_argument('--apps-whole', action='store_true',
                    help='keep every file of every app that stays')
    ap.add_argument('--pictures', type=int, default=5, help='kept per folder (5)')
    ap.add_argument('--videos', type=int, default=1, help='kept per folder (1)')
    ap.add_argument('--sounds', type=int, default=2, help='kept per folder (2)')
    ap.add_argument('--logs', type=int, default=5, help='Unified Log files kept per folder (5)')
    ap.add_argument('--others', type=int, default=1,
                    help='files of unknown content kept per folder (1)')
    ap.add_argument('--large', type=float, default=50, help='MB (50)')
    ap.add_argument('--drop', action='append', default=[], metavar='FOLDER',
                    help='one more folder to leave out, as the File Browser shows it')
    ap.add_argument('--list', type=int, default=0, metavar='N', help='show the N largest kept files and apps')
    ap.add_argument('--as-stored', action='store_true',
                    help='do not compress the files the image holds uncompressed')
    ap.add_argument('--no-check', action='store_true')
    args = ap.parse_args()
    if args.out:
        check_allowed(args)
    with open(args.image, 'rb') as f:
        entries = read_directory(f)
        reasons, owners, names = choose(f, entries, args.image, args)
        show(entries, reasons)
        keep = [e for e, why in zip(entries, reasons) if not why]
        for e in sorted(keep, key=lambda e: -e.csize)[:args.list]:
            print(f'    {e.csize / 1e6:9.1f} MB  {e.name}')
        left, whole = Counter(), {a for a, why in zip(owners, reasons) if a and why != 'app'}
        for e, app in zip(entries, owners):
            left[app] += e.csize
        print(f'  apps still there: {len(whole):,}, removed: '
              f'{len({a for a in owners if a}) - len(whole):,}; largest kept:')
        for app in sorted(whole, key=lambda a: -left[a])[:args.list]:
            print(f'    {left[app] / 1e6:9.1f} MB  {app}  {names.get(app) or ""}')
        if not args.out:
            return 0
        os.makedirs(args.out, exist_ok=True)
        base = os.path.join(args.out, os.path.splitext(os.path.basename(args.image))[0] 
                            + (f'_{args.only.upper()}' if args.only else '') + '_REDUCED_TEST_IMAGE')
        if os.path.exists(base + '.zip'):
            raise SystemExit(f'{base}.zip exists')
        write_reduced(f, entries, keep, base + '.zip', not args.as_stored)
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
    write_apps(base + '_APPS.txt', entries, reasons, owners, names)
    with open(base + '.json', 'w', encoding='utf-8') as out:
        json.dump({'reduced_from': os.path.basename(args.image), 'test_data': args.test_data,
                   'source_bytes': os.path.getsize(args.image),
                   'not_a_complete_extraction': True,
                   'settings': {k: getattr(args, k) for k in
                                ('pictures', 'videos', 'sounds', 'logs', 'others', 'large', 'drop', 'remove_app', 'media_apps', 'only', 'apps_whole', 'as_stored')},
                   'removed': [{'path': e.name, 'bytes': e.size, 'crc32': f'{e.crc:08x}',
                                'why': why} for e, why in zip(entries, reasons) if why]},
                  out, indent=0, ensure_ascii=False)
    print(f'  written: {base}.zip ({gb(os.path.getsize(base + ".zip")).strip()})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
