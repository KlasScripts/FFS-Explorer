"""chromium_profiles.py — Chromium-based browsers read by the Chrome reports
(owner, 2026-12-20). A Chrome report that declares `chromium_profiles =
True` is also made, by the loader, as one report per browser below: the
same declarations with that browser's package and profile folder, so its
History, cookies, sessions... are read the same way, and Record hex,
deleted records and links work as for Chrome. Each sits under its browser's
app group.

A browser is listed only once its profile layout was seen on a test image
(2026-12-20, Android 14 Josh Hickman unless noted): Chrome, Brave and Edge
keep app_chrome/Default (the profile) under app_chrome (the root, where
segmentation_platform is); Opera keeps its profile files straight in
app_opera; Samsung Internet keeps app_sbrowser/Default (CTF26 Android 14).
Qt-free.
"""
import copy
import json
import os
import re
import sys
import types

CHROME = {'label': 'Chrome', 'package': 'com.android.chrome',
          'root': 'app_chrome', 'profile': 'app_chrome/Default'}

BROWSERS = (
    {'key': 'brave', 'label': 'Brave', 'package': 'com.brave.browser',
     'root': 'app_chrome', 'profile': 'app_chrome/Default'},
    {'key': 'edge', 'label': 'Edge', 'package': 'com.microsoft.emmx',
     'root': 'app_chrome', 'profile': 'app_chrome/Default'},
    {'key': 'opera', 'label': 'Opera', 'package': 'com.opera.browser',
     'root': 'app_opera', 'profile': 'app_opera'},
    {'key': 'samsung', 'label': 'Samsung Internet', 'package': 'com.sec.android.app.sbrowser',
     'root': 'app_sbrowser', 'profile': 'app_sbrowser/Default'},
)


USER_FILE = "chromium_browsers.json"


def user_list_path() -> str:
    """The examiner's own list of Chromium browsers to read (next to the exe
    when frozen, else config/): {"browsers": [{"label", "package", "root",
    "profile"}]}, e.g. a browser the Web Browsers report lists as not
    supported."""
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(sys.executable), USER_FILE)
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", USER_FILE)


def user_browsers() -> list:
    """The browsers the examiner added (their layout not checked by FFS
    Explorer), each with a key from its package; [] when there is no list."""
    try:
        with open(user_list_path(), encoding="utf-8") as f:
            entries = json.load(f).get("browsers", [])
    except (OSError, ValueError, AttributeError):
        return []
    known = {b['package'] for b in BROWSERS} | {CHROME['package']}
    out = []
    for e in entries if isinstance(entries, list) else ():
        if not isinstance(e, dict) or not all(isinstance(e.get(k), str) and e[k] for k in
                                              ('label', 'package', 'root', 'profile')):
            continue
        if e['package'] in known:
            continue
        key = re.sub(r'[^a-z0-9]+', '_', e['package'].lower()).strip('_')
        out.append({'key': key, 'label': e['label'], 'package': e['package'], 'root': e['root'],
                    'profile': e['profile'], 'user_added': True})
    return out


def all_browsers() -> list:
    """BROWSERS (layout checked on a test image) and the examiner's own."""
    return list(BROWSERS) + user_browsers()


def profile_path(subpath: str, browser: dict) -> str:
    """A path the Chrome report declares (app_chrome/Default/..., or
    app_chrome/... for the profile root) as *browser* keeps it."""
    for chrome, own in ((CHROME['profile'] + '/', browser['profile'] + '/'),
                        (CHROME['root'] + '/', browser['root'] + '/')):
        if subpath.startswith(chrome):
            return own + subpath[len(chrome):]
    return subpath


def _renamed(text, label):
    if isinstance(text, str) and text.startswith('Chrome'):
        return label + text[len('Chrome'):]
    return text


def _timeline_fields(fields, label):
    """The times a report declares, naming this browser as the app."""
    return {column: {**spec, 'app_name': _renamed(spec.get('app_name'), label)}
            for column, spec in fields.items()}


def browser_module(script: str, mod, browser: dict):
    """The report *mod* (script name *script*) made for *browser*."""
    clone = types.ModuleType(f"{script}__{browser['key']}")
    clone.__dict__.update({k: v for k, v in vars(mod).items() if not k.startswith('__')})
    clone.__file__ = getattr(mod, '__file__', None)
    clone.chromium_browser = browser['label']
    clone.chromium_profile = browser['profile']
    clone.chromium_of = script
    clone.name = _renamed(getattr(mod, 'name', script), browser['label'])
    clone.app_path = f"data/data/{browser['package']}"
    clone.app_group_label = browser['label']
    for attr in ('files', 'optional_files'):
        if isinstance(getattr(mod, attr, None), dict):
            setattr(clone, attr, {k: profile_path(v, browser) for k, v in getattr(mod, attr).items()})
    if getattr(mod, 'timeline_fields', None):
        clone.timeline_fields = _timeline_fields(mod.timeline_fields, browser['label'])
    if getattr(mod, 'existence_check_paths', None):
        clone.existence_check_paths = [profile_path(p, browser) for p in mod.existence_check_paths]
    if isinstance(getattr(mod, 'description', None), str):
        added = (" Added by the examiner in chromium_browsers.json: this layout was not "
                 "checked by FFS Explorer." if browser.get('user_added') else "")
        clone.description = (f"{browser['label']} ({browser['package']}), a Chromium-based browser: "
                             f"read as for Chrome, from its own profile ({browser['profile']}).{added}\n\n"
                             + mod.description)
    if getattr(mod, 'deleted_tables', None):
        tables = copy.deepcopy(mod.deleted_tables)
        for entry in tables:
            entry['script'] = f"{entry['script']}__{browser['key']}"
            entry['name'] = _renamed(entry.get('name'), browser['label'])
            entry['app_group_label'] = browser['label']
            if entry.get('timeline_fields'):
                entry['timeline_fields'] = _timeline_fields(entry['timeline_fields'], browser['label'])
        clone.deleted_tables = tables
    return clone
