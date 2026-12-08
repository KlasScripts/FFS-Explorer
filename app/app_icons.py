"""App icons for the Artifact Viewer's report tree, read from the phone.

iOS: each app's own bundle (the app_registry's bundle_container_path, a
`.app` folder under containers/Bundle/Application/<GUID>/). Its
Info.plist names the icon files (CFBundleIcons → CFBundlePrimaryIcon →
CFBundleIconFiles / CFBundleIconName, the `~ipad` key too, and the old
top-level CFBundleIconFiles); the largest iPhone PNG starting with one of
those names is used. Apple's build-time "CgBI" PNGs (raw deflate, BGRA
pixels) are converted (`_png_image`). An icon kept only in Assets.car is
not read (2 of 90 apps on the IOS17 image), and Apple's own apps on the
system partition, which the extraction does not hold (A-82), have none.

Android: the launcher's own icon cache: every
`data/data/<package>/databases/app_icons.db` whose `icons` table has
`componentName` and `icon` (the Pixel Launcher and Launcher3 schema; 441
icons on the Android 14 image), the main user's (profile 0) icon first.

Only the apps that have a report are looked for, each once per case.
Never guessed: an app with no icon on the phone gets none (no generic
picture). Each icon is kept as a small PNG in casecache.db `app_icons`
(app id → png or NULL for none, the file it came from), stamped with
ICONS_VERSION in `app_icons_meta`.

Qt-free: `ensure` runs on a worker thread (off_window).
"""
from __future__ import annotations

import io
import os
import plistlib
import shutil
import struct
import zlib
from contextlib import closing

ICONS_VERSION = '2'
ICON_PX = 32             # stored size; the tree shows them at 16-20 px
_VERSION_KEY = 'app_icons_version'


# ── decoding ──────────────────────────────────────────────────────────────
def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack('>I', len(data)) + kind + data
            + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF))


def _png_image(data: bytes):
    """A PIL image from PNG bytes, Apple's CgBI form included (its IDAT is
    raw deflate and its pixels BGRA: rebuilt as a normal PNG, then red and
    blue swapped back)."""
    from PIL import Image
    if data[12:16] != b'CgBI':
        return Image.open(io.BytesIO(data))
    pos, keep, idat = 8, [], b''
    while pos + 8 <= len(data):
        n, kind = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if kind == b'IDAT':
            idat += body
        elif kind in (b'IHDR', b'PLTE', b'tRNS', b'IEND'):
            keep.append((kind, body))
    png = b'\x89PNG\r\n\x1a\n'
    for kind, body in keep:
        if kind == b'IEND':
            png += _png_chunk(b'IDAT', zlib.compress(zlib.decompress(idat, -15)))
        png += _png_chunk(kind, body)
    im = Image.open(io.BytesIO(png)).convert('RGBA')
    r, g, b, a = im.split()
    return Image.merge('RGBA', (b, g, r, a))


def small_png(data: bytes) -> bytes | None:
    """*data* (a PNG, CgBI or not, or any image Pillow reads) as an
    ICON_PX-square PNG; None when it does not decode."""
    try:
        from PIL import Image
        im = _png_image(data).convert('RGBA')
        im.thumbnail((ICON_PX, ICON_PX), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, 'PNG')
        return out.getvalue()
    except Exception:
        return None


# ── iOS: the app's own bundle ─────────────────────────────────────────────
def _plist_icon_names(plist: dict) -> list[str]:
    names = []
    for key in ('CFBundleIcons', 'CFBundleIcons~ipad'):
        primary = (plist.get(key) or {}).get('CFBundlePrimaryIcon') if isinstance(
            plist.get(key), dict) else None
        if isinstance(primary, dict):
            names += [n for n in primary.get('CFBundleIconFiles') or [] if isinstance(n, str)]
            if isinstance(primary.get('CFBundleIconName'), str):
                names.append(primary['CFBundleIconName'])
    names += [n for n in plist.get('CFBundleIconFiles') or [] if isinstance(n, str)]
    if isinstance(plist.get('CFBundleIconFile'), str):
        names.append(plist['CFBundleIconFile'])
    return [n.removesuffix('.png') for n in names if n]


