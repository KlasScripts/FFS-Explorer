"""Evidence locations (EVIDENCE_LOCATIONS.md): the jump menu's per-version
candidates, the shared evidence folders (scan_rules), and the warning for
an OS version whose locations were not checked."""
import json
import os

import pytest

import evidence_shortcuts as es
import os_coverage
import scan_rules

ROOT = os.path.join(os.path.dirname(__file__), '..')

# Jump targets deliberately outside the evidence folders (too large, no
# user data to type-scan): app executables only.
_NOT_SCANNED = {'containers/Bundle/Application'}


def _in_scope(path, platform):
    m = lambda p, q: not q.rstrip('/') or p == q.rstrip('/') or p.startswith(q.rstrip('/') + '/')
    return (any(m(path, q) for q in scan_rules.include_prefixes(platform))
            and not any(m(path, q) for q in scan_rules.exclude_prefixes(platform)))


@pytest.mark.parametrize('platform, items', [
    ('ios', es.IOS_SHORTCUTS), ('android', es.android_shortcuts()),
    ('android', es.android_shortcuts(user=10))])
def test_every_jump_target_is_an_evidence_folder(platform, items):
    """Header Scan and the other scans cover every place the jump menu
    calls evidence (a pattern is checked by its fixed part)."""
    missing = []
    for trail, entry in es.leaves(items):
        for cand in es.candidates_of(entry):
            fixed = cand.split('*')[0].split('{')[0].rstrip('/')
            if fixed in _NOT_SCANNED:
                continue
            if not _in_scope(fixed, platform) and not _in_scope(fixed + '/x', platform):
                missing.append((' > '.join(trail), cand))
    assert not missing, missing


def test_user_media_looks_in_every_scan_folder():
    """User Media uses the scan folders themselves (owner, 2026-12-12); the
    "media_folder" rows are only the Selected Only tree's landmarks."""
    from adapters.ffs import FfsAdapter
    for fmt in (FfsAdapter.FORMAT_CELLEBRITE, FfsAdapter.FORMAT_ZIP_EXTRAS, FfsAdapter.FORMAT_GRAYKEY):
        ad = FfsAdapter(fmt, 'filesystem2', 'filesystem1')
        assert ad.user_media_folders() == ad.scan_folders()
    assert set(scan_rules.media_folder_prefixes('android')) == {'data/media/'}
    assert set(scan_rules.media_folder_prefixes('ios')) == {'mobile/Media/DCIM', 'mobile/Media/PhotoData'}


@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_rule_files_are_well_formed(platform):
    """An exclude list since 2026-12-13 (owner): every row is either a
    folder that holds no user data, with its reason and what it was
    checked against, or a Selected Only landmark (media_folder)."""
    with open(os.path.join(ROOT, 'config', f'scan_rules_{platform}.json'), encoding='utf-8') as f:
        rules = json.load(f)['rules']
    paths = [r['path'] for r in rules]
    assert len(paths) == len(set(paths)), "a folder is listed twice"
    for r in rules:
        assert 'user_media' not in r, r            # one folder list since 2026-12-12
        assert not r['path'].startswith(('/', 'private/var/')), r   # canonical form
        if r.get('media_folder'):
            assert r['media_folder'] == 1 and 'include' not in r, r
            continue
        if r.get('embedded_media_exclude'):        # sweep only, still in scope (2026-12-13)
            assert r['embedded_media_exclude'] == 1 and 'include' not in r, r
            assert r.get('why', '').strip() and r.get('checked', '').strip(), r
            continue
        assert r.get('include') == 0, r           # no include rows: everything else is in
        assert r.get('why', '').strip() and r.get('checked', '').strip(), r
    assert scan_rules.include_prefixes(platform) == ('',)


def test_android_covers_other_users_and_device_encrypted_data():
    """Every user's folders (second users, work profile, Secure Folder,
    Private Space) are in: no exclude sits in a per-user data folder."""
    exc = scan_rules.exclude_prefixes('android')
    for p in ('data/user/', 'data/user_de/', 'data/system/', 'data/system_ce/',
              'data/system_de/', 'data/misc/', 'data/misc_ce/', 'data/misc_de/',
              'data/media/', 'data/data/', 'data/overlays/sticker/'):
        for u in ('', '0/', '10/', '150/'):
            assert _in_scope(p + u + 'x', 'android'), p + u
    assert not any(e.startswith(('data/user', 'data/media', 'data/data', 'data/system',
                                 'data/misc')) for e in exc), exc


