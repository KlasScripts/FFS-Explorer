"""ffs.py — format-agnostic adapter for iOS Full File System (FFS) extractions.

FfsAdapter is the single place where Cellebrite and GrayKey differences
are handled: format detection, path resolution (ui_path → physical zip path),
candidate-path generation for plist lookups, and metadata loading.

Usage
-----
    with zipfile.ZipFile(zip_path) as z:
        adapter = FfsAdapter.detect(z)

    # Resolve a ui_path to its physical zip entry
    adapter.resolve("mobile/Library/SMS/sms.db")

    # Generate candidate paths for a user-partition file
    adapter.user_candidates("preferences/SystemConfiguration/preferences.plist")

    # Generate candidate paths for a system-partition file
    adapter.system_candidates("System/Library/CoreServices/SystemVersion.plist")

    # Load the full metadata dict
    raw = adapter.load_metadata(zip_path, z)
"""

from zip_cd_cache import annotate_captures
import plistlib
import re
import struct
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from itertools import batched

import msgpack

import csstore as _cs
from zip_cd_cache import compute_data_offsets
from . import graykey as _gk

# GIL-handoff cadence for O(n)-over-all-entries loops.  These may run inside
# the GUI process's worker QThread (in-process fallback paths), where a long
# pure-Python loop starves the main thread; time.sleep(0) yields the GIL.
_YIELD_EVERY = 4096

_FS_RE = re.compile(r'^(filesystem\d+)/')

# ── Cellebrite partition detection ────────────────────────────────────────────

def _has_prefix(zip_names: frozenset, prefix: str) -> bool:
    """Return True if any entry in zip_names starts with *prefix* (with or without
    a trailing slash), or is exactly *prefix*.  Handles zips that omit explicit
    directory entries by checking file entries that live under the prefix."""
    slash = prefix if prefix.endswith("/") else prefix + "/"
    bare  = prefix.rstrip("/")
    if bare in zip_names or slash in zip_names:
        return True
    # Answered from the set of every name's leading folders at this depth,
    # made once per name set (_prefix_set): format detection asks 19 times,
    # 18 of them misses, and each miss scanned all 2.5 million names on the
    # synthetic iPhone (3.3 s, 2026-11-22). A first folder no name has is
    # answered from the depth-1 set.
    depth = slash.count("/")
    if depth > 1 and slash[:slash.index("/") + 1] not in _prefix_set(zip_names, 1):
        return False
    return slash in _prefix_set(zip_names, depth)


_PREFIX_SETS: dict = {}   # (id of the name set, depth) -> (name set, set of prefixes)


def _prefix_set(zip_names, depth: int) -> set:
    """Every name's first *depth* folders, each ending in '/' (a name with
    fewer folders gives none), for the one name set last asked about."""
    key = (id(zip_names), depth)
    hit = _PREFIX_SETS.get(key)
    if hit is not None and hit[0] is zip_names:
        return hit[1]
    if any(v[0] is not zip_names for v in _PREFIX_SETS.values()):
        _PREFIX_SETS.clear()            # keep only the current archive's
    if depth == 1:
        out = {n[:i + 1] for n in zip_names if (i := n.find("/")) >= 0}
    elif depth == 2:
        out = {n[:j + 1] for n in zip_names
               if (i := n.find("/")) >= 0 and (j := n.find("/", i + 1)) >= 0}
    else:
        out = set()
        for n in zip_names:
            parts = n.split("/", depth)
            if len(parts) > depth:
                out.add("/".join(parts[:depth]) + "/")
    _PREFIX_SETS[key] = (zip_names, out)
    return out


def _detect_user_prefix(zip_names: frozenset) -> tuple[str, bool]:
    """Return (user_prefix, old_layout) for the Cellebrite user partition.

    Two Cellebrite layouts exist:
    - New: filesystemN/mobile/  — msgpack keys are bare (mobile/...)
           → ('filesystemN', False)
    - Old: filesystemN/private/var/mobile/  — msgpack keys include private/var/
           → ('filesystemN', True)

    Falls back to ('filesystem2', False).

    New-layout is checked across ALL filesystem numbers first, because some
    iOS system partitions (filesystem1) contain a small number of stub entries
    under private/var/mobile/ that would otherwise trigger a false old-layout
    match before the real user partition (filesystem2) is examined."""
    # Pass 1: new layout — mobile/wireless directly under filesystemN
    for n in range(1, 10):
        prefix = f"filesystem{n}"
        for root in ("mobile", "wireless"):
            if _has_prefix(zip_names, f"{prefix}/{root}"):
                return prefix, False
    # Pass 2: old layout — private/var/mobile under filesystemN
    for n in range(1, 10):
        prefix = f"filesystem{n}"
        for root in ("mobile", "wireless"):
            if _has_prefix(zip_names, f"{prefix}/private/var/{root}"):
                return prefix, True
    return "filesystem2", False


def _detect_system_prefix(zip_names: frozenset) -> str:
    """Return the filesystemN folder that contains the iOS system partition.
    Identified by the presence of System/Library, which is unique to the
    system partition.  Falls back to 'filesystem1'."""
    for n in range(1, 10):
        prefix = f"filesystem{n}"
        if (
            f"{prefix}/System/Library/CoreServices/SystemVersion.plist" in zip_names
            or _has_prefix(zip_names, f"{prefix}/System/Library")
            or _has_prefix(zip_names, f"{prefix}/System")
        ):
            return prefix
    return "filesystem1"


# ── GUID → bundle-ID mapping ─────────────────────────────────────────────────

def _mcm_identifier_at(rf, data_offset: int, file_size: int,
                       header_offset: int, packed_size: int | None = None) -> tuple[str | None, str]:
    """Read one MCM metadata plist and return (MCMMetadataIdentifier, '')
    or (None, reason). If the plist doesn't parse at the derived offset,
    the entry's own local header is read and the plist retried at the
    offset it gives: before v0.45.0 a wrong derived offset made valid
    plists fail silently and their container lost its name. *packed_size* is
    the stored length of a deflated plist, None for one that isn't: a zip
    packed again by another tool deflates them, and read as they lay every
    container lost its name (2026-12-27)."""
    def _parse(off):
        rf.seek(off)
        data = rf.read(file_size if packed_size is None else packed_size)
        if packed_size is not None:
            data = zlib.decompress(data, -15)
        return plistlib.loads(data).get("MCMMetadataIdentifier")
    try:
        bid = _parse(data_offset)
        if bid:
            return bid, ''
        reason = 'no MCMMetadataIdentifier'
    except Exception as e:
        reason = f'unreadable plist ({type(e).__name__})'
    try:
        rf.seek(header_offset)
        h = rf.read(30)
        if h[:4] != b'PK\x03\x04':
            return None, reason + '; local header not found'
        name_len, extra_len = struct.unpack_from('<HH', h, 26)
        true_off = header_offset + 30 + name_len + extra_len
        if true_off == data_offset:
            return None, reason
        bid = _parse(true_off)
        if bid:
            return bid, ''
        return None, reason + '; also failed at the local-header offset'
    except Exception as e:
        return None, reason + f'; header retry failed ({type(e).__name__})'


