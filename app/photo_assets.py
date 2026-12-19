"""photo_assets.py — which files in the case are a Photos library asset, by
its ZUUID (Photos.sqlite ZASSET.ZUUID), from the Photos Metadata report: the
same source as the File Browser's ZUUID column (F-184). Reports that name an
asset only by its UUID (Biome, AirDrop shares, deletion history) declare
`photo_uuid_fields`; their links and pictures are found here when read, so
the order reports ran in does not matter and a new run of Photos Metadata
updates them (B-102). Qt-free.
"""

LINK_PREFIX = 'zuuid:'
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
