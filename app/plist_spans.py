"""plist_spans.py — where each top-level value of a plist dict is in the file,
so a report row built from one entry (a Wi-Fi network in
com.apple.wifi.known-networks.plist) can open Record hex at it (B-103).

top_level_spans(raw) -> {key: (offset, length)}:
- binary plist: the value's own object (for a dict or array its marker,
  count and object references; the keys and values it refers to are
  separate objects elsewhere in the file, as the format stores them);
- XML plist: the value's element, from '<' to its closing '>'.
{} when the file is neither or its top level is not a dict. Qt-free.
"""
import struct


def _bplist(raw: bytes) -> dict:
    if len(raw) < 40 or raw[:6] != b'bplist':
        return {}
    off_size, ref_size, num, top, table = struct.unpack('>6xBBQQQ', raw[-32:])
    if not off_size or not ref_size or top >= num or table + num * off_size > len(raw) - 32:
        return {}

    def offset_of(i):
        at = table + i * off_size
        return int.from_bytes(raw[at:at + off_size], 'big')

    def count_at(pos):
        """(count, position after it) for an object's marker at *pos*."""
        n = raw[pos] & 0x0F
        if n != 0x0F:
            return n, pos + 1
        marker = raw[pos + 1]
        if marker & 0xF0 != 0x10:
            raise ValueError('bad count')
        size = 1 << (marker & 0x0F)
        return int.from_bytes(raw[pos + 2:pos + 2 + size], 'big'), pos + 2 + size

    def obj_len(pos):
        kind = raw[pos] & 0xF0
        if kind in (0xA0, 0xC0):                     # array, set
            n, body = count_at(pos)
            return body + n * ref_size - pos
        if kind == 0xD0:                             # dict
            n, body = count_at(pos)
            return body + 2 * n * ref_size - pos
        if kind in (0x40, 0x50):                     # data, ASCII string
            n, body = count_at(pos)
            return body + n - pos
        if kind == 0x60:                             # UTF-16 string
            n, body = count_at(pos)
            return body + 2 * n - pos
        if kind in (0x10, 0x20):                     # int, real
            return 1 + (1 << (raw[pos] & 0x0F))
        if kind == 0x30:                             # date
            return 9
        if kind == 0x80:                             # UID
            return 1 + (raw[pos] & 0x0F) + 1
        return 1                                     # null, bool, fill

    def string_at(pos):
        kind = raw[pos] & 0xF0
        n, body = count_at(pos)
        if kind == 0x50:
            return raw[body:body + n].decode('ascii', 'replace')
        if kind == 0x60:
            return raw[body:body + 2 * n].decode('utf-16-be', 'replace')
        return None

    try:
        pos = offset_of(top)
        if raw[pos] & 0xF0 != 0xD0:
            return {}
        n, body = count_at(pos)
        refs = [int.from_bytes(raw[body + i * ref_size:body + (i + 1) * ref_size], 'big')
                for i in range(2 * n)]
        out = {}
        for key_ref, val_ref in zip(refs[:n], refs[n:]):
            key = string_at(offset_of(key_ref))
            if key is None:
                continue
            at = offset_of(val_ref)
            out[key] = (at, obj_len(at))
        return out
    except (IndexError, ValueError, struct.error):
        return {}


def _xml_plist(raw: bytes) -> dict:
    import xml_spans
    try:
        root, spans = xml_spans.parse_with_spans(raw)
    except Exception:
        return {}
    top = root.find('dict') if root.tag == 'plist' else (root if root.tag == 'dict' else None)
    if top is None:
        return {}
    out, children = {}, list(top)
    for key, value in zip(children[::2], children[1::2]):
        if key.tag == 'key' and id(value) in spans:
            out[key.text or ''] = spans[id(value)]
    return out


def top_level_spans(raw: bytes) -> dict:
    """{key: (offset, length)} for each value of the plist's top-level dict."""
    if raw[:6] == b'bplist':
        return _bplist(raw)
    if raw.lstrip()[:1] == b'<':
        return _xml_plist(raw)
    return {}