def test_resolve_takes_the_first_location_this_extraction_has():
    folders = {'data/system/users/0', 'mobile/Library/CallHistoryDB'}
    files = {'mobile/Containers/Shared/AppGroup/B-UUID/NoteStore.sqlite',
             'mobile/Containers/Shared/AppGroup/A-UUID/NoteStore.sqlite',
             'data/system_ce/0/accounts_ce.db'}
    # newest location listed first, older one used only when it is absent
    assert es.resolve(('data/system/users/0', 'data/data/x'), folders, files) == 'data/system/users/0'
    assert es.resolve(('nope', 'mobile/Library/CallHistoryDB'), folders, files) == \
        'mobile/Library/CallHistoryDB'
    # a file target
    assert es.resolve(('data/system_ce/0/accounts_ce.db',), folders, files) == \
        'data/system_ce/0/accounts_ce.db'
    # a pattern opens the folder of its first match, in a fixed order
    assert es.resolve(('mobile/Containers/Shared/AppGroup/*/NoteStore.sqlite',), folders, files) == \
        'mobile/Containers/Shared/AppGroup/A-UUID'
    # nothing there: None, never the nearest existing folder
    assert es.resolve(('mobile/Library/Notes',), folders, files) is None


def test_resolve_applies_the_graykey_prefix():
    gk = lambda p: p if p.startswith('private/') else 'private/var/' + p
    assert es.resolve(('Keychains',), {'private/var/Keychains'}, set(), adapt=gk) == \
        'private/var/Keychains'
    assert es.resolve(('Keychains',), {'private/var/Keychains'}, set()) is None


def test_ios_jump_paths_are_written_without_private_var():
    """Cellebrite ui_paths drop private/var/; GrayKey gets it from
    prefix_shortcut. A hard-coded prefix finds nothing on Cellebrite."""
    for _trail, entry in es.leaves(es.IOS_SHORTCUTS):
        for cand in es.candidates_of(entry):
            assert not cand.startswith('private/'), cand


def test_os_coverage_warning():
    assert os_coverage.warning('iOS', '17.5.1') is None
    assert os_coverage.warning('Android', '14') is None
    assert os_coverage.warning('Android', '15') is None
    newer = os_coverage.warning('iOS', '26.1')
    assert 'iOS 26.1, newer' in newer and 'iOS 17' in newer and 'moved' in newer
    assert 'older' in os_coverage.warning('Android', '12')
    assert 'could not be read' in os_coverage.warning('Android', '')
    assert 'could not be read' in os_coverage.warning('Android', 'Baklava')
    rows = [('Make', 'Google', 'UFD'), ('Android Version', '16', 'build.prop')]
    assert os_coverage.version_of(rows, 'Android') == '16'
    assert os_coverage.version_of(rows, 'iOS') == ''


# ── several Android users on one phone ─────────────────────────────────────

def _folders_with_work_profile():
    """Layout of an Android 16 emulator with a managed work profile (user
    10), as observed in Grok's lab: separate per-user trees; data/data is
    user 0 only."""
    return {'data/data', 'data/data/com.android.chrome', 'data/user', 'data/user/0',
            'data/user/10', 'data/user/10/com.android.chrome',
            'data/user/10/com.android.chrome/app_chrome/Default',
            'data/data/com.android.chrome/app_chrome/Default',
            'data/user_de', 'data/user_de/0', 'data/user_de/10',
            'data/media', 'data/media/0', 'data/media/10', 'data/media/10/DCIM',
            'data/system_ce', 'data/system_ce/0', 'data/system_ce/10',
            'data/system/users', 'data/system/users/0', 'data/system/users/10',
            'data/user_de/150'}


def test_users_are_read_from_the_extraction():
    assert es.android_users(_folders_with_work_profile()) == [0, 10, 150]
    assert es.android_users({'data/data', 'data/user_de/0'}) == [0]
    # a numeric folder somewhere else is not a user
    assert es.android_users({'data/data', 'data/app/12', 'data/user/0/x/5'}) == [0]


def test_another_users_entries_never_point_at_user_0():
    for _trail, entry in es.leaves(es.android_shortcuts(user=10)):
        for cand in es.candidates_of(entry):
            assert not cand.startswith('data/data'), cand
            assert '/0/' not in cand and not cand.endswith('/0'), cand
    labels = [e[0] for _t, e in es.leaves(es.android_shortcuts(user=10))]
    assert 'Wi-Fi Networks' not in labels        # device-wide: owner's menu only
    assert "App Data (user 10)" in labels


