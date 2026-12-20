"""coredata_model.py — what a Core Data store says about itself.

A Core Data SQLite store keeps its compiled model in Z_MODELCACHE.Z_CONTENT
(a raw-deflate NSKeyedArchiver of the NSManagedObjectModel). The model
names each entity's properties and their flags; reading it tells a report
what the store holds instead of assuming it per app version.

Persistent history (ACHANGE.ZTOMBSTONE0..n) keeps some values of a deleted
row. Which property is in which slot is not stored with the row. The
model marks the kept properties with flag 16 in NSFlagsKey, and the
slots hold them in name order (2026-12-20, Photos.sqlite Asset: 820
deletion rows on 11 libraries, iOS 14.7 to 18, including Shared with You
libraries, each slot holding a value of its property's kind and no slot
beyond the list holding anything). That order is observed, not
documented by Apple.

Qt-free; stdlib only.
"""
import plistlib
import zlib

KEEP_ON_DELETE = 16          # NSFlagsKey bit of a property persistent history keeps


def _objects(model_blob):
    data = zlib.decompress(bytes(model_blob), -15)
    return plistlib.loads(data)['$objects']


def entity_properties(model_blob, entity: str) -> dict | None:
    """{property name: NSFlagsKey} of *entity* in a Z_MODELCACHE blob, or
    None when the blob cannot be read or has no such entity."""
    try:
        objs = _objects(model_blob)
    except Exception:
        return None

    def ref(x):
        return objs[x.data] if isinstance(x, plistlib.UID) else x

    for obj in objs:
        if isinstance(obj, dict) and ref(obj.get('NSEntityName')) == entity:
            props = ref(obj.get('NSProperties'))
            if not isinstance(props, dict):
                return None
            names = [ref(k) for k in props.get('NS.keys', [])]
            values = [ref(v) for v in props.get('NS.objects', [])]
            return {n: (ref(v.get('NSFlagsKey')) or 0) if isinstance(v, dict) else 0
                    for n, v in zip(names, values)}
    return None


def history_tombstones(model_blob, entity: str) -> list | None:
    """The property names held in ZTOMBSTONE0, 1, ... for a deleted
    *entity* row, in slot order; None when the model cannot be read or
    marks none (an older model)."""
    props = entity_properties(model_blob, entity)
    if not props:
        return None
    kept = sorted(name for name, flags in props.items() if flags & KEEP_ON_DELETE)
    return kept or None