def _bundle_folder(raw_path: str, folder_map) -> str | None:
    """The folder-tree path of an app_registry bundle path (a device path
    such as '/private/var/containers/Bundle/Application/<GUID>/X.app/'),
    in whichever form the tree has it."""
    tail = (raw_path or '').strip('/')
    for cand in (tail.removeprefix('private/var/'), tail):
        if cand and cand in folder_map:
            return cand
    return None


def ios_icons(registry: list, folder_map, read, wanted=None) -> dict:
    """{bundle_id: (png, source ui_path)} for the apps in *registry* (only
    the bundle ids in *wanted*, when given) whose bundle holds their icon.
    *read(ui_path)* gives a file's bytes (None when it can't)."""
    out = {}
    for row in registry:
        if wanted is not None and row.get('bundle_id') not in wanted:
            continue
        folder = _bundle_folder(row.get('bundle_container_path'), folder_map)
        if not folder:
            continue
        children = {c.rsplit('/', 1)[-1]: c for c in folder_map.get(folder) or ()}
        if 'Info.plist' not in children:
            continue
        try:
            plist = plistlib.loads(read(children['Info.plist']) or b'')
        except Exception:
            continue
        names = _plist_icon_names(plist) if isinstance(plist, dict) else []
        pngs = [n for n in children if n.lower().endswith('.png')
                and any(n.startswith(p) for p in names)]
        # iPhone over iPad, then the biggest (@3x over @2x)
        pngs.sort(key=lambda n: ('~ipad' in n, -_scale(n)))
        for name in pngs:
            png = small_png(read(children[name]) or b'')
            if png:
                out[row['bundle_id']] = (png, children[name])
                break
    return out


def _scale(name: str) -> int:
    stem = name.rsplit('.', 1)[0].split('~')[0]
    size = 0
    for part in stem.replace('@', 'x').split('x'):
        if part.isdigit():
            size = max(size, int(part))
    mult = 3 if '@3x' in name else 2 if '@2x' in name else 1
    return size * mult


# ── Android: the launcher's icon cache ────────────────────────────────────
def android_icon_dbs(folder_map) -> list[str]:
    """Folder-tree paths of every launcher icon cache (app_icons.db)."""
    found = []
    for pkg in folder_map.get('data/data') or ():
        dbs = f'{pkg}/databases'
        if f'{dbs}/app_icons.db' in (folder_map.get(dbs) or ()):
            found.append(f'{dbs}/app_icons.db')
    return found


def android_icons(db_paths: list, folder_map, read, wanted=None) -> dict:
    """{package: (png, source ui_path)} from the launcher icon caches (only
    the packages in *wanted*, when given), the main user's (profile 0) icon
    first, then the lowest profile."""
    from artifact_runner import open_db_readonly
    from sqlite_reader import new_temp_dir
    out, best = {}, {}
    for ui in db_paths:
        tmp = new_temp_dir('ffs_icons_')
        try:
            siblings = set(folder_map.get(ui.rsplit('/', 1)[0]) or ())
            for suffix in ('', '-wal', '-journal'):
                if suffix and ui + suffix not in siblings:
                    continue
                data = read(ui + suffix)
                if data is None:
                    break
                with open(os.path.join(tmp, 'app_icons.db' + suffix), 'wb') as f:
                    f.write(data)
            path = os.path.join(tmp, 'app_icons.db')
            if not os.path.exists(path):
                continue
            with closing(open_db_readonly(path)) as db:
                cols = {r[1] for r in db.execute('PRAGMA table_info(icons)')}
                if not {'componentName', 'icon'} <= cols:
                    continue
                profile = 'profileId' if 'profileId' in cols else '0'
                for r in db.execute(f'SELECT componentName, {profile}, icon FROM icons '
                                    'WHERE icon IS NOT NULL'):
                    pkg = (r[0] or '').split('/', 1)[0]
                    rank = (r[1] or 0) if isinstance(r[1], int) else 0
                    if (not pkg or (wanted is not None and pkg not in wanted)
                            or (pkg in best and best[pkg] <= rank)):
                        continue
                    png = small_png(r[2])
                    if png:
                        out[pkg], best[pkg] = (png, ui), rank
        except Exception:
            continue
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return out


