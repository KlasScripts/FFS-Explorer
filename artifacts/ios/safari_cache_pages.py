name = "Safari Cache - Pages"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 9
description = (
    "Pages that show no content in either the preview or offline replay are omitted "
    "when both checks complete. "
    "Web pages (HTML) from Safari's WebKit cache, rebuilt as a plain page: the cached "
    "HTML plus the cached files it names by exact URL, with scripts off. This is a "
    "reconstruction, not a copy of the screen: anything not in the cache is missing, and "
    "pages that build themselves with scripts (search results, web apps) show little or "
    "nothing. Static Text Chars estimates how much text shows with scripts off (Chrome's "
    "check: 40 characters separated blank from readable on 141 real pages). Site is the "
    "top-level site the page was loaded under; an ad frame inside a page is stored under "
    "that page's site. Cached is when Safari stored the response (matched the test "
    "server's log within 2 ms). A cached page was loaded, not necessarily seen: ad and "
    "tracking frames load as pages too. Assets In Cache counts the named files that were "
    "found; Assets Named is how many the page names."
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
        "meaning": "Safari stored this page in its web cache",
        "app_name": "Safari", "event_name": "Cached page",
        "detail": ["title", "url"],
        "caution": "Loaded, not proof the user looked at it; ad frames are pages too.",
    },
}
core_fields = ["cached", "site", "title", "url", "reconstructed_mhtml_path", "static_text_chars"]
media_fields = ["reconstructed_mhtml_path"]
webpage_thumbnail_fields = ["reconstructed_mhtml_path"]
link_fields = ["raw_ui_path"]
hidden_fields = ["raw_ui_path", "replay_index"]
# Right-click "Open replay (scripts on)": app/cache_replay.py
replay_fields = {"url": "url", "index": "replay_index", "time": "cached"}


def run(paths):
    import safari_cache
    out = []
    for r in safari_cache.collect(paths, keep="pages"):
        if not r.get("reconstructed_mhtml_path"):
            continue
        out.append({
            "cached": r["cached"], "site": r["site"], "title": r["title"], "url": r["url"],
            "reconstructed_mhtml_path": r["reconstructed_mhtml_path"],
            "static_text_chars": r["static_text_chars"],
            "assets_named": r["assets_named"], "assets_in_cache": r["assets_in_cache"],
            "body_size": r["body_size"], "cache_version": r["version"],
            "record_consistent": r["consistent"], "raw_ui_path": r["raw_ui_path"],
            "replay_index": r["replay_index"],
        })
    return out
