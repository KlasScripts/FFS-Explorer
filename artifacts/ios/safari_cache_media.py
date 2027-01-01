name = "Safari Cache - Media"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 8
description = (
    "Every image, video and audio file in Safari's WebKit cache, with the site Safari "
    "stored it under, when, and which cached pages name it. Site is the top-level site "
    "of the page the user was on when the file loaded, not the file's own server: in a "
    "controlled test (gtlab Simulator, iOS 27.2) an image from another server was stored "
    "under the page's site. Cached is when Safari stored the response; it matched the "
    "test server's log within 2 ms. A file here was loaded, not necessarily seen: a page "
    "loads images off screen, and ad frames load their own. Type is read from the file's "
    "first bytes; Stated Type is what the server sent (it can be wrong: nhl.com images "
    "were sent as \"image/private\"). A JPEG 2000 file is the cached file as it is, "
    "decoded by FFS Explorer (no converted copy). Referenced By Pages lists cached pages naming this exact URL; a "
    "page listing a different size of the same image is not counted, and a page that "
    "is no longer cached cannot be listed. Referenced Via Page Data lists cached pages "
    "whose own cached script or data file (JSON) names this URL: how a script-built page "
    "gets its images; the script itself was not run."
)
app_bundle_id = "com.apple.mobilesafari"
files = {}
existence_check_paths = (
    "Library/Caches/WebKit/NetworkCache/Version */Records/*/Resource/?*",
    "Library/Caches/com.apple.mobilesafari/WebKit/NetworkCache/Version */Records/*/Resource/?*",
)
timestamp_fields = {"cached": "s"}
timeline_fields = {
    "cached": {
        "meaning": "Safari stored this file in its web cache",
        "app_name": "Safari", "event_name": "Cached media",
        "detail": ["site", "url"],
        "caution": "Loaded by a page, not proof the user looked at it.",
    },
}
core_fields = ["cached", "site", "url", "content_type", "decoded_media_path", "referenced_by_pages"]
media_fields = ["decoded_media_path"]
link_fields = ["raw_ui_path"]
hidden_fields = ["raw_ui_path"]


def run(paths):
    import safari_cache
    out = []
    for r in safari_cache.collect(paths, keep="media"):
        if not r.get("decoded_media_path") and not (r.get("content_type") or "").startswith(("image/", "video/", "audio/")):
            continue
        out.append({
            "cached": r["cached"], "site": r["site"], "url": r["url"],
            "content_type": r["content_type"], "stated_type": r["stated_type"], "body_size": r["body_size"],
            "decoded_media_path": r["decoded_media_path"], "original_media_path": r["original_media_path"],
            "display_note": r["display_note"],
            "referenced_by_pages": "\n".join(r["referenced_by_pages"]) or None,
            "referenced_via_page_data": "\n".join(r["referenced_via_page_data"]) or None,
            "body_stored": r["body_stored"], "cache_version": r["version"],
            "record_consistent": r["consistent"], "raw_ui_path": r["raw_ui_path"],
        })
    return out