_APP_CONTAINER_KINDS = frozenset({('Data', 'Application'), ('Data', 'PluginKitPlugin'),
                                  ('Shared', 'AppGroup')})
_GUID_NAME_RE = re.compile(
    r'^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$')


def _app_container_plists(zip_names, container_prefix: str) -> list:
    """The metadata plists of app containers only: <container_prefix>
    Data/Application, Data/PluginKitPlugin or Shared/AppGroup, then the
    GUID folder, then the plist directly in it (the folders
    container_parents() names). On IOS17, iOS 16.5 and IOS18 the only other
    plists under Containers/ were 5-12 in Data/InternalDaemon (system
    daemons, never named in the tree), none deeper (2026-11-21)."""
    meta_name = ".com.apple.mobile_container_manager.metadata.plist"
    out = []
    for f in zip_names:
        if not (f.startswith(container_prefix) and f.endswith(meta_name)):
            continue
        parts = f[len(container_prefix):].split('/')
        if (len(parts) == 4 and parts[3] == meta_name
                and (parts[0], parts[1]) in _APP_CONTAINER_KINDS
                and _GUID_NAME_RE.match(parts[2])):
            out.append(f)
    return out


def _build_guid_bundle_map(zip_path: str, zip_names: frozenset,
                           z: zipfile.ZipFile | None = None,
                           container_prefix: str = "",
                           failures: list | None = None) -> dict:
    """Return {guid: bundle_id} by reading MCM metadata plists in parallel.

    Uses the already-open ZipFile *z* (if provided) solely to look up data
    offsets from the central directory — a single cheap scan.  Each worker
    thread then reads raw bytes directly without opening ZipFile at all,
    avoiding repeated central-directory parses on large archives.

    *container_prefix*, when set, limits the scan to entries under that path
    (e.g. 'filesystem2/mobile/Containers/') so that system-partition and other
    unrelated entries are rejected by a cheap startswith before the 57-char
    endswith is evaluated.

    Nothing is dropped silently any more: a plist that fails at the derived
    offset is retried at its local header's offset, a worker that can't
    open the zip falls back to opening it per entry, and every plist that
    still yields no identifier is appended to *failures* (if given) as
    (zip_name, reason)."""
    meta_name = ".com.apple.mobile_container_manager.metadata.plist"
    if container_prefix:
        meta_files = _app_container_plists(zip_names, container_prefix)
    else:
        meta_files = [f for f in zip_names if f.endswith(meta_name)]
    if not meta_files:
        return {}

    # Collect (guid, data_offset, file_size, header_offset, packed size or
    # None, name) using the
    # already-open ZipFile (or open one temporarily if z was not supplied).
    entries: list[tuple[str, int, int, int, int | None, str]] = []
    _close = z is None
    _z = zipfile.ZipFile(zip_path, 'r') if _close else z
    assert _z is not None
    try:
        # Data offsets via compute_data_offsets (same probe-once-then-pure-
        # arithmetic approach ZipEntry itself uses) rather than a per-entry
        # seek+unpack hand-rolled here separately -- one shared
        # implementation of "where does this entry's data actually start".
        infos = []
        guid_by_filename: dict[str, str] = {}
        for entry in meta_files:
            try:
                info = _z.getinfo(entry)
            except KeyError:
                if failures is not None:
                    failures.append((entry, 'not in the zip directory'))
                continue
            infos.append(info)
            guid_by_filename[info.filename] = entry.split('/')[-2]
        offsets = compute_data_offsets(zip_path, infos)
        for info in infos:
            data_offset = offsets.get(info.filename)
            if data_offset is not None:
                entries.append((guid_by_filename[info.filename], data_offset,
                                info.file_size, info.header_offset,
                                info.compress_size if info.compress_type == zipfile.ZIP_DEFLATED
                                else None, info.filename))
            elif failures is not None:
                failures.append((info.filename, 'no data offset'))
    finally:
        if _close:
            _z.close()

    if not entries:
        return {}

    def _read_batch(batch) -> tuple[dict, list]:
        result: dict = {}
        failed: list = []

        def _one(rf, guid, data_offset, file_size, header_offset, packed_size, name):
            bid, reason = _mcm_identifier_at(rf, data_offset, file_size, header_offset, packed_size)
            if bid:
                result[guid] = bid
            else:
                failed.append((name, reason))

        try:
            with open(zip_path, 'rb') as rf:
                for e in batch:
                    _one(rf, *e)
        except OSError:
            # The shared open failed (network drive, antivirus lock...):
            # retry each remaining entry with its own open, so one failure
            # can't drop a whole batch of containers.
            for e in batch:
                if e[0] in result or any(f[0] == e[-1] for f in failed):
                    continue
                try:
                    with open(zip_path, 'rb') as rf:
                        _one(rf, *e)
                except OSError as err:
                    failed.append((e[-1], f'could not open the zip ({err})'))
        return result, failed

    n = min(8, len(entries))
    batch_size = max(1, (len(entries) + n - 1) // n)
    out: dict = {}
    with ThreadPoolExecutor(max_workers=n) as pool:
        for batch_result, batch_failed in pool.map(_read_batch, batched(entries, batch_size)):
            out.update(batch_result)
            if failures is not None:
                failures.extend(batch_failed)
    return out


# ── LaunchServices csstore: richer, independent GUID/App-Group source ────────
#
# Apple's proprietary, undocumented LaunchServices cache
# (com.apple.LaunchServices-<version>-v2.csstore, `bdsl` magic — see vendored
# app/csstore.py) turned out, on real casework 2026-08-23/24, to be a single
# central registry covering bundle id, both container GUIDs, and code-signing
# App Group entitlements for the large majority of installed apps — all from
# one file, independent of the per-container metadata plists
# _build_guid_bundle_map() above reads (confirmed on real GrayKey extractions
# to sometimes be missing per-container). See CLAUDE.md for the full
# verification evidence (exact GUIDs/paths cross-checked against three real
# apps). Field offsets below are reverse-engineered against real data, not
# from any format documentation — Apple's own layout, undocumented.

_LS_CSSTORE_RE = re.compile(r'com\.apple\.LaunchServices-(\d+)-v2\.csstore$')
_GUID_RE = re.compile(
    r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')


def _find_launchservices_csstore(zip_names: frozenset, container_prefix: str = "") -> str | None:
    """Locate the LaunchServices cache file. The version number in the
    filename varies per iOS build (5019, 6012 confirmed on two real
    images) so this matches by pattern, not a fixed name. A
    'SystemDataOnly-' prefixed sibling (a smaller subset) can also exist —
    the plain, unprefixed file is preferred when both do.

    A device that's been through multiple OS updates can leave several
    superseded generations of this file behind (confirmed on the iOS 16.5
    CTF23 Cellebrite image: versions 4031/4033/4035 of both the plain and
    SystemDataOnly- variant all still present under the same
    InternalDaemon container) — picking an arbitrary one (the previous
    `non_system[0]` over an unordered frozenset) could silently return a
    stale snapshot, confirmed on that same image to report a WhatsApp
    data-container GUID that no longer exists anywhere in the archive.
    The highest version number is the most recent build's registry, so
    candidates are ranked by that first, then by the plain/SystemDataOnly-
    preference within the winning version."""
    candidates = [n for n in zip_names
                 if (not container_prefix or n.startswith(container_prefix))
                 and 'Library/Caches/' in n and _LS_CSSTORE_RE.search(n)]
    if not candidates:
        return None

    def _rank(n: str) -> tuple[int, int]:
        version = int(_LS_CSSTORE_RE.search(n).group(1))
        return (version, 0 if 'SystemDataOnly-' not in n else -1)

    return max(candidates, key=_rank)


def _load_launchservices_store(zip_path: str, zip_names: frozenset,
                               z: zipfile.ZipFile | None = None,
                               container_prefix: str = "") -> "_cs.CSStore | None":
    """Locate and parse the LaunchServices csstore file once; callers share
    this single parse. Returns None if the file isn't present or fails to
    parse (e.g. a corrupted/partial extraction) — never raises, matching
    this module's existing resilience convention for optional metadata
    sources."""
    entry = _find_launchservices_csstore(zip_names, container_prefix)
    if entry is None:
        return None
    _close = z is None
    _z = zipfile.ZipFile(zip_path, 'r') if _close else z
    try:
        raw = _z.open(entry).read()
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    finally:
        if _close:
            _z.close()
    try:
        return _cs.CSStore.from_bytes(raw)
    except Exception:
        return None


def _ls_string(store: "_cs.CSStore", key: int) -> str | None:
    try:
        return store.strings.get_string(key)
    except Exception:
        return None


def _guid_from_path(path: str | None) -> str | None:
    m = _GUID_RE.search(path or '')
    return m.group(0) if m else None


def _resolve_app_group_paths(store: "_cs.CSStore") -> dict:
    """{app_group_id: guid} from PropertyList records whose keys are ALL
    'group.'-prefixed — confirmed present as plain (non-NSKeyedArchiver)
    bplist blobs for both a single-group app (Threema) and a five-group
    app (WhatsApp — every declared group correctly paired with its own
    container path). See CLAUDE.md for the verification evidence."""
    out: dict = {}
    try:
        pl = store.get_table('PropertyList')
    except KeyError:
        return out
    for unit in pl.hashmap.values():
        d = unit.data
        if d[:8] != b'bplist00':
            continue
        try:
            result = plistlib.loads(d)
        except Exception:
            continue
        if not isinstance(result, dict) or not result:
            continue
        if not all(isinstance(k, str) and k.startswith('group.') for k in result):
            continue
        for gid, path in result.items():
            guid = _guid_from_path(path)
            if guid:
                out[gid] = guid
    return out


def _resolve_app_group_entitlements(store: "_cs.CSStore", bundle_record_data: bytes) -> list:
    """Every 'group.'-prefixed App Group id this bundle's own code-signing
    entitlements declare — read via the Bundle record's own cached
    entitlements PropertyList (offset 35*4 — see
    _extract_app_registry_from_launchservices), not by reading the app's
    compiled binary (a Mach-O tail-read approach was investigated and
    verified working, then found unnecessary once this was confirmed).
    This record type has a literal 4-byte 'lnch' prefix before its real
    bplist00 magic that the App-Group-PATH record type
    (_resolve_app_group_paths) does not — confirmed on real data. Some key
    names in the decoded dict come out as bplist string-sharing artifacts
    (e.g. 'Yb' instead of the real entitlement key name) — the *values*
    are unaffected, so this scans values for the 'group.' prefix rather
    than trusting any specific key name."""
    if len(bundle_record_data) < 36 * 4:
        return []
    key = struct.unpack_from('<I', bundle_record_data, 35 * 4)[0]
    try:
        pl = store.get_table('PropertyList')
        raw = pl.hashmap[key].data
    except (KeyError, struct.error):
        return []
    if raw[:4] == b'lnch':
        raw = raw[4:]
    try:
        result = plistlib.loads(raw)
    except Exception:
        return []
    groups = set()
    if isinstance(result, dict):
        for v in result.values():
            if isinstance(v, list):
                groups.update(x for x in v if isinstance(x, str) and x.startswith('group.'))
    return sorted(groups)


def _extract_app_registry_from_launchservices(store: "_cs.CSStore") -> list:
    """Walk the Bundle table, returning one dict per resolvable app:
    {bundle_id, display_name, team_id, bundle_container_path,
    data_container_path, app_group_ids}. Field offsets confirmed stable
    across three different real apps (WhatsApp, Signal, Discord) — see
    CLAUDE.md. A record that doesn't resolve a plausible bundle id
    (roughly 5% on real data — likely malformed/incomplete registrations)
    is skipped, not guessed. PluginKit extensions (e.g. a Share/Notification
    extension) show up as their OWN rows here, with their own bundle id
    (a dotted suffix of the host app's, e.g.
    'ch.threema.iapp.ThreemaShareExtension') — no separate handling
    needed; a caller wanting "every container for app X" matches on
    bundle_id == X OR bundle_id LIKE 'X.%'."""
    by_id: dict = {}
    try:
        bundle_table = store.get_table('Bundle')
        alias_table = store.get_table('Alias')
    except KeyError:
        return []
    for unit in bundle_table.hashmap.values():
        d = unit.data
        if len(d) < 100:
            continue
        try:
            bundle_alias_key = struct.unpack_from('<I', d, 0)[0]
            name_key        = struct.unpack_from('<I', d, 8)[0]
            bundle_id_key   = struct.unpack_from('<I', d, 12)[0]
            team_key        = struct.unpack_from('<I', d, 16)[0]
            data_alias_key  = struct.unpack_from('<I', d, 96)[0]
        except struct.error:
            continue
        bundle_id = _ls_string(store, bundle_id_key)
        if not bundle_id or '.' not in bundle_id or bundle_id[0].isdigit():
            continue  # not a plausible reverse-DNS bundle id
        bundle_path = (alias_table.hashmap[bundle_alias_key].data.decode('utf-8', 'replace')
                      if bundle_alias_key in alias_table.hashmap else None)
        data_path = (alias_table.hashmap[data_alias_key].data.decode('utf-8', 'replace')
                    if data_alias_key in alias_table.hashmap else None)
        row = {
            'bundle_id': bundle_id,
            'display_name': _ls_string(store, name_key),
            'team_id': _ls_string(store, team_key),
            'bundle_container_path': bundle_path,
            'data_container_path': data_path,
            'app_group_ids': _resolve_app_group_entitlements(store, d),
        }
        # Apple's own built-in apps are confirmed registered TWICE: once as
        # the real installed app (real Data container), once as an
        # always-present '/System/Library/AppPlaceholders/<Name>.app/' stub
        # (no data container) — this dedup keeps whichever entry actually
        # has a data_container_path, confirmed correct for all 33 real
        # duplicate pairs found on the iOS 17 test image, not guessed.
        existing = by_id.get(bundle_id)
        if existing is None or (not existing.get('data_container_path') and data_path):
            by_id[bundle_id] = row
    return list(by_id.values())


def _guid_map_from_app_registry_rows(rows: list) -> dict:
    """{guid: bundle_id} derived from _extract_app_registry_from_launchservices()'s
    output — lets the LaunchServices pass contribute to guid_to_bundle
    without a second file read/parse."""
    out = {}
    for r in rows:
        for path in (r.get('bundle_container_path'), r.get('data_container_path')):
            guid = _guid_from_path(path)
            if guid:
                out[guid] = r['bundle_id']
    return out


# ── Adapter ───────────────────────────────────────────────────────────────────

class FfsAdapter:
    """Encapsulates all format-specific behaviour for a single FFS extraction."""

    FORMAT_GRAYKEY    = "graykey"
    FORMAT_CELLEBRITE = "cellebrite"
    FORMAT_ZIP_EXTRAS = "zip_extras"   # Android zip with UT/UX extra fields, no msgpack

    def __init__(self, fmt: str, user_prefix: str, sys_prefix: str,
                 old_layout: bool = False) -> None:
        self.format      = fmt
        self.user_prefix = user_prefix   # e.g. 'filesystem2', 'private/var', or 'Dump'
        self.sys_prefix  = sys_prefix    # e.g. 'filesystem1' (Cellebrite only)
        self.old_layout  = old_layout    # True = old Cellebrite: keys include private/var/

    @property
    def inode_trusted(self) -> bool:
        """True when a nonzero (inode, devid) pair in ui_metadata reliably
        identifies ONE real file within this archive — POSIX guarantees
        (device, inode) is unique for any live file, so this is provable,
        not just empirically observed, PROVIDED the archive's own data
        never mixes two genuinely different devices/filesystems into one
        unpartitioned namespace with no device discriminator at all.

        GrayKey (iOS and Android): always — the IN zip-extra block carries
        both inode(8B) and devid(4B); confirmed on real archives that bare
        inode numbers alone DO collide across Android's several mount
        filesystems, but (inode, devid) together never did.

        Cellebrite: only new-layout (old_layout=False) — metadata2's own
        metadata.msgpack is loaded in isolation from metadata1 (the system
        partition), one real partition's worth of inodes only, confirmed
        collision-free on a real archive. Old-layout Cellebrite merges
        system+user into ONE metadata.msgpack with no device field at
        all — confirmed real collisions there (2,499 of 10,869 same-inode
        groups had mismatched file sizes on a real old-layout archive) —
        never trusted for that layout. FORMAT_ZIP_EXTRAS never has inode
        data to begin with.

        Used both for the File Browser's "Inode" column (display-only)
        and, added 2026-10-16 (direct request: "if we already know it has
        the same inode can we not shortcut the check[?] do not bother
        with the md5"), app/duplicate_scan.py's duplicate-detection
        shortcut — files already proven identical by (inode, devid) never
        need to be read or hashed at all."""
        if self.format == self.FORMAT_GRAYKEY:
            return True
        return self.format == self.FORMAT_CELLEBRITE and not self.old_layout

    # ── Detection ─────────────────────────────────────────────────────────────

    @classmethod
    def detect(cls, z: zipfile.ZipFile, names: frozenset | None = None) -> "FfsAdapter":
        """Inspect an open ZipFile and return the matching adapter.

        Pass *names* when a frozenset of entry names is already built — it
        saves a second full namelist scan on 500k-entry archives."""
        if _gk._is_graykey(z):
            return cls(cls.FORMAT_GRAYKEY, "private/var", "")
        if names is None:
            names = frozenset(z.namelist())
        # "Dump/" in the depth-1 set is any name starting with "Dump/"
        # (_prefix_set, made once; the scan of every name took ~1 s)
        if "Dump/" in _prefix_set(names, 1) and _gk._has_ut_extras(z):
            return cls(cls.FORMAT_ZIP_EXTRAS, "Dump", "")
        return cls.detect_from_names(names)

    @classmethod
    def detect_from_names(cls, zip_names: frozenset) -> "FfsAdapter":
        """Detect format from a set of zip entry names (no ZipFile required).

        Always returns a Cellebrite adapter — used by detect() once GrayKey
        and zip-extras have been ruled out."""
        user_prefix, old_layout = _detect_user_prefix(zip_names)
        return cls(
            cls.FORMAT_CELLEBRITE,
            user_prefix,
            _detect_system_prefix(zip_names),
            old_layout,
        )

    # ── Path resolution ───────────────────────────────────────────────────────

    def resolve(self, ui_path: str) -> str:
        """Map a ui_path (as stored in metadata) to its physical zip entry path.

        Always a plain prefix: the ui_path is the zip name minus the
        partition prefix, so no segment is rewritten. (Until 2026-11-02
        Cellebrite segments '<name>-<32+ hex>' were cut down to the hex part;
        on the real archives the zip holds the full name, so those files
        could not be read; ASSUMPTIONS.md A-7.)
        """
        if self.format == self.FORMAT_GRAYKEY:
            return "/" + ui_path

        if self.format == self.FORMAT_ZIP_EXTRAS:
            return f"{self.user_prefix}/{ui_path}"

        if self.old_layout:
            return f"{self.user_prefix}/private/var/{ui_path}"
        return f"{self.user_prefix}/{ui_path}"

    def ui_path_from_physical(self, physical: str) -> str | None:
        """The inverse of resolve(): the ui_path (folder tree / File Browser
        path) of a physical zip entry name, or None when the entry has no
        ui_path (outside the partition the tree shows, e.g. the old-layout
        iOS system partition, A-82). Not strip_display_prefix(), which
        gives the display form: on old-layout Cellebrite it keeps
        'private/var/', on GrayKey iOS it removes it, and the ui_path is
        the other way round in both (A-3)."""
        name = physical.rstrip('/')
        if self.format == self.FORMAT_GRAYKEY:
            return name[1:] if name.startswith('/') else name
        prefix = (f"{self.user_prefix}/private/var/" if self.old_layout
                  else f"{self.user_prefix}/")
        if not name.startswith(prefix):
            return None
        return name[len(prefix):] or None

    def is_ios_system_entry(self, physical: str) -> bool:
        """True for a zip entry in the iOS SYSTEM partition, which this app
        does not include (owner decision, ASSUMPTIONS.md A-82): not listed,
        not processed, not searched. Only meaningful for an iOS archive;
        callers check the platform (an Android archive has no such rule).
        - GrayKey: everything not under /private/var/.
        - Cellebrite, newer layout: everything under the system partition's
          own filesystemN/ (the user partition has its own).
        - Cellebrite, old layout: one filesystemN/ holds both, so everything
          in it that is not under private/var/.
        Entries of neither partition (Cellebrite's extra/KeychainDump,
        Log.txt, metadataN/) are not system entries."""
        name = physical.lstrip('/')
        if self.format == self.FORMAT_GRAYKEY:
            return not (name.startswith('private/var/')
                        or name.rstrip('/') in ('', 'private', 'private/var'))
        if self.format != self.FORMAT_CELLEBRITE:
            return False
        if not self.old_layout:
            return (self.sys_prefix != self.user_prefix
                    and name.startswith(self.sys_prefix + '/'))
        root = self.user_prefix + '/'
        if not name.startswith(root):
            return False
        rest = name[len(root):]
        return not (rest.startswith('private/var/')
                    or rest.rstrip('/') in ('', 'private', 'private/var'))

    # ── Candidate-path generators ─────────────────────────────────────────────

    def ui_path_for(self, path: str, zip_names=None) -> str:
        """Turn a location written the Cellebrite iOS way ('mobile/Library/SMS',
        'preferences') into this archive's real ui_path. Only GrayKey iOS
        differs: its ui_paths keep the 'private/var/' prefix Cellebrite drops,
        so 'mobile/...' becomes 'private/var/mobile/...' — but only when that
        path really exists in *zip_names* (physical names), which also leaves
        Android locations ('data/data/...') and anything already starting
        'private/' untouched. Without *zip_names* the path is returned as is.
        Added 2026-10-22: report paths built from 'mobile/...' matched nothing
        on GrayKey iOS (SMS attachments, Photos), so they could neither open
        nor link (ASSUMPTIONS.md A-41)."""
        path = path.strip('/')
        if (self.format != self.FORMAT_GRAYKEY or not path
                or path.startswith('private/') or zip_names is None):
            return path
        physical = f"/private/var/{path}"
        if physical in zip_names or physical + '/' in zip_names:
            return f"private/var/{path}"
        prefix = physical + '/'
        if any(n.startswith(prefix) for n in zip_names):
            return f"private/var/{path}"
        return path

    def user_candidates(self, *suffixes: str) -> list[str]:
        """Return ordered candidate zip paths for user-partition files.

        For each suffix the list covers the most-likely path first so that
        _read_plist_from_zip() finds the entry on the first hit.

        Old-layout Cellebrite archives store files under
        filesystemN/private/var/<suffix>, so both the plain and the
        private/var-infixed paths are tried."""
        candidates: list[str] = []
        if self.format == self.FORMAT_GRAYKEY:
            for s in suffixes:
                candidates.append(f"private/var/{s}")
                candidates.append(f"/private/var/{s}")
                candidates.append(s)
                candidates.append(f"/{s}")
        elif self.format == self.FORMAT_ZIP_EXTRAS:
            for s in suffixes:
                candidates.append(f"{self.user_prefix}/{s}")
                candidates.append(s)
        elif self.old_layout:
            for s in suffixes:
                candidates.append(f"{self.user_prefix}/private/var/{s}")
                candidates.append(s)
                candidates.append(f"/{s}")
        else:
            for s in suffixes:
                candidates.append(f"{self.user_prefix}/{s}")
                candidates.append(s)
                candidates.append(f"/{s}")
        return candidates

    def system_candidates(self, *suffixes: str) -> list[str]:
        """Return ordered candidate zip paths for system-partition files.

        GrayKey extractions do not have a separate system-partition prefix so
        bare and leading-slash paths are tried directly."""
        candidates: list[str] = []
        if self.format == self.FORMAT_ZIP_EXTRAS:
            for s in suffixes:
                candidates.append(f"{self.user_prefix}/{s}")
                candidates.append(s)
        elif self.format == self.FORMAT_GRAYKEY:
            for s in suffixes:
                candidates.append(s)
                candidates.append(f"/{s}")
        else:
            for s in suffixes:
                candidates.append(f"{self.sys_prefix}/{s}")
                candidates.append(s)
                candidates.append(f"/{s}")
        return candidates

    def is_android(self, folder_map: dict | None = None) -> bool:
        """Whether this archive is Android, not iOS.

        FORMAT_ZIP_EXTRAS is always Android. FORMAT_GRAYKEY and
        FORMAT_CELLEBRITE are BOTH genuinely ambiguous — confirmed on two
        separate real archives, not just GrayKey: "Android 14 CTF26
        Magnet" detects as FORMAT_GRAYKEY despite its own tool name, and
        "Android 15 CTF25 Cellebrite" — a real Android device — detects as
        plain FORMAT_CELLEBRITE (the same zip layout/prefix-detection
        heuristic Cellebrite uses for iOS, since a Cellebrite Android
        extraction apparently isn't distinguished by container_parents'
        old per-format branching at all). Disambiguated the same way
        regardless of which of these two formats it is: checking for
        Android's own `data/data` folder in the archive's already-built
        folder_map — confirmed absent from every real iOS archive checked
        (no legitimate iOS ui_path ever starts with `data/data`, an
        Android/Linux-specific convention). The single canonical
        definition of this check, shared by every caller that used to
        hand-roll its own equivalent (ffs-explorer.py's
        FastZipBrowser._is_android_archive, before it was fixed
        2026-09-16 to delegate here instead — that version only checked
        FORMAT_GRAYKEY, missing the FORMAT_CELLEBRITE case entirely too).
        *folder_map* is optional only because a few callers
        (ffs_metadata.py, at first-parse time) don't have one yet — no
        folder_map means this conservatively falls back to the
        pre-existing iOS-only assumption rather than guessing."""
        if self.format == self.FORMAT_ZIP_EXTRAS:
            return True
        if folder_map is not None:
            return 'data/data' in folder_map
        return False

    def container_parents(self, folder_map: dict | None = None) -> tuple[str, ...]:
        """Return ui_path prefixes for app container parent folders.

        Pass *folder_map* when available (every real caller has one) so a
        GrayKey- or Cellebrite-format ANDROID archive correctly gets
        Android's own `data/data` prefix instead of the iOS-only default
        below — see is_android()'s own docstring for why neither format
        alone can decide this."""
        if self.is_android(folder_map):
            return ("data/data",)
        pv = "private/var/" if self.format == self.FORMAT_GRAYKEY else ""
        return (
            pv + "mobile/Containers/Data/Application",
            pv + "mobile/Containers/Data/PluginKitPlugin",
            pv + "mobile/Containers/Shared/AppGroup",
        )

    def build_app_registry(self, zip_path: str, zip_names: frozenset,
                           z: zipfile.ZipFile | None = None) -> tuple[list, dict]:
        """Build app_registry rows AND a {guid: bundle_id} map from the
        LaunchServices csstore (see the module-level _extract_app_registry_from_launchservices
        etc. above) — a single central file, independent of the
        per-container metadata plists _build_guid_bundle_map() reads,
        confirmed on real casework to sometimes be missing on GrayKey
        extractions. Android (FORMAT_ZIP_EXTRAS) has no LaunchServices
        csstore and no GUID indirection to resolve at all — returns
        ([], {}) immediately. Also returns ([], {}) if the csstore file
        isn't present in this archive or fails to parse — never raises;
        this is a bonus source, not a required one. Call this AFTER
        build_ui_metadata(), not instead of it — this method computes its
        own container-path prefix independently rather than requiring
        build_ui_metadata's internal call sequence to change."""
        if self.format == self.FORMAT_ZIP_EXTRAS:
            return [], {}
        if self.format == self.FORMAT_GRAYKEY:
            container_prefix = "/private/var/mobile/Containers/"
        else:
            pv = "private/var/" if self.old_layout else ""
            container_prefix = f"{self.user_prefix}/{pv}mobile/Containers/"
        store = _load_launchservices_store(zip_path, zip_names, z=z,
                                           container_prefix=container_prefix)
        if store is None:
            return [], {}
        rows = _extract_app_registry_from_launchservices(store)
        guid_map = _guid_map_from_app_registry_rows(rows)
        group_paths = _resolve_app_group_paths(store)
        # Shared/AppGroup folder GUIDs too, so a group whose metadata plist
        # couldn't be read still gets its name (the plist's
        # MCMMetadataIdentifier IS the group id). Checked 2026-10-23: all
        # 307 groups on three real iOS archives (GrayKey IOS18, Cellebrite
        # IOS17 and CTF23) match their plist, 0 differ.
        for gid, guid in group_paths.items():
            guid_map.setdefault(guid, gid)
        for r in rows:
            r['app_group_paths'] = {gid: group_paths[gid] for gid in r['app_group_ids']
                                    if gid in group_paths}
        return rows, guid_map

    def container_bundle_id(self, child_path: str, guid_map: dict) -> str | None:
        """Resolve one container_parents() child to its bundle/package id.

        Android's data/data/<package> layout needs no indirection — the
        folder name already *is* the package id. iOS containers are
        GUID-named; resolve through the guid->bundle map built at
        metadata-parse time. Checks the child_path's OWN 'data/data/'
        prefix directly, not self.format == FORMAT_ZIP_EXTRAS alone —
        that alone misses a GrayKey-format ANDROID archive (FORMAT_GRAYKEY
        is genuinely ambiguous between iOS/Android, see is_android()'s own
        docstring); the child_path itself already carries an unambiguous
        signal no format check is needed for, since only Android's own
        container layout ever produces a 'data/data/' prefix regardless of
        which tool acquired it."""
        name = child_path.rsplit('/', 1)[-1]
        if self.format == self.FORMAT_ZIP_EXTRAS or child_path.startswith('data/data/'):
            return name
        return guid_map.get(name)

    def bundle_id_for_path(self, path: str, guid_map: dict, folder_map: dict | None = None,
                           parents: tuple | None = None) -> str | None:
        """Resolve the owning app's bundle/package id for an arbitrary path
        that falls under one of container_parents(), or None if it doesn't.
        Pass folder_map when available — see container_parents()'s own
        docstring for why a GrayKey-format Android archive needs it.
        *parents*: container_parents(folder_map), when the caller kept it
        (asked per row, the Android check's folder lookup made a date
        filter over a big selection freeze the window, B-98)."""
        for parent in (parents if parents is not None else self.container_parents(folder_map)):
            prefix = parent + '/'
            if path.startswith(prefix):
                child_name = path[len(prefix):].split('/', 1)[0]
                return self.container_bundle_id(f'{parent}/{child_name}', guid_map)
        return None

    def canonical_app_path(self, ui_path: str, guid_map: dict,
                           folder_map: dict | None = None,
                           parents: tuple | None = None) -> str:
        """Return *ui_path* with its app-container GUID segment (if any)
        replaced by the resolved bundle/package id, keeping the rest of
        the path shape identical — e.g. "mobile/Containers/Data/
        Application/<GUID>/Library/foo" becomes ".../Application/
        com.example.app/Library/foo". Returns *ui_path* UNCHANGED if it
        doesn't fall under one of container_parents()'s prefixes, or the
        GUID can't be resolved — safe to call on ANY path unconditionally.

        Added 2026-10-10, direct correction: a raw GUID-based path is
        specific to ONE install/case (a reinstall of the same app gets a
        new GUID) — any list meant to be shared/compared ACROSS cases
        (user_media_ignore_list.py, embedded_media_skip_list.py) must
        store and match this canonical form, never the raw ui_path, for
        anything under an app container. Confirmed via real evidence,
        not just theory: a real stored user_media_ignore_list.json entry
        was found to be exactly this bug — a bare install-specific GUID
        that will never match again once that GUID stops existing.
        Android needs no equivalent: container_bundle_id() already
        returns the package name directly for an Android path (no GUID
        indirection exists there at all), so this is naturally a no-op
        for Android paths too — one function, safe for both platforms."""
        # *parents*: container_parents(folder_map), when the caller asks for
        # many paths (asked per path, the skip list's Add check froze the
        # window 1.4 s on IOS17, v0.50.150 test).
        for parent in (parents if parents is not None else self.container_parents(folder_map)):
            prefix = parent + '/'
            if ui_path.startswith(prefix):
                rest = ui_path[len(prefix):]
                child_name, sep, relative = rest.partition('/')
                bundle_id = self.container_bundle_id(f'{parent}/{child_name}', guid_map)
                if bundle_id:
                    return f'{parent}/{bundle_id}{sep}{relative}'
                return ui_path
        return ui_path

    def _rule_prefixes(self, getter) -> list[str]:
        """Shared plumbing for scan_folders()/scan_excludes()/
        media_folders(): pull canonical prefixes from scan_rules.py
        for whichever platform(s) this archive's format could hold, and
        apply prefix_shortcut() to the iOS ones for a GrayKey case. See
        scan_rules.py's own docstring for why GrayKey unions BOTH
        platforms rather than trying to pick one — the format alone is
        genuinely ambiguous between iOS/Android, and a non-matching
        prefix is harmless (it just never matches any real path)."""
        if self.format == self.FORMAT_ZIP_EXTRAS:
            return list(getter('android'))
        ios = [self.prefix_shortcut(p) for p in getter('ios')]
        if self.format == self.FORMAT_GRAYKEY:
            return ios + list(getter('android'))
        return ios

    def scan_folders(self) -> list[str]:
        """Return the base in-scope folder prefixes for this format —
        the shared foundation for header-scan tiers 1/2, nested-archive
        discovery, and the embedded sqlite/plist sweep. Paired with
        scan_excludes(): every one of those three features must treat a
        path as in-scope only if it matches a scan_folders() prefix AND
        does not match a scan_excludes() one. See scan_rules.py."""
        import scan_rules
        return self._rule_prefixes(scan_rules.include_prefixes)

    def scan_excludes(self) -> list[str]:
        """Subfolders of scan_folders() confirmed to hold no real user
        data — see scan_rules.py's own docstring for the full reasoning
        (a denylist, not an allowlist: an unrecognized subfolder stays
        in scope rather than being silently dropped)."""
        import scan_rules
        return self._rule_prefixes(scan_rules.exclude_prefixes)

    def embedded_media_excludes(self) -> list[str]:
        """Subfolders carved OUT of the embedded sqlite/plist sweep
        specifically, on top of scan_excludes() — a folder can stay in
        scope for header-scan/nested-archive-discovery while being
        excluded here because parsing every sqlite/plist inside it was
        judged too expensive for the value found. See scan_rules.py's
        embedded_media_excludes()."""
        import scan_rules
        return self._rule_prefixes(scan_rules.embedded_media_excludes)

    def user_media_folders(self) -> list[str]:
        """Folder prefixes the "User Media" view looks in: the same folders
        as the header scan, zips and the embedded-media sweep
        (scan_folders(); owner, 2026-12-12: "i need the media user folder
        and the standard folders to match"). Their scan_excludes() and the
        shared ignore list (ignore_test) are taken out by the caller."""
        return self.scan_folders()

    def media_folders(self) -> list[str]:
        """The folders that ARE media folders (DCIM, PhotoData, Android's
        data/media): where the "Selected Only" tree stops opening folders."""
        import scan_rules
        return self._rule_prefixes(scan_rules.media_folder_prefixes)

    # ── The shared ignore list (user_media_ignore_list.py) ───────────────────
    # One list for the header scan, zips, the embedded-media sweep, User Media
    # and Web Cache Media (owner, 2026-12-12: "ignore app folder that have
    # irelevent images such as netflix and iplayer"). Its entries are stored
    # with an app's bundle id in place of its container GUID (A-34), so they
    # are resolved to this case's own paths once, here, and every stage asks
    # the same question. The case's GUID map travels with the adapter
    # (set_guid_map), so a stage in another process resolves it the same way.

    guid_to_bundle: dict = None
    _ignore_cache = None          # (key, test)

    def set_guid_map(self, guid_to_bundle: dict | None, folder_map: dict | None = None) -> None:
        """Remember this case's container GUID -> bundle id map (and whether
        it is Android, from *folder_map*) for ignore_test()."""
        self.guid_to_bundle = dict(guid_to_bundle or {})
        self._parents = tuple(self.container_parents(folder_map)) if folder_map is not None else None
        self._ignore_cache = None

    def _container_parents_known(self) -> tuple:
        parents = getattr(self, '_parents', None)
        return parents if parents is not None else tuple(self.container_parents(None))

    def ignore_test(self, entries: list | None = None, keep: bool = True):
        """A function path -> True when *path* is on the shared ignore list
        (exact file, anything inside a folder entry, or a '*' pattern, as
        user_media_ignore_list.is_ignored), checked against both the path
        and its bundle-id form; None when the list is empty. Built once per
        list and GUID map. *keep* False: build it without replacing the
        kept one (a one-off test of some entries, e.g. counting each)."""
        import user_media_ignore_list
        if entries is None:
            entries = user_media_ignore_list.load()
        entries = tuple(entries)
        if not entries:
            return None
        guid = self.guid_to_bundle or {}
        key = (entries, len(guid), id(self.guid_to_bundle))
        cache = self._ignore_cache
        if cache is not None and cache[0] == key:
            return cache[1]
        parents = self._container_parents_known()
        starts = tuple(p + '/' for p in parents)
        is_ignored = user_media_ignore_list.is_ignored
        variants = set()
        for e in entries:
            variants.add(e)
            variants.add(self.prefix_shortcut(e))
        matchable = tuple(sorted(variants))

        def test(path: str) -> bool:
            if is_ignored(path, matchable):
                return True
            if guid and path.startswith(starts):
                canon = self.canonical_app_path(path, guid)
                return canon != path and is_ignored(canon, matchable)
            return False
        if keep:
            self._ignore_cache = (key, test)
        return test

    def __getstate__(self):
        state = dict(self.__dict__)
        state.pop('_ignore_cache', None)    # a closure: rebuilt where it is used
        return state

    def archive_discovery_folders(self) -> list[str]:
        """Paths to scan for archive discovery. Historically a separate,
        narrower, hand-maintained list from scan_folders() — confirmed
        2026-10-10 that the difference was accidental drift (it was
        missing Biome/Media/ContactsMetadata/Passes/Caches that
        scan_folders() already had), not intentional, so this is now
        just scan_folders() itself."""
        return self.scan_folders()

    def strip_display_prefix(self, path: str) -> str:
        """Strip the archive-format prefix for display.

        Removes the physical zip prefix (e.g. 'filesystem2/' or '/private/var/')
        so the path starts from the user-partition root."""
        p = path.lstrip('/').removeprefix(self.user_prefix + '/')
        if self.format == self.FORMAT_GRAYKEY:
            p = p.removeprefix('private/var/')
        return p

    def prefix_shortcut(self, path: str) -> str:
        """Add the format-appropriate prefix to a bare shortcut path.

        GrayKey iOS ui_paths start with 'private/var/'; shortcut definitions
        omit this prefix for readability, so it must be re-added at use time."""
        if self.format == self.FORMAT_GRAYKEY and not path.startswith('private/'):
            return 'private/var/' + path
        return path

    # ── Metadata loading ──────────────────────────────────────────────────────

    def load_metadata(self, zip_path: str, z: zipfile.ZipFile) -> dict:
        """See _load_metadata_raw; adds the "capture" field for paths the
        zip stores more than once (zip_cd_cache.annotate_captures, A-72)."""
        meta = self._load_metadata_raw(zip_path, z)
        annotate_captures(meta)
        return meta

    def _load_metadata_raw(self, zip_path: str, z: zipfile.ZipFile) -> dict:
        """Return the raw metadata dict for this extraction.

        For GrayKey the metadata is parsed from the zip's extra fields.
        For Cellebrite it is unpacked from metadata2/metadata.msgpack.
        In both cases the returned keys are ui_paths with the
        '/private/var/' prefix stripped."""
        if self.format == self.FORMAT_GRAYKEY:
            raw = _gk.extract_metadata(zip_path, z)
            return {k.lstrip("/"): v for k, v in raw.items()}
        if self.format == self.FORMAT_ZIP_EXTRAS:
            # Central directory ZipInfo objects are already in memory — no
            # local-header seeks needed.  atime and ctime are always zero in
            # this format; mtime is read from the UT extra block (already in
            # f.extra) and file_size comes straight from the ZipInfo.
            slash      = self.user_prefix.rstrip('/') + '/'
            slash_len  = len(slash)
            _unpack    = struct.unpack_from
            _S_TO_NS   = _gk._S_TO_NS
            _find_block = _gk._find_block
            _TAG_UT    = _gk._TAG_UT
            result = {}
            for i, f in enumerate(z.infolist()):
                if i % _YIELD_EVERY == 0:
                    time.sleep(0)
                if f.filename.endswith('/'):
                    continue
                name = f.filename.rstrip('/')
                if not name.startswith(slash):
                    continue
                ui_path = name[slash_len:]
                if not ui_path:
                    continue
                # Fast path: UT block is almost always the first extra field in
                # Cellebrite Android zips — check tag bytes directly before
                # falling back to the full TLV scan.
                extra = f.extra
                if (len(extra) >= 9
                        and extra[0] == 0x55 and extra[1] == 0x54  # tag 0x5455 = UT
                        and extra[4] & 1):                          # mtime flag
                    mtime = _unpack('<I', extra, 5)[0] * _S_TO_NS
                else:
                    ut = _find_block(extra, _TAG_UT)
                    mtime = (_unpack('<I', ut, 1)[0] * _S_TO_NS
                             if ut and len(ut) >= 5 and (ut[0] & 1) else 0)
                result[ui_path] = {
                    'atime': 0, 'btime': 0, 'ctime': 0, 'mtime': mtime,
                    'uid': 0, 'gid': 0, 'inode': 0,
                    'links': None, 'mode': None, 'prot': None,
                    'size': f.file_size,
                    'xattr': {},
                }
            return result
        else:
            pre = getattr(self, '_preloaded_metadata', None)
            for candidate in ("metadata2/metadata.msgpack", "metadata1/metadata.msgpack"):
                if pre is not None and pre[0] == candidate:
                    # read and checked before the index existed
                    # (ffs_metadata.preload_metadata): the same bytes, unpacked
                    raw = pre[1]
                    if self.old_layout:
                        return {k.removeprefix("private/var/"): v for k, v in raw.items()}
                    return raw
                try:
                    with z.open(candidate) as f:
                        # Single GIL hold for the whole unpack (~1-2 s for a large
                        # archive): a top-level msgpack map cannot be chunk-decoded
                        # without changing the metadata format.  The dominant path
                        # avoids this via subprocess parse + chunked snapshot.
                        raw = msgpack.unpack(f)
                except KeyError:
                    continue
                if self.old_layout:
                    # Strip the 'private/var/' prefix so ui_paths are bare
                    # (matching new-layout Cellebrite and GrayKey)
                    return {k.removeprefix("private/var/"): v for k, v in raw.items()}
                return raw
            raise KeyError("metadata.msgpack not found in metadata1/ or metadata2/")

    # ── Unified metadata builder ──────────────────────────────────────────────

    def build_zip_entries(self, zip_names: frozenset) -> dict[str, str]:
        """Map ui_path → physical zip entry name for every user-partition entry.

        Strips the format prefix (e.g. 'filesystem2/') and optionally the
        old-layout 'private/var/' infix.  Called by ZipMetadataWorker when a
        local .zcd cache is available so the scan runs over in-memory data
        rather than requiring a network seek.

        Old layout: only entries under filesystemN/private/var/. The system
        partition shares that filesystemN/ and is not included (A-82); it
        used to be listed with paths resolve() could not find (IOS17:
        356,567 entries, System/, Applications/, usr/...).
        """
        prefix    = self.user_prefix + '/'
        old_strip = (prefix + 'private/var/') if self.old_layout else None
        # The order of the result is the order of the file list. Given in
        # archive order (a dict of the names, as the parse passes), it is
        # kept; a set has no order of its own (it changes with Python's hash
        # seed from one run to the next), so it is sorted.
        if isinstance(zip_names, (set, frozenset)):
            zip_names = sorted(zip_names)

        result: dict[str, str] = {}
        for i, entry in enumerate(zip_names):
            if i % _YIELD_EVERY == 0:
                time.sleep(0)  # runs in the worker QThread — yield the GIL
            phys = entry.rstrip('/')
            if not phys.startswith(prefix):
                continue
            if old_strip and not phys.startswith(old_strip):
                continue    # the system partition (A-82)
            ui_path = (phys.removeprefix(old_strip) if old_strip
                       else phys.removeprefix(prefix))
            if ui_path:
                result[ui_path] = phys
        return result

    def build_ui_metadata(
        self,
        zip_path: str,
        zip_names: frozenset,
        z: zipfile.ZipFile | None = None,
        status_cb=None,
        guid_to_bundle: dict | None = None,
        zip_entries: dict | None = None,
    ) -> tuple[dict, dict, frozenset | None]:
        """Return (ui_metadata, guid_to_bundle, zip_ui_paths).

        ui_metadata      — {ui_path: metadata_dict} ready for the folder tree.
        guid_to_bundle   — {guid: bundle_id}; empty for non-Cellebrite formats.
        zip_ui_paths     — frozenset of ui_paths that have a physical zip entry
                           (None when the metadata dict is the sole source).
        """
        def _emit(msg):
            if status_cb:
                status_cb(msg)

        assert z is not None

        # ── GrayKey iOS / Cellebrite Android (zip-extras) ────────────────────
        if self.format in (self.FORMAT_GRAYKEY, self.FORMAT_ZIP_EXTRAS):
            if self.format == self.FORMAT_GRAYKEY:
                _emit("Graykey archive detected — extracting metadata...")
                _ios_containers = "/private/var/mobile/Containers/"
                _is_gk_ios = any(n.startswith(_ios_containers) for n in zip_names)
                if not _is_gk_ios:
                    guid_to_bundle = {}
                elif guid_to_bundle is None:
                    _emit("Mapping Bundle IDs to GUIDs...")
                    guid_to_bundle = _build_guid_bundle_map(
                        zip_path, zip_names, z=z,
                        container_prefix=_ios_containers)
                else:
                    _emit("Bundle ID map loaded from cache.")
            else:
                _emit("Cellebrite Android archive detected — reading metadata...")
                guid_to_bundle = {}
            ui_metadata = self.load_metadata(zip_path, z)
            if self.format == self.FORMAT_GRAYKEY and _is_gk_ios:
                # The iOS system partition is not included (A-82): GrayKey
                # iOS zips carry a few hundred files of it (IOS18 CTF25: 271
                # of 148,120 entries, e.g. Applications/MobileSMS.app/...).
                ui_metadata = {k: v for k, v in ui_metadata.items()
                               if not self.is_ios_system_entry(k)}
            annotate_captures(ui_metadata)
            return ui_metadata, guid_to_bundle, frozenset(ui_metadata.keys())

        # ── Cellebrite iOS ────────────────────────────────────────────────────
        if guid_to_bundle is None:
            _emit("Mapping Bundle IDs to GUIDs...")
            _pv = "private/var/" if self.old_layout else ""
            _cpfx = f"{self.user_prefix}/{_pv}mobile/Containers/"
            guid_to_bundle = _build_guid_bundle_map(zip_path, zip_names, z=z,
                                                    container_prefix=_cpfx)
        else:
            _emit("Bundle ID map loaded from cache.")

        _emit("Reading metadata.msgpack...")
        raw_data = self.load_metadata(zip_path, z)

        # Pass 1 — discover: the zip central directory is the single source of
        # truth for what exists.  Directory records (entry[-1]=='/') are normalised
        # by stripping the trailing slash so they contribute folder metadata from
        # the msgpack just like file entries do.
        if zip_entries is not None:
            _zip_entries = zip_entries
        else:
            _emit(f"Scanning user partition ({self.user_prefix})…")
            _zip_entries = self.build_zip_entries(zip_names)

        zip_ui_paths = frozenset(_zip_entries)

        # Pass 2 — enrich: msgpack is a read-only lookup; it never introduces new
        # keys.  Anything in the msgpack but absent from the zip simply doesn't
        # exist as far as the browser is concerned — no "Not in Zip" entries.
        _emit("Merging zip and msgpack metadata…")
        ui_metadata: dict = {}
        for i, ui_path in enumerate(_zip_entries):
            if i % _YIELD_EVERY == 0:
                time.sleep(0)
            ui_metadata[ui_path] = raw_data.get(ui_path) or {}

        annotate_captures(ui_metadata)
        return ui_metadata, guid_to_bundle, zip_ui_paths