# ── the case's stored icons ───────────────────────────────────────────────
def _create(db) -> None:
    """The tables, emptied when made by another ICONS_VERSION. A row with
    png NULL: the app was looked for and the phone holds no icon of it."""
    db.execute('CREATE TABLE IF NOT EXISTS app_icons_meta (key TEXT PRIMARY KEY, value TEXT)')
    row = db.execute('SELECT value FROM app_icons_meta WHERE key = ?',
                     (_VERSION_KEY,)).fetchone()
    if not row or row[0] != ICONS_VERSION:
        db.execute('DROP TABLE IF EXISTS app_icons')
        db.execute('INSERT OR REPLACE INTO app_icons_meta (key, value) VALUES (?, ?)',
                   (_VERSION_KEY, ICONS_VERSION))
    db.execute('CREATE TABLE IF NOT EXISTS app_icons ('
               'app_id TEXT PRIMARY KEY, png BLOB, source TEXT)')


def ensure(case_dir: str, android: bool, folder_map, read, app_ids) -> dict:
    """{app id: png or None} for *app_ids* (the apps that have a report):
    stored ones, the rest read from the archive now and stored (None too,
    so an app without an icon is not looked for again). For a worker
    thread."""
    from db_utils import _open_cache_db, load_app_registry
    wanted = {a for a in app_ids if a}
    with closing(_open_cache_db(case_dir)) as db:
        _create(db)
        db.commit()
        got = {a: png for a, png in db.execute('SELECT app_id, png FROM app_icons')
               if a in wanted}
        missing = wanted - set(got)
        registry = load_app_registry(db) if missing and not android else []
    if not missing:
        return got
    if android:
        found = android_icons(android_icon_dbs(folder_map), folder_map, read, missing)
    else:
        found = ios_icons(registry, folder_map, read, missing)
    rows = [(a, *(found.get(a) or (None, None))) for a in sorted(missing)]
    with closing(_open_cache_db(case_dir)) as db:
        _create(db)
        db.executemany('INSERT OR REPLACE INTO app_icons (app_id, png, source) VALUES (?, ?, ?)',
                       rows)
        db.commit()
    got.update((a, png) for a, png, _src in rows)
    return got


# ── which app a report belongs to ─────────────────────────────────────────
def report_app_id(mod, group_owner: dict | None = None) -> str | None:
    """The bundle id / package of the app a report reads, from what the
    parser declares: app_bundle_id; an Android app_path
    ('data/data/<package>'); an app_group, through *group_owner*
    ({group id: bundle id}). None for device-wide or system reports."""
    if mod is None:
        return None
    bid = getattr(mod, 'icon_app_id', None) or getattr(mod, 'app_bundle_id', None)
    if isinstance(bid, str) and bid:
        return bid
    path = getattr(mod, 'app_path', None)
    if isinstance(path, str) and path.startswith('data/data/'):
        return path.split('/')[2] or None
    group = getattr(mod, 'app_group', None)
    if isinstance(group, str) and group_owner:
        return group_owner.get(group)
    return None


def group_owners(registry: list) -> dict:
    """{app group id: the bundle id of the app that holds it}: the shortest
    bundle id naming the group (the app, not one of its extensions)."""
    owners = {}
    for row in registry:
        for gid in row.get('app_group_ids') or row.get('app_group_paths') or ():
            cur = owners.get(gid)
            if cur is None or len(row['bundle_id']) < len(cur):
                owners[gid] = row['bundle_id']
    return owners
