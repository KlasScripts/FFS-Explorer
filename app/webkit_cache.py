"""webkit_cache.py — decode WebKit NetworkCache records (iOS Safari's HTTP cache).

Version 16 and 17 share the record layout below; the folder moved on
iOS 27.2 (see KNOWN_VERSIONS).

Qt-free. Reads one record file at a time from a folder already extracted from
the archive; never touches the archive itself.

Where: <Safari container>/Library/Caches/WebKit/NetworkCache/Version 16/
  Records/<partition hash>/Resource/<key hash>        one cached response
  Records/<partition hash>/Resource/<key hash>-blob   its body, when not inline
  Records/<partition hash>/SubResources/<key hash>    subresource lists (not decoded)
  Blobs/<sha1>                                        shared body store (the -blob
                                                      files are links to these)

Record layout (Version 16), read from the Josh Hickman iOS 17 image
(2026-11-30, all 452 Resource records decoded with every byte accounted for):
  u32 version (16)
  key: partition (string), type (string, "Resource"), identifier (the URL,
       string), range (string or null), key hash (20 bytes),
       partition hash (20 bytes; equals the Records/<partition hash> folder)
  f64 time stamp (Unix seconds: when the response was stored)
  header hash (20), u64 header size
  body hash (20), u64 body size
  u8 body inline (1 = body at the end of this file, 0 = in <record>-blob)
  20 bytes not interpreted
  header (header size bytes: the stored response: URL, MIME type, text
       encoding, HTTP version, headers)
  body (body size bytes) when inline
String: u32 length (0xFFFFFFFF = null), u8 is-8-bit, then length bytes
(Latin-1) or length*2 bytes (UTF-16LE).

What the fields mean, and what they do not:
- partition is the top-level site the resource was loaded under (e.g.
  "nhl.com" for an image on an NHL page). It links a cached image to a site
  even when no page of that site survives in the cache.
- time is when Safari stored the response. On the Josh image it matched
  History and Recent Searches to the second; it is not proof of viewing.
- A cached item shows it was loaded, not that the user looked at it: ad
  frames and background requests are cached too.
- mime is the type the server sent. It can be wrong or invented
  ("image/private" on nhl.com images, which were JPEG, PNG and JPEG 2000);
  use sniff_type() on the body for display.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
import struct

RECORD_VERSION = 16
# Versions whose record layout was checked byte for byte: 16 (Josh iOS 17,
# Library/Caches/WebKit/NetworkCache) and 17 (gtlab Simulator iOS 27.2,
# Library/Caches/com.apple.mobilesafari/WebKit/NetworkCache, 2026-12-01).
KNOWN_VERSIONS = (16, 17)

_MIME_RE = re.compile(rb'(text|image|application|font|video|audio)/[A-Za-z0-9.+-]+')


class RecordError(ValueError):
    """The bytes do not follow the Version 16 layout."""


def _read_string(b: bytes, o: int) -> tuple[str | None, int]:
    if o + 4 > len(b):
        raise RecordError('string length past end of record')
    n = struct.unpack_from('<I', b, o)[0]
    o += 4
    if n == 0xFFFFFFFF:
        return None, o
    if o >= len(b):
        raise RecordError('string flag past end of record')
    is8 = b[o]
    o += 1
    size = n if is8 else 2 * n
    if o + size > len(b):
        raise RecordError('string past end of record')
    raw = b[o:o + size]
    return (raw.decode('latin-1') if is8 else raw.decode('utf-16le')), o + size


def _stored_mime(header: bytes) -> str | None:
    """The response's MIME type: the first type-shaped string in the
    header whose own length prefix (u32, then 8-bit flag 1) matches, so a
    byte after it (the next field's length) is never read as part of it."""
    for m in _MIME_RE.finditer(header):
        start = m.start()
        if start < 5 or header[start - 1] != 1:
            continue
        n = struct.unpack_from('<I', header, start - 5)[0]
        if 0 < n <= len(m.group(0)):
            return header[start:start + n].decode('ascii', 'replace')
    return None


def parse_record(data: bytes, blob: bytes | None = None) -> dict:
    """Decode one record. *blob* is the content of <record>-blob when the
    body is not inline (None if that file is missing).

    Returns a dict; 'consistent' is True only when the sizes in the record
    add up exactly to the file (and blob) length, so a record whose layout
    differs from the one documented above is never decoded silently."""
    o = 0
    if len(data) < 4:
        raise RecordError('record too short')
    version = struct.unpack_from('<I', data, o)[0]
    o += 4
    partition, o = _read_string(data, o)
    rtype, o = _read_string(data, o)
    url, o = _read_string(data, o)
    _range, o = _read_string(data, o)
    o += 40                                   # key hash + partition hash
    if o + 8 + 20 + 8 + 20 + 8 + 1 > len(data):
        raise RecordError('metadata past end of record')
    stamp = struct.unpack_from('<d', data, o)[0]
    o += 8 + 20                               # time, header hash
    header_size = struct.unpack_from('<Q', data, o)[0]
    o += 8
    body_hash = data[o:o + 20]
    o += 20
    body_size = struct.unpack_from('<Q', data, o)[0]
    o += 8
    inline = bool(data[o])
    o += 1
    meta_end = o

    if inline:
        body = data[len(data) - body_size:] if body_size else b''
        header_start = len(data) - body_size - header_size
    else:
        body = blob
        header_start = len(data) - header_size
    header = data[header_start:header_start + header_size] if header_start >= 0 else b''
    mime = _stored_mime(header)
    layout_ok = header_start - meta_end == 20
    consistent = (version in KNOWN_VERSIONS and layout_ok
                  and body is not None and len(body) == body_size)
    try:
        when = _dt.datetime.fromtimestamp(stamp, _dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        when = None
    return {
        'version': version,
        'partition': partition,
        'type': rtype,
        'url': url,
        'time': when,
        'time_raw': stamp,
        'header_size': header_size,
        'body_size': body_size,
        'body_inline': inline,
        'body_hash': body_hash.hex(),
        'mime': mime,
        'header': header,
        'body': body,
        'layout_ok': layout_ok,
        'consistent': consistent,
    }


def iter_records(version_dir: str):
    """Every Resource record under an extracted 'Version 16' folder, as
    (path, record-or-None, error-or-None). Undecodable records are reported,
    never skipped silently."""
    records = os.path.join(version_dir, 'Records')
    if not os.path.isdir(records):
        return
    for partition in sorted(os.listdir(records)):
        folder = os.path.join(records, partition, 'Resource')
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.endswith('-blob'):
                continue
            path = os.path.join(folder, name)
            blob_path = path + '-blob'
            try:
                with open(path, 'rb') as f:
                    data = f.read()
                blob = None
                if os.path.exists(blob_path):
                    with open(blob_path, 'rb') as f:
                        blob = f.read()
                yield path, parse_record(data, blob), None
            except (OSError, RecordError, struct.error) as exc:
                yield path, None, str(exc)


# Path shapes (any app's cache, any Version folder): the record files the
# sweep decodes, and the body files that only hold a record's body.
_RECORD_PATH = re.compile(r'/NetworkCache/Version \d+/Records/[0-9A-F]{40}/Resource/[0-9A-F]{40}$')
_BLOB_STORE_PATH = re.compile(r'^(.*/NetworkCache/Version \d+)/Blobs/[0-9A-F]{40}$')


def is_record_path(ui_path: str) -> bool:
    """A Resource record: .../NetworkCache/Version N/Records/<p>/Resource/<k>."""
    return bool(_RECORD_PATH.search(ui_path))


def blob_paths(record_path: str, body_hash: str) -> tuple[str, str]:
    """The two files holding a not-inline record's body: <record>-blob and
    <Version N>/Blobs/<body hash> (byte-identical: the same CRC on all
    7,984 blob records of the IOS17, CTF23 and IOS18 images, 2026-12-12)."""
    version_dir = record_path.split('/Records/', 1)[0]
    return record_path + '-blob', f"{version_dir}/Blobs/{body_hash.upper()}"


def looks_like_record(data: bytes) -> bool:
    """*data* decodes as a record of a known version whose metadata and
    header line up (the body may be in a -blob file that isn't given)."""
    try:
        r = parse_record(data, None)
    except (RecordError, struct.error):
        return False
    return r['version'] in KNOWN_VERSIONS and r['layout_ok']


def format_record_text(data: bytes) -> str | None:
    """A record's own information as readable text, for the File Browser's
    Text tab. None if *data* isn't a record."""
    if not looks_like_record(data):
        return None
    r = parse_record(data, None)
    when = r['time'].strftime('%Y-%m-%d %H:%M:%S UTC') if r['time'] else '(not readable)'
    lines = [
        'WebKit network cache record',
        '',
        f"URL:              {r['url'] or '(not recorded)'}",
        f"Loaded under:     {r['partition'] or '(none)'}   (the top-level site)",
        f"Stored:           {when}",
        f"Type (stated):    {r['mime'] or '(none)'}",
        f"Record version:   {r['version']}",
        f"Record file size: {len(data):,} bytes",
        f"Body:             {r['body_size']:,} bytes, "
        + ('inside this record' if r['body_inline']
           else f"in this record's -blob file (Blobs/{r['body_hash'].upper()})"),
        '',
        'Stored is when WebKit saved the response, not proof it was viewed: '
        'adverts and background requests are cached too.',
    ]
    return '\n'.join(lines)


_JP2 = bytes.fromhex('0000000c6a5020200d0a870a')


def sniff_type(body: bytes, stated: str | None = None) -> str:
    """The body's real type from its first bytes, else the stated type."""
    if body[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if body[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if body[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    if body[:4] == b'RIFF' and body[8:12] == b'WEBP':
        return 'image/webp'
    if body[:12] == _JP2:
        return 'image/jp2'
    if body[4:8] == b'ftyp':
        brand = body[8:12]
        if brand == b'avif':
            return 'image/avif'
        if brand in (b'heic', b'heix', b'mif1'):
            return 'image/heic'
        return 'video/mp4'
    return stated or 'application/octet-stream'
