#!/usr/bin/env python3

#!/usr/bin/env python3
# Based on gkls.py by slo-sleuth
# https://github.com/slo-sleuth/gkls/blob/master/gkls.py
# Original work Copyright (c) [year] slo-sleuth, MIT Licence

"""
graykey.py — extract metadata from a Graykey full_files zip into a
Cellebrite-compatible structure, optionally saved as msgpack.

The UT/UX/inode extra-field parsers here are also used by FfsAdapter for
Cellebrite Android zips (format detection via _has_ut_extras, and mtime
from the UT block — the only timestamp that format carries).

Schema (keyed by full entry path, no leading slash):
    {
        "path/to/entry": {
            "atime": <nanoseconds int>,
            "btime": <nanoseconds int>,
            "ctime": <nanoseconds int>,
            "mtime": <nanoseconds int>,
            "uid":   int,
            "gid":   int,
            "inode": int,
            "devid": int,    # 0 when the IN block is absent or too short to carry it
            "links": None,   # not stored in Graykey
            "mode":  None,   # not stored in Graykey
            "prot":  None,   # not stored in Graykey
            "size":  int,
            "xattr": { "key": bytes, ... }
        }
    }

Dependency: msgpack
"""

import zipfile
from pathlib import Path
import struct
from struct import Struct

import msgpack

# Extra-field block tags (little-endian 16-bit IDs)
_TAG_UT     = 0x5455   # Unix Timestamp  — flags + mtime/atime/ctime/btime
_TAG_UX     = 0x7875   # Info-ZIP Unix   — version + uid_sz + uid + gid_sz + gid
_TAG_IN     = 0x4e49   # Inode number    — inode(Q) + devID(L) + ...
_TAG_GK     = 0x4b47   # Graykey block (newer)  — tag bytes b'GK'
_TAG_GK_OLD = 0x0004   # Graykey block (older)  — original format tag
# Acquisition-time hashes of the file's content, one block per algorithm
# GrayKey was set to record (ASSUMPTIONS.md A-73). Real values only in the
# CENTRAL DIRECTORY copy (what this module parses — f.extra); the local
# header copy is an all-zero placeholder, since GrayKey streams the file
# before it knows the hash, and repeats the values after the data in the
# data-descriptor trailer. Folders carry none.
_TAG_S2     = 0x3253   # b'S2' — SHA-256 (32 bytes)
_TAG_S1     = 0x3153   # b'S1' — SHA-1   (20 bytes)
_TAG_MD     = 0x444d   # b'MD' — MD5     (16 bytes)
_HASH_TAGS  = {_TAG_S2: ('sha256', 32), _TAG_S1: ('sha1', 20), _TAG_MD: ('md5', 16)}

_ST_TLV = Struct('<HH')   # block tag + length
_ST_U32 = Struct('<I')    # single uint32 (xattr count / length)

_S_TO_NS = 1_000_000_000

# Bind unpack_from methods to locals — avoids attribute lookup per call
_unpack_tlv = _ST_TLV.unpack_from
_unpack_u32 = _ST_U32.unpack_from


def _find_block(extra: bytes, tag: int) -> bytes | None:
    """Scan the extra field TLV chain and return the data payload for *tag*, or None."""
    off = 0
    while off + 4 <= len(extra):
        t, length = _unpack_tlv(extra, off)
        off += 4
        if t == tag:
            return extra[off:off + length]
        off += length
    return None


def _valid_recorded_hash(value: bytes | None, size: int) -> bool:
    return value is not None and len(value) == size and bool(value.strip(b'\0'))


def recorded_sha256(extra: bytes) -> bytes | None:
    """Read the acquisition hash from a GrayKey central-directory extra field."""
    value = _find_block(extra, _TAG_S2)
    return value if _valid_recorded_hash(value, 32) else None


def _find_gk_block(extra: bytes) -> bytes | None:
    """Return the Graykey block data, checking both the new and old tag."""
    return _find_block(extra, _TAG_GK) or _find_block(extra, _TAG_GK_OLD)


