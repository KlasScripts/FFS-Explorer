"""scan_rules.py — the one shared ruleset of folder-prefix rules consumed
by all four "where does real user/app data live, vs. system/app noise"
features in this app: the header-scan tiers, nested-archive discovery,
the embedded sqlite/plist sweep, and the Media Browser's "User Media"
view (the same folders for all four since 2026-12-12). Added 2026-10-10, direct request/design discussion: these four
features had independently drifted (archive_discovery_folders() was
missing folders scan_folders() had, purely by accident), and a header-
scan-only Caches include/exclude mechanism was built then found to not
generalize cleanly to the other three — the real fix is ONE list, not
N hand-maintained ones.

Platform-split (scan_rules_ios.json / scan_rules_android.json), same
reasoning as embedded_media_skip_list.py's own platform split: iOS and
Android paths share no vocabulary at all ('mobile/Containers/...' vs
'data/data/...'), so a platform column on a single merged list would
always be a trivial 1:1 mirror of which file a row lives in — a case is
also always exactly one platform. Shipped, git-tracked defaults in
config/ (unlike embedded_media_skip_list's empty-until-populated files)
since this ruleset is the app's own built-in definition of "what's user
data," not something an examiner builds up by hand over time.

Since 2026-12-13 (owner) the files are an EXCLUDE list: "rather than an
include list ... have an exclude this and then the reason why", and "less
risk than an include if things change": a folder Apple, Google or an app
adds later is scanned by default instead of silently missed (the include
list had missed Shared with You, the paired watch's notification pictures,
Siri/share-sheet images and Samsung's My Emoji stickers). The base scope
is the whole user partition (include_prefixes() gives the one prefix '').

Each rule: {"path": str, ...} with:
  - "include": 0 = a folder that holds no user data, left out of all of
    these features AND Keyword Search's "All User Data"; with "why" (the
    reason, shown in Preferences ▸ Media & Views) and "checked" (what it
    was checked against). "path" is CANONICAL (Cellebrite-format for iOS,
    no "private/var/" prefix) — FfsAdapter applies prefix_shortcut() per
    path for a GrayKey case. Android has no such prefix quirk.
    The examiner's shared ignore list (user_media_ignore_list.py: an app
    such as Netflix, or icon patterns) is taken out of every feature but
    the header scan and Keyword Search on top of these rows
    (FfsAdapter.ignore_test).
  - "media_folder": 1 (optional) — the folder IS a media folder (DCIM,
    PhotoData, Android's data/media): the "Selected Only" tree stops
    opening folders there (media_folder_prefixes()). Only a landmark for
    the tree; it says nothing about scope.
  - "embedded_media_exclude": 1 (optional, default absent/0) — carves a
    row OUT of the embedded sqlite/plist sweep specifically, while it
    stays in scope for header-scan/nested-archive-discovery (see
    embedded_media_excludes() below). One-directional ("too expensive
    here"), with "why" and "checked" like an exclude row; first used
    2026-12-13 for Android's data/vendor/mbrain (owner). A folder the examiner wants left
    out of everything goes on the shared ignore list
    (user_media_ignore_list.py) instead, not in this file.

Deliberately NOT the same thing as embedded_media_skip_list.py's own
per-case/per-platform "this one database is never worth scanning" list —
that's a different, narrower, user-editable exception list layered
*within* whatever this module says is in scope, not a replacement for it.
"""

import json
import os
import sys

_PLATFORMS = ('ios', 'android')
_cache = {p: {"stat": None, "rules": None} for p in _PLATFORMS}


def _check_platform(platform: str) -> str:
    if platform not in _PLATFORMS:
        raise ValueError(f"platform must be 'ios' or 'android', got {platform!r}")
    return platform


def store_path(platform: str) -> str:
    """Location of config/scan_rules_<platform>.json — same dev/frozen
    path convention as hardware_models.json (resource_path() in
    ffs-explorer.py), re-derived here since this module has no Qt/GUI
    dependency and shouldn't import from ffs-explorer.py."""
    _check_platform(platform)
    name = f"scan_rules_{platform}.json"
    base = getattr(sys, "_MEIPASS",
                   os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "config", name)


