"""Chrome reports declaring chromium_profiles are also made for each
Chromium-based browser, with its package and profile folder (2026-12-20)."""
import chromium_profiles as cp
from artifact_runner import load_artifacts


def test_profile_paths_map_to_each_browser():
    opera = next(b for b in cp.BROWSERS if b['key'] == 'opera')
    samsung = next(b for b in cp.BROWSERS if b['key'] == 'samsung')
    assert cp.profile_path('app_chrome/Default/History', opera) == 'app_opera/History'
    assert cp.profile_path('app_chrome/segmentation_platform/ukm_db', opera) == 'app_opera/segmentation_platform/ukm_db'
    assert cp.profile_path('app_chrome/Default/Cookies', samsung) == 'app_sbrowser/Default/Cookies'
    assert cp.profile_path('databases/x.db', samsung) == 'databases/x.db'


def test_reports_are_made_per_browser_with_their_deleted_reports():
    mods = dict(load_artifacts('android')[0])
    brave = mods['chrome_web_history__brave']
    assert (brave.name, brave.app_path, brave.files['history'], brave.chromium_of) == (
        'Brave Web History', 'data/data/com.brave.browser', 'app_chrome/Default/History', 'chrome_web_history')
    deleted = mods['chrome_deleted_history__brave']
    assert deleted.deleted_of == 'chrome_web_history__brave' and deleted.app_group_label == 'Brave'
    assert mods['chrome_sessions__opera'].chromium_profile == 'app_opera'
    for key, browser in (('brave', 'Brave'), ('edge', 'Edge'), ('opera', 'Opera'), ('samsung', 'Samsung Internet')):
        made = {name: mod for name, mod in mods.items() if name.endswith(f'__{key}')}
        apps = {spec['app_name'] for mod in made.values() for spec in (getattr(mod, 'timeline_fields', None) or {}).values()}
        assert apps and all(app.startswith(browser) for app in apps), apps
    assert mods['chrome_web_history'].timeline_fields['timestamp']['app_name'] == 'Chrome'   # the original is kept
    assert 'chrome_web_history__brave__brave' not in mods          # made once, from the Chrome report


def test_examiner_added_browser_is_read_and_marked(tmp_path, monkeypatch):
    import json
    listed = tmp_path / 'chromium_browsers.json'
    listed.write_text(json.dumps({'browsers': [
        {'label': 'Kiwi', 'package': 'com.kiwibrowser.browser', 'root': 'app_chrome', 'profile': 'app_chrome/Default'},
        {'label': 'Bad', 'package': 'x'},                                     # incomplete: ignored
        {'label': 'Brave again', 'package': 'com.brave.browser', 'root': 'a', 'profile': 'a'}]}))  # already listed
    monkeypatch.setattr(cp, 'user_list_path', lambda: str(listed))
    added = cp.user_browsers()
    assert [(b['key'], b['label'], b['user_added']) for b in added] == [('com_kiwibrowser_browser', 'Kiwi', True)]
    mod = cp.browser_module('chrome_web_history', dict(load_artifacts('android')[0])['chrome_web_history'], added[0])
    assert mod.app_path == 'data/data/com.kiwibrowser.browser' and 'not checked by FFS Explorer' in mod.description


def test_web_browsers_lists_profiles_and_support(monkeypatch):
    from adapters.ffs import FfsAdapter
    mods = dict(load_artifacts('android')[0])
    roles = (b'<?xml version="1.0"?><roles><role name="android.app.role.BROWSER">'
             b'<holder name="com.android.chrome" /></role></roles>')
    files = {
        'Dump/data/data/com.android.chrome/app_chrome/Default/History': b'x',
        'Dump/data/data/com.android.chrome/app_chrome/Profile 1/Cookies': b'x',
        'Dump/data/data/com.brave.browser/app_chrome/Default/Cookies': b'x',
        'Dump/data/data/com.vivaldi.browser/app_chrome/Default/History': b'x',
        'Dump/data/data/com.facebook.orca/app_browser_proc_webview/Cookies': b'x',
        'Dump/data/data/org.mozilla.firefox/files/places.sqlite': b'x',
        'Dump/data/misc_de/0/apexdata/com.android.permission/roles.xml': roles,
    }
    monkeypatch.setattr(cp, 'user_list_path', lambda: '/nonexistent')
    rows = mods['web_browsers'].run({'_zip_names': list(files), '_read_zip_bytes': files.get,
                                     '_adapter': FfsAdapter(FfsAdapter.FORMAT_CELLEBRITE, 'Dump', 'Dump', False)})
    got = {(r['package'], r['profile']): (r['supported'], r['default_browser']) for r in rows}
    assert got == {
        ('com.android.chrome', 'app_chrome/Default'): ('Yes', 'Yes'),
        ('com.android.chrome', 'app_chrome/Profile 1'): ('No', 'Yes'),       # a profile the reports do not read
        ('com.brave.browser', 'app_chrome/Default'): ('Yes', ''),
        ('com.vivaldi.browser', 'app_chrome/Default'): ('No', ''),          # not assumed to be Chrome's layout
        ('org.mozilla.firefox', 'files'): ('No', ''),
    }
