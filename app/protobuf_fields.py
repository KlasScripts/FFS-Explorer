"""Raw protobuf reading for parser scripts: the top-level fields of one
message, no schema. A script names the field numbers it wants; nested
messages are read by calling fields() again on a length-delimited value.

Used by the Android reports that read protobuf files without a .proto
(notification history, People recent events, Usage Stats, Media Trash's
Google Photos and Files by Google rows, Files by Google App Sessions).
Strict: a truncated varint or length, or an unknown wire type, raises
ValueError, and the caller decides what a damaged file means. Qt-free.
"""


def varint(data: bytes, i: int) -> tuple[int, int]:
    """(value, index after it) for the base-128 varint at *i*."""
    value = shift = 0
    while i < len(data) and shift <= 70:
        b = data[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
    raise ValueError("truncated varint")


def _walk(data: bytes, base: int):
    i = 0
    while i < len(data):
        start = i
        key, i = varint(data, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = varint(data, i)
        elif wire == 2:
            length, i = varint(data, i)
            if i + length > len(data):
                raise ValueError("truncated length")
            value = data[i:i + length]
            i += length
        elif wire == 1:
            value, i = data[i:i + 8], i + 8
        elif wire == 5:
            value, i = data[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        yield field, wire, value, base + start, i - start


def fields_at(data: bytes, base: int = 0) -> list[tuple[int, object, int, int]]:
    """(field, value, offset, length) for each top-level field: a varint
    as int, length-delimited and fixed 32/64-bit values as bytes; offset
    (plus *base*) and length are the field's own bytes, key included."""
    return [(f, v, o, n) for f, _w, v, o, n in _walk(data, base)]


def fields(data: bytes, fixed: bool = True) -> list[tuple[int, object]]:
    """(field, value) for each top-level field, in file order. With
    fixed=False, fixed 32/64-bit fields are skipped, not listed."""
    return [(f, v) for f, w, v, _o, _n in _walk(data, 0)
            if fixed or w not in (1, 5)]


def grouped(data: bytes, fixed: bool = True) -> dict[int, list]:
    """{field: [values in file order]}."""
    out: dict[int, list] = {}
    for field, value in fields(data, fixed):
        out.setdefault(field, []).append(value)
    return out


def first(group: dict[int, list], field: int):
    """The first value of *field* in a grouped() result, or None."""
    values = group.get(field) or []
    return values[0] if values else None