def test_work_profile_chrome_is_its_own_entry():
    folders = _folders_with_work_profile()
    def chrome(user):
        entry = next(e for _t, e in es.leaves(es.android_shortcuts(user=user)) if e[0] == 'Chrome')
        return es.resolve(es.candidates_of(entry), folders, set())
    assert chrome(0) == 'data/data/com.android.chrome/app_chrome/Default'
    assert chrome(10) == 'data/user/10/com.android.chrome/app_chrome/Default'
    dcim = next(e for _t, e in es.leaves(es.android_shortcuts(user=10)) if e[0] == 'Photos (DCIM)')
    assert es.resolve(es.candidates_of(dcim), folders, set()) == 'data/media/10/DCIM'


def test_user_type_label():
    work = b'<?xml version="1.0"?><user id="10" type="android.os.usertype.profile.MANAGED" flags="4144" />'
    assert es.user_type_label(work) == 'work profile'
    private = b'<user id="11" type="android.os.usertype.profile.PRIVATE" />'
    assert es.user_type_label(private) == 'Private Space'
    odd = b'<user id="150" type="com.example.usertype.profile.VAULT" />'
    assert es.user_type_label(odd) == 'profile.VAULT'             # not guessed
    old_work = b'<user id="10" flags="48" />'                    # 0x20 managed profile
    assert es.user_type_label(old_work) == 'work profile'
    named = b'<user id="12" type="android.os.usertype.full.SECONDARY"><name>Someone</name></user>'
    assert es.user_type_label(named) == 'secondary user'          # never the name
    assert es.user_type_label(b'') is None
    assert es.user_type_label(b'not xml') is None
    assert es.users_summary([0, 10], {0: 'owner', 10: 'work profile'}) == \
        'This extraction has 2 users: 0 (owner), 10 (work profile)'


# The Android test-phone captures live in the private ffs-lab-data repo,
# not in this public one (2026-11-29): FFS_LAB_DATA, else ffs-lab-data
# beside this checkout. Skipped where it is not cloned.
_LAB_DATA = os.environ.get('FFS_LAB_DATA') or os.path.join(os.path.dirname(os.path.abspath(ROOT)), 'ffs-lab-data')
_ALICE = os.path.join(_LAB_DATA, 'alice_work_profile_user10')


@pytest.mark.skipif(not os.path.isdir(_ALICE), reason="Alice lab fixture not on this machine")
def test_user_type_from_real_android_16_abx():
    """data/system/users/<id>.xml as Android 16 writes it (ABX), from
    Grok's lab emulator with a managed work profile (user 10)."""
    def label(name):
        with open(os.path.join(_ALICE, name), 'rb') as f:
            return es.user_type_label(f.read())
    assert label('10.xml') == 'work profile'
    assert label('0.xml') == 'owner'
    assert label('10.decoded.xml') == 'work profile'   # same file as plain XML


def test_notes_found_by_app_group_without_a_search():
    """B-89: Notes' folder comes from the GUID map (group.com.apple.notes),
    not a search of every file; the '*' search is the fallback."""
    notes = next(e for _t, e in es.leaves(es.IOS_SHORTCUTS) if e[0] == 'Notes')
    c = es.candidates_of(notes)
    g = 'mobile/Containers/Shared/AppGroup/'
    files = {g + 'B/NoteStore.sqlite': {}, g + 'A/NoteStore.sqlite': {}}
    groups = es.app_groups({'B': 'group.com.apple.notes', 'A': 'group.other',
                            'C': 'com.apple.mobilenotes'})
    assert groups == {'group.com.apple.notes': ['B'], 'group.other': ['A']}
    gk = lambda p: p if p.startswith('private/') else 'private/var/' + p

    class NoScan(dict):
        def __iter__(self):
            raise AssertionError('scanned every file')
    assert es.resolve(c, set(), NoScan(files), groups=groups) == g + 'B'
    # group not in the map: the search, as before
    assert es.resolve(c, set(), files, groups={}) == g + 'A'
    # group's folder without NoteStore.sqlite: the next candidate
    assert es.resolve(c, {'mobile/Library/Notes'}, {}, groups=groups) == 'mobile/Library/Notes'
    # GrayKey paths
    assert es.resolve(c, set(), {'private/var/' + g + 'B/NoteStore.sqlite': {}}, adapt=gk,
                      groups=groups) == 'private/var/' + g + 'B'
