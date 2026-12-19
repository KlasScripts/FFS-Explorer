"""photo_assets.py — which files in the case are a Photos library asset, by
its ZUUID (Photos.sqlite ZASSET.ZUUID), from the Photos Metadata report: the
same source as the File Browser's ZUUID column (F-184). Reports that name an
asset only by its UUID (Biome, AirDrop shares, deletion history) declare
`photo_uuid_fields`; their links and pictures are found here when read, so
the order reports ran in does not matter and a new run of Photos Metadata
updates them (B-102). Qt-free.
"""

from contextlib import closing

from artifact_db import load_artifact_results
from db_utils import _open_results_db

LINK_PREFIX = 'zuuid:'

# The File Browser's photo columns (from Photos Metadata), moved from
# ffs-explorer.py (step 2f) with _build_photo_index.
_PHOTO_HEADERS = ['Flags', 'Taken', 'Added', 'Original Name', 'ZUUID', 'Album', 'Labels',
                  'Origin', 'Camera', 'Place', 'GPS', 'Faces',
                  'Face Ages', 'Status']
REPORT = 'photos_metadata'


def live_photo_videos(asset_path: str) -> list:
    """The paths a Live Photo's short video can have: a same-named .MOV
    beside the photo, with no asset of its own (ZKINDSUBTYPE 2; IOS17
    IMG_0001.HEIC and IMG_0001.MOV). The tool's pairing, by name."""
    if '.' not in asset_path.rsplit('/', 1)[-1]:
        return []
    stem = asset_path.rsplit('.', 1)[0]
    return [stem + '.MOV', stem + '.mov']


def zuuid_files(conn) -> dict | None:
    """{ZUUID (upper case): [(ui_path, note)]} from the Photos Metadata
    report in caseresults.db *conn* (its attachment_path, the full archive
    path): the asset's own file (note ''), and
    for a Live Photo its video's possible paths (note 'Live Photo video of
    <name>'), never in place of a file the library lists itself. None when
    Photos Metadata has not been run."""
    table = f'artifact_{REPORT}'
    try:
        cols = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    except Exception:
        return None
    # attachment_path: the full archive ui_path in this extraction's layout
    # (asset_path is relative to mobile/Media, the File Browser's join key)
    if not {'attachment_path', 'ZUUID'} <= cols:
        return None
    live_col = '"Live Photo"' if 'Live Photo' in cols else "''"
    rows = conn.execute(
        f'SELECT attachment_path, ZUUID, {live_col} FROM "{table}"').fetchall()
    out, listed = {}, set()
    for path, zuuid, _live in rows:
        if path and zuuid:
            out.setdefault(str(zuuid).upper(), []).append((path, ''))
            listed.add(path)
    for path, zuuid, live in rows:
        if not path or not zuuid or live != 'Live Photo':
            continue
        name = path.rsplit('/', 1)[-1]
        for video in live_photo_videos(path):
            if video not in listed:
                out[str(zuuid).upper()].append((video, f'Live Photo video of {name}'))
    return out


def link_key(zuuid) -> str | None:
    """The attachment-link key for a row naming asset *zuuid*."""
    text = str(zuuid or '').strip()
    return LINK_PREFIX + text.upper() if text else None


def _compute_photo_flags(rules: dict, labels_str: str, face_ages_str: str) -> str:
    """Map a photo's raw labels to triage flag categories (Weapon,
    Document, …).  A face estimated Baby/Child adds 'Minor (face)' as a
    review prompt.  Returns a compact comma-joined string, '' if none."""
    label_set = {l.strip().lower()
                 for l in (labels_str or '').split(',') if l.strip()}
    hits = [flag for flag, terms in rules.items() if label_set & terms]
    fa = (face_ages_str or '').lower()
    if 'baby' in fa or 'child' in fa:
        hits.append('Minor (face)')
    return ', '.join(hits)


def _build_photo_index(case_dir: str, rules: dict) -> dict:
    """Build {asset_path: photo column values} from the photos_metadata
    artifact table.  Module-level and Qt-free so it can run on the
    background pool — on a large case this loads 100k+ rows."""
    index: dict = {}
    try:
        with closing(_open_results_db(case_dir)) as db:
            columns, rows = load_artifact_results(db, 'photos_metadata')
    except Exception:
        return index
    if not rows or 'asset_path' not in columns:
        return index
    idx = {c: i for i, c in enumerate(columns)}

    def get(r, col):
        i = idx.get(col)
        return (r[i] or '') if i is not None else ''

    for r in rows:
        key = get(r, 'asset_path')
        if not key:
            continue
        status = ', '.join(x for x in (get(r, 'Favorite'),
                                       get(r, 'Hidden'),
                                       get(r, 'Trashed')) if x)
        flags = _compute_photo_flags(rules, get(r, 'Labels'), get(r, 'Face Ages'))
        index[key] = [
            flags, get(r, 'Taken'), get(r, 'Added'), get(r, 'Original Name'), get(r, 'ZUUID'),
            get(r, 'Album'), get(r, 'Labels'), get(r, 'Origin'),
            get(r, 'Camera'), get(r, 'Place'), get(r, 'GPS'),
            get(r, 'Faces'), get(r, 'Face Ages'), status,
        ]
    # A Live Photo's short video is a same-named .MOV beside the photo with
    # no Photos.sqlite asset of its own (ZKINDSUBTYPE 2; IOS17 IMG_0001.HEIC
    # and IMG_0001.MOV): it gets the photo's ZUUID, labelled as the tool's
    # pairing, never in place of a .MOV the library lists itself.
    zi = _PHOTO_HEADERS.index('ZUUID')
    for r in rows:
        key, zuuid = get(r, 'asset_path'), get(r, 'ZUUID')
        if not key or not zuuid or get(r, 'Live Photo') != 'Live Photo':
            continue
        name = key.rsplit('/', 1)[-1]
        for video in live_photo_videos(key):   # the one pairing rule
            if video not in index:
                vals = [''] * len(_PHOTO_HEADERS)
                vals[zi] = f"{zuuid} (Live Photo video of {name})"
                index[video] = vals
    return index
