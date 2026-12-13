"""The ignore list's app rules (owner, 2026-12-13): an app, its platform, the
folder skipped ('/' = the whole app), why, and what is still included. A
rule is stored as one entry string and stands for the app's paths on every
stage; Keyword Search and the header scan don't use the list."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import user_media_ignore_list as u


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / 'ignore.json'
    monkeypatch.setattr(u, 'store_path', lambda: str(path))
    monkeypatch.setattr(u, '_seed_merged', True)
    u._cache['stat'] = None
    yield path
    u._cache['stat'] = None


def test_ios_rule_covers_the_apps_containers():
    e = u.app_spec('ios', 'com.netflix.Netflix')
    assert e == 'app|ios|com.netflix.Netflix|/'
    m = u.matches_for(e)
    assert 'mobile/Containers/Data/Application/com.netflix.Netflix' in m
    assert u.is_ignored('mobile/Containers/Data/Application/com.netflix.Netflix/Library/Caches/a.jpg', m)
    assert u.is_ignored('mobile/Containers/Shared/AppGroup/com.netflix.Netflix/x.png', m)
    assert not u.is_ignored('mobile/Containers/Data/Application/com.netflix.NetflixOther/a.jpg', m)


def test_ios_folder_rule_skips_only_that_folder():
    m = u.matches_for(u.app_spec('ios', 'com.waze.iphone', '/Library/Caches/skins'))
    base = 'mobile/Containers/Data/Application/com.waze.iphone/'
    assert u.is_ignored(base + 'Library/Caches/skins/default/car.png', m)
    assert not u.is_ignored(base + 'Documents/user.db', m)
    assert not u.is_ignored(base + 'Library/Caches/com.waze.iphone/WazeURLCache/x.png', m)


def test_android_rule_covers_every_user_and_shared_storage():
    m = u.matches_for(u.app_spec('android', 'com.netflix.mediaclient'))
    for p in ('data/data/com.netflix.mediaclient/files/a.jpg',
              'data/user/10/com.netflix.mediaclient/cache/b.png',
              'data/user_de/0/com.netflix.mediaclient/x.png',
              'data/media/0/Android/data/com.netflix.mediaclient/files/c.mp4'):
        assert u.is_ignored(p, m), p
    assert not u.is_ignored('data/data/com.netflix.mediaclientx/a.jpg', m)
    sub = u.matches_for(u.app_spec('android', 'com.waze', 'waze/skins'))
    assert u.is_ignored('data/data/com.waze/waze/skins/default/moods/a.png', sub)
    assert not u.is_ignored('data/data/com.waze/user.db', sub)


@pytest.mark.parametrize('platform, app_id, folder', [
    ('windows', 'x', '/'), ('ios', '', '/'), ('ios', 'a/b', '/'), ('ios', 'a|b', '/'),
    ('android', 'com.x', 'a*b')])
def test_bad_rules_are_refused(platform, app_id, folder):
    with pytest.raises(ValueError):
        u.app_spec(platform, app_id, folder)


def test_adding_needs_a_reason_and_what_is_kept(store):
    with pytest.raises(ValueError):
        u.add_app_rule('Netflix', 'ios', 'com.netflix.Netflix', '/', '')
    with pytest.raises(ValueError):          # part of an app: say what stays in
        u.add_app_rule('Waze', 'ios', 'com.waze.iphone', '/Documents/skins', 'artwork', '')
    e = u.add_app_rule('Waze', 'ios', 'com.waze.iphone', '/Documents/skins', 'artwork',
                       'the user database')
    u.add_entries(['*.9.png'])
    r = {x['entry']: x for x in u.rules()}
    assert r[e]['name'] == 'Waze' and r[e]['folder'] == '/Documents/skins'
    assert r[e]['kept'] == 'the user database' and r[e]['platform'] == 'ios'
    assert r['*.9.png']['platform'] is None
    # every stage gets the paths, never the rule string
    loaded = u.load()
    assert e not in loaded
    assert 'mobile/Containers/Data/Application/com.waze.iphone/Documents/skins' in loaded
    u.remove_entry(e)
    assert e not in u.entries() and e not in json.load(open(store)).get('details', {})


def test_shipped_list_is_well_formed():
    with open(os.path.join(ROOT, 'config', 'user_media_ignore_list.json'), encoding='utf-8') as f:
        doc = json.load(f)
    det = doc['details']
    for e in doc['entries']:
        d = det[e]
        assert d['name'] and d['why'], e
        spec = u.parse_app_spec(e)
        if spec and spec[2] != '/':
            assert d['kept'], e                  # part of an app: what is still in
    # the old Spotify path is still covered by its rule
    assert ('mobile/Containers/Data/Application/com.spotify.client/Library/Caches/'
            'com.spotify.client/nsurlcache/fsCachedData') in [
        m for e in doc['entries'] for m in u.matches_for(e)]
