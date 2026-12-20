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
    assert 'chrome_web_history__brave__brave' not in mods          # made once, from the Chrome report
