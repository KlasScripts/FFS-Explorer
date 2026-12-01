import datetime as _dt
import os
import plistlib
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

from artifact_runner import open_db_readonly

name = "Safari Cache.db Records"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 7
description = (
    "Responses Safari's own network layer cached in Cache.db (CFNetwork URL cache) in "
    "Safari's container: Apple configuration files, and images for Safari's search "
    "suggestions (smoot.apple.com) fetched while the user typed in the address bar "
    "(Josh Hickman iOS 17: 7 s before the search was submitted). Web pages and their "
    "images are not here: Safari keeps those in the WebKit cache. "
    "A row shows Safari fetched the URL, not that the user opened it. "
    "Cached is the stored time_stamp text, read as UTC: on Josh iOS 17 (a US phone) it "
    "matched the UTC Recent Web Searches time, not local time. "
    "Suggestion Image URL is the image_url value inside a smoot.apple.com address. "
    "Status, Content Type and the headers are read from the stored response by the "
    "shape of each value, as iLEAPP's safariCache does, since their positions move "
    "between iOS versions. A body over a size threshold is stored as a file in "
    "fsCachedData; Stored In says which."
)
app_bundle_id = "com.apple.mobilesafari"
files = {"cache": "Library/Caches/com.apple.mobilesafari/Cache.db"}
timestamp_fields = {"cached": "s"}
timeline_fields = {
    "cached": {
        "meaning": "Safari's network layer stored a response in Cache.db",
        "event_name": "Cached by Safari",
        "detail": ["url"],
        "caution": "A fetch by Safari, not proof the user opened the URL.",
    },
}
core_fields = ["cached", "url", "suggestion_image_url", "content_type", "body_size", "decoded_media_path"]
media_fields = ["decoded_media_path"]
link_fields = ["raw_ui_path"]
hidden_fields = ["raw_ui_path", "entry_id"]
record_source = {"label": "cfurl_cache_response", "file_key": "cache",
                 "table": "cfurl_cache_response", "rowid_fields": ["entry_id"]}

_NULL_TOKENS = ("__CFURLResponseNullTokenString__", "__CFURLRequestNullTokenString__")


def _array(blob):
    try:
        content = plistlib.loads(bytes(blob)) if blob else None
    except Exception:
        return []
    array = content.get("Array") if isinstance(content, dict) else None
    return array if isinstance(array, list) else []


def _status(array):
    for item in array:
        if isinstance(item, int) and not isinstance(item, bool) and 100 <= item <= 599:
            return item
    return None


def _headers(array):
    for item in array:
        if isinstance(item, dict) and "_CFURLString" not in item and all(isinstance(k, str) for k in item):
            return {k: v for k, v in item.items() if k != "__hhaa__"}
    return {}


def _mime(array):
    for item in array:
        if isinstance(item, str) and item not in _NULL_TOKENS and item.count("/") == 1 \
                and " " not in item and not item.startswith("http"):
            return item
    return None


def _utc_seconds(text):
    try:
        return _dt.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_dt.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _suggestion_image(url):
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if not (parts.hostname or "").endswith("smoot.apple.com"):
        return None
    values = parse_qs(parts.query).get("image_url", ())
    return values[0] if len(values) == 1 else None


def _sniff(body):
    if body[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if body[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return ".webp"
    if body[4:12] in (b"ftypheic", b"ftypmif1", b"ftypavif"):
        return ".heic" if body[8:12] != b"avif" else ".avif"
    return None


def run(paths):
    base = paths.get("_app_base_ui_path", "")
    fs_dir = f"{base}/Library/Caches/com.apple.mobilesafari/fsCachedData"
    read = paths.get("_read_zip_bytes")
    ui_path_for_physical = {}
    adapter = paths.get("_adapter")
    names = paths.get("_zip_names") or []
    if adapter is not None and base:
        physical_dir = adapter.resolve(fs_dir) + "/"
        ui_path_for_physical = {n.rsplit("/", 1)[-1]: n for n in names if n.startswith(physical_dir)}
    out_dir = paths.get("_parser_files_dir")

    rows = []
    with closing(open_db_readonly(paths["cache"])) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "cfurl_cache_response" not in tables:
            return rows
        cols = {r[1] for r in db.execute("PRAGMA table_info(cfurl_cache_response)")}
        partition = "r.partition" if "partition" in cols else "NULL"
        has_blob = "cfurl_cache_blob_data" in tables
        has_data = "cfurl_cache_receiver_data" in tables
        query = (f"SELECT r.entry_ID, r.time_stamp, r.request_key, {partition}, r.storage_policy, "
                 f"{'b.response_object' if has_blob else 'NULL'}, "
                 f"{'d.isDataOnFS, d.receiver_data' if has_data else 'NULL, NULL'} "
                 "FROM cfurl_cache_response r "
                 + ("LEFT JOIN cfurl_cache_blob_data b ON b.entry_ID = r.entry_ID " if has_blob else "")
                 + ("LEFT JOIN cfurl_cache_receiver_data d ON d.entry_ID = r.entry_ID " if has_data else "")
                 + "ORDER BY r.entry_ID")
        for entry_id, stamp, url, part, policy, response, on_fs, data in db.execute(query):
            array = _array(response)
            headers = _headers(array)
            body, stored_in, raw_ui_path = None, None, None
            if on_fs:
                file_name = (data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data or "")).strip()
                stored_in = f"fsCachedData/{file_name}" if file_name else "fsCachedData (no name)"
                physical = ui_path_for_physical.get(file_name)
                if physical:
                    raw_ui_path = f"{fs_dir}/{file_name}"
                    if read is not None:
                        try:
                            body = read(physical)
                        except Exception:
                            body = None
                elif file_name:
                    stored_in += " (file not in the extraction)"
            elif data is not None:
                stored_in = "Cache.db"
                body = bytes(data) if not isinstance(data, str) else data.encode("utf-8", "replace")
            decoded = None
            ext = _sniff(body) if body else None
            if ext and out_dir:
                os.makedirs(out_dir, exist_ok=True)
                decoded = os.path.join(out_dir, f"cache_entry_{entry_id}{ext}")
                if not os.path.exists(decoded):
                    with open(decoded, "wb") as f:
                        f.write(body)
            rows.append({
                "cached": _utc_seconds(stamp), "cached_raw": stamp, "url": url,
                "suggestion_image_url": _suggestion_image(url),
                "status": _status(array), "content_type": _mime(array) or headers.get("Content-Type"),
                "server_date": headers.get("Date"), "last_modified": headers.get("Last-Modified"),
                "body_size": len(body) if body is not None else None, "stored_in": stored_in,
                "decoded_media_path": decoded, "partition": part, "storage_policy": policy,
                "raw_ui_path": raw_ui_path, "entry_id": entry_id,
            })
    return rows
