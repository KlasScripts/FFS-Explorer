"""Inventory cached Intents images and correlate exact CoreDuet proxy references."""
import logging
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from PIL import Image

from artifact_runner import open_db_readonly

name = "Intents — Image Provenance"
category = "Media & Files"
description = (
    "Images in mobile/Library/Intents/Images and exact filename references in "
    "the acquired CoreDuet interactionC database. A display image or content URL "
    "identifies how the cached file was referenced. It does not establish original "
    "image creation or that an attachment was sent."
)
app_path = "mobile/Library/CoreDuet/People"
files = {}
optional_files = {"interactions_db": "interactionC.db"}
core_fields = [
    "image_path", "width", "height", "image_format", "sha256", "filename_sha256_prefix_match",
    "reference_kind", "bundle_id",
    "contact_display_name", "interaction_start", "interaction_end", "interaction_direction",
    "direction_raw",
    "source_row_id", "proxy_url",
]
link_fields = ["image_path"]
media_fields = ["image_path"]
timestamp_fields = {"interaction_start": "cocoa_s", "interaction_end": "cocoa_s"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'interaction_start': {'meaning': 'Start of the iOS interaction that referenced '
                                                    'the image (interactionC.db '
                                                    'ZINTERACTIONS.ZSTARTDATE)',
                                         'event': 'interaction_direction',
                                         'app': 'bundle_id',
                                         'detail': ['contact_display_name', 'image_path']}}
timeline_skip = {'interaction_end': 'the end of the same interaction (interaction_start is on the '
                                    'Timeline)'}
record_source = [
    {"label": "CoreDuet reference", "file_key": "interactions_db",
     "table_field": "source_table", "rowid_fields": ["source_row_id"]},
]

_CACHE_PREFIX = "mobile/Library/Intents/Images/"
_LOG = logging.getLogger(__name__)
_REFERENCE_COLUMNS = (
    ("ZCONTACTS", "ZDISPLAYIMAGEURL", "Contact display image",
     {"contact_display_name": "ZDISPLAYNAME"}),
    ("ZINTERACTIONS", "ZCONTENTURL", "Interaction content URL",
     {"bundle_id": "ZBUNDLEID", "interaction_start": "ZSTARTDATE",
      "interaction_end": "ZENDDATE", "direction_raw": "ZDIRECTION"}),
)


def matches_archive_entry(path):
    return (f"/{_CACHE_PREFIX}" in "/" + path.lstrip("/") and not path.endswith("/"))


def _proxy_leaf(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "intents-remote-image-proxy":
        return None
    values = parse_qs(parts.query).get("proxyIdentifier", [])
    if len(values) == 1 and values[0] and "/" not in values[0] and "\\" not in values[0]:
        return values[0].casefold()
    return None


def _references(db_path):
    indexed = defaultdict(list)
    if db_path is None:
        return indexed
    with closing(open_db_readonly(db_path)) as db:
        for table, url_column, kind, fields in _REFERENCE_COLUMNS:
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if not {"Z_PK", url_column} <= columns:
                continue
            selection = ", ".join(column if column in columns else "NULL" for column in fields.values())
            for row_id, url, *values in db.execute(
                f"SELECT Z_PK, {url_column}, {selection} FROM {table} "
                f"WHERE {url_column} LIKE 'intents-remote-image-proxy:%'"
            ):
                filename = _proxy_leaf(url)
                if filename:
                    details = dict(zip(fields, values))
                    direction = {0: "Incoming interaction", 1: "Outgoing interaction"}.get(
                        details.get("direction_raw")
                    )
                    indexed[filename].append({
                        "source_row_id": row_id, "source_table": table, "proxy_url": url,
                        "reference_kind": kind, "interaction_direction": direction, **details,
                    })
    return indexed


def run(paths):
    try:
        references = _references(paths.get("interactions_db"))
    except sqlite3.Error as error:
        _LOG.warning("Could not read Intents image references: %s", error)
        references = {}
    images = []
    adapter = paths["_adapter"]
    for entry in sorted(set(paths["_zip_names"])):
        if not matches_archive_entry(entry):
            continue
        data = paths["_read_zip_bytes"](entry)
        if not data:
            continue
        try:
            with Image.open(BytesIO(data)) as image:
                width, height = image.size
                image_format = image.format
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
        filename = entry.rsplit("/", 1)[-1].casefold()
        digest = sha256(data).hexdigest()
        try:
            filename_prefix = UUID(filename.rsplit(".", 1)[0]).hex
        except ValueError:
            filename_prefix = None
        evidence = {
            "image_path": adapter.ui_path_from_physical(entry), "archive_entry": entry,
            "width": width, "height": height, "image_format": image_format,
            "sha256": digest, "size_bytes": len(data),
            "filename_sha256_prefix_match": (
                filename_prefix == digest[:32] if filename_prefix is not None else None
            ),
        }
        images.append((filename, evidence))
    filenames = Counter(filename for filename, _ in images)
    rows = []
    for filename, evidence in images:
        matches = references.get(filename)
        if matches and filenames[filename] > 1:
            matches = [{**match, "reference_kind": match["reference_kind"] + " (ambiguous filename)"}
                       for match in matches]
        matches = matches or [{}]
        rows.extend({**evidence, **match} for match in matches)
    return rows