def _is_graykey(z: zipfile.ZipFile) -> bool:
    for info in z.infolist()[:20]:
        if _find_gk_block(info.extra) is not None:
            return True
    return False


def _parse_xattrs(extra: bytes, off: int) -> dict:
    count = _unpack_u32(extra, off)[0]
    off  += 4
    xattrs = {}
    for _ in range(count):
        length = _unpack_u32(extra, off)[0]
        off   += 4
        chunk  = extra[off:off + length]
        off   += length
        null   = chunk.find(b'\x00')
        if null == -1:
            continue  # malformed entry — skip
        xattrs[chunk[:null].decode()] = chunk[null + 1:]
    return xattrs


def _parse_entry(f: zipfile.ZipInfo, extra: bytes | None = None) -> dict:
    if extra is None:
        extra = f.extra

    # Single-pass TLV scan — collect all needed blocks in one traversal
    # instead of calling _find_block separately for each tag.
    ut = ux = in_block = gk = None
    hashes = {}
    off = 0
    _unpack_tlv_local = _unpack_tlv
    while off + 4 <= len(extra):
        t, length = _unpack_tlv_local(extra, off)
        off += 4
        if   t == _TAG_UT:
            ut       = extra[off:off + length]
        elif t == _TAG_UX:
            ux       = extra[off:off + length]
        elif t == _TAG_IN:
            in_block = extra[off:off + length]
        elif t == _TAG_GK or t == _TAG_GK_OLD:
            gk       = extra[off:off + length]
        elif t in _HASH_TAGS:
            key, want = _HASH_TAGS[t]
            value = extra[off:off + length]
            # Wrong length or an all-zero placeholder = not recorded.
            if length == want and _valid_recorded_hash(value, want):
                hashes[key] = value.hex()
        off += length

    # UT block: flags(1B) then up to 4 × uint32 timestamps, each present only
    # if the corresponding flag bit is set.  The central-directory copy of UT
    # only carries flags + mtime (5 bytes); the local-file-header copy carries
    # all timestamps that are flagged.  We parse flag-by-flag so both forms work.
    mtime = atime = ctime = btime = 0
    no_ut = ut is None
    if ut is not None and len(ut) >= 1:
        flags = ut[0]
        off   = 1
        if (flags & 1) and off + 4 <= len(ut):
            mtime = struct.unpack_from('<I', ut, off)[0]; off += 4
        if (flags & 2) and off + 4 <= len(ut):
            atime = struct.unpack_from('<I', ut, off)[0]; off += 4
        if (flags & 4) and off + 4 <= len(ut):
            ctime = struct.unpack_from('<I', ut, off)[0]; off += 4
        if (flags & 8) and off + 4 <= len(ut):   # GrayKey btime extension
            btime = struct.unpack_from('<I', ut, off)[0]
    # No UT block: no time (A-10). The zip's DOS time is NOT used: on the
    # images checked it is the phone's local wall clock, not UTC (Q5), so
    # it would be shifted by the device's offset. GrayKey writes UT on
    # every entry, so a missing one means something is wrong with the
    # archive; the entry is marked (no_ut) and counted in a warning.

    # UID/GID from UX block: version(1B) uid_sz(1B) uid(uid_sz B) gid_sz(1B) gid(gid_sz B)
    if ux is not None:
        uid_sz  = ux[1]
        uid     = int.from_bytes(ux[2:2 + uid_sz], 'little')
        gid_off = 2 + uid_sz
        gid     = int.from_bytes(ux[gid_off + 1:gid_off + 1 + ux[gid_off]], 'little')
    else:
        uid = gid = 0

    # Inode from IN block: inode(Q=8B) + devID(L=4B) + additional fields (ignored).
    # devID distinguishes real same-file duplicates from coincidental inode-number
    # reuse across Android's separate mount filesystems — confirmed via real
    # archives: inode numbers alone collide between unrelated files on different
    # devices, but (inode, devID) together never did across sampled real duplicates.
    inode = int.from_bytes(in_block[:8], 'little') if in_block is not None else 0
    devid = (int.from_bytes(in_block[8:12], 'little')
             if in_block is not None and len(in_block) >= 12 else 0)

    # Graykey block: version(1B) flags(1B) [prot_class(4B)] [xattrs]
    xattrs = {}
    if gk is not None and len(gk) >= 2:
        gver, gflag = gk[0], gk[1]
        if gver != 1:
            raise ValueError(f'Unsupported Graykey version {gver} in {f.filename!r}')
        off = 2  # past version + flags bytes within gk data
        if gflag & 1:
            off += 4  # skip data protection class
        if gflag & 2:
            xattrs = _parse_xattrs(gk, off)

    entry = {
        'atime': atime * _S_TO_NS,
        'btime': btime * _S_TO_NS,
        'ctime': ctime * _S_TO_NS,
        'mtime': mtime * _S_TO_NS,
        'uid':   uid,
        'gid':   gid,
        'inode': inode,
        'devid': devid,
        'links': None,
        'mode':  None,
        'prot':  None,
        'size':  f.file_size,
        'xattr': xattrs,
    }
    if hashes:
        entry.update(hashes)   # 'sha256' / 'sha1' / 'md5', lowercase hex
    if no_ut:
        entry['no_ut'] = True
    return entry


