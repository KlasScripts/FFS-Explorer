"""The shipped embedded-media skip list reaches every install: copied into
the editable list next to the exe, new entries added on upgrade, and an
entry the examiner removed stays removed."""
import json
import os
import sys

import embedded_media_skip_list as sl

MOM = 'com.toyopagroup.picaboo/Documents/gallery_data_object/*/scdb-27.sqlite3.mom'


def _install(tmp_path, monkeypatch, shipped):
    exe_dir = tmp_path / 'ffs-explorer'
    seed_dir = exe_dir / '_internal' / 'config'
    seed_dir.mkdir(parents=True, exist_ok=True)
    (seed_dir / 'embedded_media_skip_list_ios.json').write_text(
        json.dumps({'version': 1, 'platform': 'ios', 'entries': shipped}))
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(exe_dir / '_internal'), raising=False)
    monkeypatch.setattr(sys, 'executable', str(exe_dir / 'ffs-explorer.exe'))
    sl._seed_merged['ios'] = False          # a new run of the app
    sl._cache['ios'] = {'stat': None, 'data': None}
    return exe_dir / 'embedded_media_skip_list_ios.json'


def test_new_install_gets_the_shipped_list(tmp_path, monkeypatch):
    user_file = _install(tmp_path, monkeypatch, [MOM])
    assert sl.load('ios') == [MOM]
    assert user_file.exists()


def test_removed_entry_stays_removed_and_upgrade_adds_new(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, [MOM])
    sl.load('ios')
    sl.add_entry('my_own.db', 'ios', 'an SDK cache', 'opened it')
    sl.remove_entry(MOM, 'ios')
    _install(tmp_path, monkeypatch, [MOM])                 # restart, same release
    assert sl.load('ios') == ['my_own.db']
    _install(tmp_path, monkeypatch, [MOM, 'new_in_release.db'])   # upgrade
    assert sl.load('ios') == ['my_own.db', 'new_in_release.db']


def test_not_frozen_uses_config_and_no_seed():
    assert sl.bundled_seed_path('ios') is None
    assert sl.store_path('ios').endswith(os.path.join('config', 'embedded_media_skip_list_ios.json'))


def test_user_media_ignore_list_seed(tmp_path, monkeypatch):
    import user_media_ignore_list as ul
    exe_dir = tmp_path / 'ffs-explorer'
    seed_dir = exe_dir / '_internal' / 'config'
    seed_dir.mkdir(parents=True)
    (seed_dir / 'user_media_ignore_list.json').write_text(
        json.dumps({'version': 1, 'entries': ['*@2x.png*', '*.9.png']}))
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(exe_dir / '_internal'), raising=False)
    monkeypatch.setattr(sys, 'executable', str(exe_dir / 'ffs-explorer.exe'))

    def restart():
        monkeypatch.setattr(ul, '_seed_merged', False)
        ul._cache.update(stat=None, data=None)

    restart()
    assert ul.load() == ['*.9.png', '*@2x.png*']        # new install
    ul.remove_entry('*.9.png')
    ul.add_entries(['private/var/mine'])
    restart()
    assert ul.load() == ['*@2x.png*', 'private/var/mine']   # removal sticks


def _install_with(tmp_path, monkeypatch, shipped, details):
    user = _install(tmp_path, monkeypatch, shipped)
    seed = tmp_path / 'ffs-explorer' / '_internal' / 'config' / 'embedded_media_skip_list_ios.json'
    seed.write_text(json.dumps({'version': 2, 'platform': 'ios', 'entries': shipped,
                                'details': details}))
    return user


def test_every_entry_says_why(tmp_path, monkeypatch):
    """2026-12-13: an entry is added with its reason, shown in View/Edit
    List; none can be added without one, and removing drops it."""
    import pytest
    _install_with(tmp_path, monkeypatch, [MOM], {MOM: {'why': 'empty', 'checked': 'iOS 17'}})
    with pytest.raises(ValueError):
        sl.add_entry('x.db', 'ios', '  ')
    sl.add_entry('x.db', 'ios', 'ad SDK cache', 'opened on a case')
    r = {x['entry']: x for x in sl.rules('ios')}
    assert r['x.db'] == {'entry': 'x.db', 'why': 'ad SDK cache', 'checked': 'opened on a case'}
    assert r[MOM]['why'] == 'empty'
    sl.remove_entry('x.db', 'ios')
    assert 'x.db' not in json.load(open(sl.store_path('ios')))['details']


def test_shipped_reasons_reach_an_install_that_already_has_the_entries(tmp_path, monkeypatch):
    user = _install(tmp_path, monkeypatch, [MOM])
    sl.load('ios')                                   # an older release: no reasons
    assert sl.rules('ios')[0]['why'] == ''
    _install_with(tmp_path, monkeypatch, [MOM], {MOM: {'why': 'empty db', 'checked': 'c'}})
    sl.load('ios')                                   # upgrade
    assert sl.rules('ios')[0]['why'] == 'empty db'
    # an examiner's own reason is never overwritten
    d = json.load(open(user)); d['details'][MOM]['why'] = 'mine'; user.write_text(json.dumps(d))
    _install_with(tmp_path, monkeypatch, [MOM], {MOM: {'why': 'empty db', 'checked': 'c'}})
    sl.load('ios')
    assert sl.rules('ios')[0]['why'] == 'mine'


def test_shipped_lists_give_every_entry_a_reason():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for plat in ('ios', 'android'):
        with open(os.path.join(root, 'config', f'embedded_media_skip_list_{plat}.json')) as f:
            doc = json.load(f)
        for e in doc['entries']:
            d = doc['details'][e]
            assert d['why'].strip() and d['checked'].strip(), e


def test_withdrawn_entry_leaves_installs_but_not_the_examiners_own(tmp_path, monkeypatch):
    """2026-12-13: MapTiles.sqlitedb (street-level photos of places) was
    withdrawn: an install that was given it loses it on upgrade; the same
    entry added by the examiner themselves would stay."""
    MT = 'mobile/Library/Caches/com.apple.geod/MapTiles/MapTiles.sqlitedb'
    user = _install(tmp_path, monkeypatch, [MOM, MT])
    assert MT in sl.load('ios')
    seed = tmp_path / 'ffs-explorer' / '_internal' / 'config' / 'embedded_media_skip_list_ios.json'
    _install(tmp_path, monkeypatch, [MOM])
    seed.write_text(json.dumps({'version': 2, 'platform': 'ios', 'entries': [MOM],
                                'withdrawn': {MT: 'street-level photos'}}))
    assert sl.load('ios') == [MOM]
    sl.add_entry(MT, 'ios', 'my own choice')            # examiner adds it back
    _install(tmp_path, monkeypatch, [MOM])
    seed.write_text(json.dumps({'version': 2, 'platform': 'ios', 'entries': [MOM],
                                'withdrawn': {MT: 'street-level photos'}}))
    assert MT in sl.load('ios')


def test_shipped_ios_list_withdraws_maptiles():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, 'config', 'embedded_media_skip_list_ios.json')) as f:
        doc = json.load(f)
    assert not any('MapTiles.sqlitedb' in e for e in doc['entries'])
    assert len([e for e in doc['withdrawn'] if 'MapTiles.sqlitedb' in e]) == 2
