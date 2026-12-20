"""Web Browsers (Android): every app holding a web browser's profile, and
whether FFS Explorer's reports read it (owner, 2026-12-20: list the
browsers and show which are supported, so no layout is assumed to be
Chrome's).

Android has no "browser" app type to read (packages.xml's categoryHint has
none), so a browser is found by its own files: a Chromium profile (History
or Cookies in a folder app_<name>[/<profile>] of the app's data; an app's
embedded WebView, app_webview*, is not a browser and is left out) or a
Firefox / GeckoView profile (places.sqlite). The default browser is the
holder of android.app.role.BROWSER in roles.xml. Checked 2026-12-20: on
the Josh Hickman Android 14 image Chrome, Brave, Edge, Opera and Firefox
(Chrome the default); CTF26 Chrome and Samsung Internet; CTF25 Android 15
Chrome.
"""

name = "Web Browsers"
category = "Browsers"
description = (
    "Every app on the device holding a web browser's profile, one row per profile, and "
    "whether FFS Explorer's reports read it. Found by the browser's own files: a Chromium "
    "profile (History or Cookies under app_<name> in the app's data) or a Firefox / GeckoView "
    "profile (places.sqlite); Android records no 'browser' app type, and an app's embedded "
    "WebView is not listed. A Chromium profile can also belong to an app's own embedded "
    "engine rather than a browser app (WeChat's Crosswalk, app_xwalk_*, on the Android 15 test "
    "image). Default Browser is the holder of the browser role in roles.xml.\n\n"
    "Supported: Yes when the Chrome reports are made for that app and that profile folder "
    "(the browsers whose layout was checked on a test image, and any the examiner added). "
    "No says why: a browser not in the list (its layout is not assumed to be Chrome's: add "
    "it to chromium_browsers.json, with its profile folder, to have the Chrome reports read "
    "it), a profile folder the reports do not read (e.g. a second profile), or an engine no "
    "report reads (Firefox)."
)
device_wide = True
core_fields = ["browser", "engine", "profile", "default_browser", "supported", "note"]
link_fields = ["evidence_path"]

# A Chromium profile's History or Cookies, a Firefox / GeckoView places.sqlite.
_CHROMIUM = r"^data/data/([^/]+)/(app_(?![^/]*webview)[^/]+(?:/[^/]+)?)/(?:History|Cookies)$"
_GECKO = r"^data/data/([^/]+)/(.+)/places\.sqlite$"
_ROLES = "data/misc_de/0/apexdata/com.android.permission/roles.xml"


def _default_browsers(paths) -> set:
    """The packages holding android.app.role.BROWSER (roles.xml, text or ABX)."""
    from artifact_runner import read_ui_bytes
    from xml_spans import parse_with_spans
    raw = read_ui_bytes(paths, _ROLES)
    if not raw:
        return set()
    try:
        root, _spans = parse_with_spans(raw)
    except Exception:
        return set()
    return {h.get("name") for role in root.iter("role") if role.get("name") == "android.app.role.BROWSER"
            for h in role.iter("holder") if h.get("name")}


def run(paths):
    import re

    import chromium_profiles as cp
    from artifact_runner import archive_files

    read_by = {(cp.CHROME['package'], cp.CHROME['profile']): cp.CHROME}
    read_by.update({(b['package'], b['profile']): b for b in cp.all_browsers()})
    listed = {pkg: b for (pkg, _prof), b in read_by.items()}
    defaults = _default_browsers(paths)

    found = {}                                   # (package, profile) -> (engine, evidence path)
    for pattern, engine in ((_CHROMIUM, "Chromium"), (_GECKO, "Firefox (Gecko)")):
        for ui, _name in archive_files(paths, pattern):
            m = re.match(pattern, ui)
            found.setdefault((m.group(1), m.group(2)), (engine, ui))

    rows = []
    for (package, profile), (engine, evidence) in sorted(found.items()):
        browser = read_by.get((package, profile)) or listed.get(package)
        if engine != "Chromium":
            supported, note = "No", "No report reads Firefox / GeckoView profiles."
        elif (package, profile) in read_by:
            supported = "Yes"
            note = (f"Read by the Chrome reports made for {browser['label']}"
                    + (" (added by the examiner; layout not checked by FFS Explorer)."
                       if browser.get('user_added') else "."))
        elif package in listed:
            supported = "No"
            note = (f"This profile folder is not read: the reports read {listed[package]['profile']} "
                    f"for {listed[package]['label']}.")
        else:
            supported = "No"
            note = ("Not in the supported list: its layout is not assumed to be Chrome's. Add it to "
                    f"{cp.USER_FILE} (label, package, root, profile) to have the Chrome reports read it.")
        rows.append({
            "browser": browser['label'] if browser else package,
            "package": package,
            "engine": engine,
            "profile": profile,
            "default_browser": "Yes" if package in defaults else "",
            "supported": supported,
            "note": note,
            "evidence_path": evidence,
        })
    return rows