def missing_ut_warning(n: int):
    """The banner text when *n* entries have no UT block, or None."""
    if not n:
        return None
    return (f"⚠ {n:,} file(s) in this GrayKey archive have no UT time block, which "
            f"GrayKey normally writes on every file: their times are shown as ---. "
            f"The zip's DOS time was not used, because it is the phone's local time, not "
            f"UTC. Something may be wrong with this extraction: check it against the "
            f"acquisition tool's own report.")


def missing_ut_short(n: int):
    """missing_ut_warning()'s few words for the header row, or None."""
    return f"⚠ {n:,} file(s) with no UT time" if n else None


def _has_ut_extras(z: zipfile.ZipFile) -> bool:
    """Return True if the first entries carry UT extra-field blocks (Unix timestamps)."""
    for info in z.infolist()[:20]:
        if _find_block(info.extra, _TAG_UT) is not None:
            return True
    return False


def extract(zip_path: str, z: zipfile.ZipFile | None = None) -> dict:
    """
    Parse a Graykey full_files zip. Returns a Cellebrite-compatible metadata
    dict keyed by full entry path (no leading slash).

    If *z* is an already-open ZipFile it is used directly (no second open).
    Raises TypeError if not a valid zip or not a Graykey archive.
    """
    if z is not None:
        return {f.filename.rstrip('/'): _parse_entry(f) for f in z.infolist()}
    if not zipfile.is_zipfile(zip_path):
        raise TypeError(f'{zip_path!r} is not a valid zip file')
    with zipfile.ZipFile(zip_path, 'r') as z:
        if not _is_graykey(z):
            raise TypeError(f'{zip_path!r} does not appear to be a Graykey archive')
        return {f.filename.rstrip('/'): _parse_entry(f) for f in z.infolist()}


def save(metadata: dict, out_path: str) -> None:
    """Serialise metadata dict to a msgpack file (used by the CLI mode below)."""
    with open(out_path, 'wb') as fh:
        fh.write(msgpack.packb(metadata, use_bin_type=True))


def extract_metadata(zip_path: str, z: zipfile.ZipFile | None = None) -> dict:
    """
    Parse a Graykey archive and return the metadata dict in memory.
    Nothing is written to disk — evidence-derived data must not be
    left as residual files subject to data-retention obligations (e.g. MoPI).

    If *z* is an already-open ZipFile it is used directly (no second open).
    """
    return extract(zip_path, z)


if __name__ == '__main__':
    import sys

    if len(sys.argv) < 2:
        print('Usage: graykey.py <zip> [output.msgpack]')
        sys.exit(1)

    zip_path = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else str(Path(zip_path).with_suffix('.msgpack'))

    print(f'Extracting: {zip_path}')
    data = extract(zip_path)
    save(data, out_path)
    print(f'Saved {len(data)} entries → {out_path}')