def load_rules(platform: str) -> list[dict]:
    """Return the raw rule dicts for *platform*, cached by file mtime+size.
    A missing/unreadable file returns [] rather than raising — every real
    caller goes through include_prefixes()/exclude_prefixes()/
    media_folder_prefixes() below, for which an empty list is a safe (if
    maximally conservative) fallback."""
    _check_platform(platform)
    path = store_path(platform)
    cache = _cache[platform]
    try:
        st = os.stat(path)
        stat = (st.st_mtime_ns, st.st_size)
    except OSError:
        cache["stat"], cache["rules"] = None, []
        return []
    if cache["stat"] == stat and cache["rules"] is not None:
        return cache["rules"]
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        rules = [r for r in raw.get("rules", [])
                 if isinstance(r, dict) and r.get("path")]
    except Exception:
        rules = []
    cache["stat"], cache["rules"] = stat, rules
    return rules


def include_prefixes(platform: str) -> tuple[str, ...]:
    """The base scope before exclude_prefixes(): the whole user partition
    (owner, 2026-12-13: an exclude list, not an include list), given as
    the one prefix '' (every path starts with it; FfsAdapter.prefix_shortcut
    turns it into 'private/var/' for a GrayKey iOS case). Callers that
    match "folder + '/'" go through folder_match() so '' keeps meaning
    everything. *platform* is still checked."""
    _check_platform(platform)
    return ('',)


def exclude_prefixes(platform: str) -> tuple[str, ...]:
    """Canonical include=0 path prefixes for *platform*: the folders that
    hold no user data (each row's 'why'); a path is in scope unless it
    is under one of these."""
    return tuple(r["path"] for r in load_rules(platform) if r.get("include") == 0)


def exclude_rules(platform: str) -> list[tuple[str, str, str]]:
    """(path, why, checked) for every exclude row, for Preferences ▸ Media
    & Views' "Folders That Aren't User Data" list."""
    return [(r["path"], r.get("why", ""), r.get("checked", ""))
            for r in load_rules(platform) if r.get("include") == 0]


def folder_match(prefixes) -> tuple[frozenset, tuple]:
    """(exact, starts) for "path is one of *prefixes* or inside one":
    exact names, and the prefixes each with a trailing '/'. A '' prefix
    (the whole partition, include_prefixes) gives a '' start, which every
    path matches."""
    norm = [p.rstrip('/') for p in prefixes]
    return frozenset(n for n in norm if n), tuple((n + '/') if n else '' for n in norm)


def embedded_media_excludes(platform: str) -> tuple[str, ...]:
    """Canonical prefixes carved OUT of the embedded sqlite/plist sweep
    specifically — added 2026-10-10, direct request: a folder can stay
    in scope for header-scan/nested-archive-discovery (cheap: extension
    check, or a magic-byte read) while being excluded from embedded-
    media (expensive: opens and parses every sqlite/plist inside it)
    because the examiner has judged that tradeoff not worth the time for
    THIS folder specifically. A plain additional denylist on top of
    exclude_prefixes(), because this
    is a one-directional "too expensive here" carve-out, never a "scan
    this ADDITIONALLY, even though it's excluded everywhere else" case.
    A row is added only once a folder is confirmed to hold no media
    (owner, 2026-12-13: data/vendor/mbrain, every database checked);
    never invented speculatively."""
    return tuple(r["path"] for r in load_rules(platform)
                 if r.get("embedded_media_exclude") == 1)


def embedded_media_exclude_rules(platform: str) -> list[tuple[str, str, str]]:
    """(path, why, checked) for every embedded_media_exclude row, for the
    "Folders That Aren't User Data" dialog."""
    return [(r["path"], r.get("why", ""), r.get("checked", ""))
            for r in load_rules(platform) if r.get("embedded_media_exclude") == 1]


def media_folder_prefixes(platform: str) -> tuple[str, ...]:
    """Canonical prefixes marked "media_folder" (DCIM, PhotoData,
    Android's data/media): where the "Selected Only" tree stops opening
    folders. Not a scope: see this module's own docstring."""
    return tuple(r["path"] for r in load_rules(platform) if r.get("media_folder") == 1)
