"""scripts/reduce_image.py: the small test copy of an image keeps databases
and settings byte for byte, and says what it removed."""
import json
import os
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), os.path.join(ROOT, 'scripts')]

import reduce_image

U = 'filesystem2/mobile/'
JPG, MP4, SQL = b'\xff\xd8\xff\xe0', b'\0\0\0\x18ftypmp42', b'SQLite format 3\0'
FILES = {
    U + 'Library/SMS/sms.db': SQL + b'a' * 500,
    U + 'Library/SMS/sms.db-wal': b'w' * 500,
    U + 'Library/Preferences/x.plist': b'bplist00' + b'p' * 50,
    U + 'Library/noname': SQL + os.urandom(80_000),
    U + 'Library/prenom_\u00e9.txt': b'text',
    'filesystem2/containers/Bundle/Application/A/X.app/X': b'\xcf\xfa\xed\xfe' * 99,
    'filesystem2/containers/Bundle/Application/A/X.app/Info.plist': b'bplist00',
    'filesystem1/System/Library/big.bin': b's' * 999,
    'filesystem1/System/Library/CoreServices/SystemVersion.plist': b'bplist00',
    U + 'Library/lib.dylib': b'\xcf\xfa\xed\xfe',
    U + 'Library/model.bin': b'm' * 2_000_000,
    U + 'Media/DCIM/IMG_7.MOV': MP4 + b'live',
    U + 'Media/DCIM/A.MOV': MP4 + b'other',
    U + 'Library/Caches/hidden1': JPG + os.urandom(90_000),
    U + 'Library/Caches/hidden2': JPG + os.urandom(90_000),
    U + 'Library/Caches/hidden3': JPG + os.urandom(90_000),
    'filesystem2/db/timezone/localtime': b'/var/db/timezone/zoneinfo/Europe/London',
    'filesystem2/db/timezone/zoneinfo/x': b'z' * 99,
    'metadata2/metadata.msgpack': b'\x80',
}
FILES.update({U + f'Library/Caches/tiles/{i}': b'\x01\x02' + os.urandom(70_000) for i in range(4)})
FILES[U + 'Library/Caches/com.apple.geod/MapTiles/MapTiles.sqlitedb'] = SQL + b't' * 999
FILES.update({U + f'Library/Notes/{i}': b'a note ' * 10_000 for i in range(4)})       # text: all stay
FILES.update({U + f'Library/Biome/streams/{i}': b'\x01' * 52 + b'SEGB' + os.urandom(70_000) for i in range(4)})
FILES.update({f'filesystem2/db/diagnostics/Persist/00{i:x}.tracev3': b'log' for i in range(9, 12)})
FILES.update({U + f'Media/DCIM/IMG_{i}.JPG': JPG + bytes([i]) for i in range(7, 12)})


class _Pipe:
    """A file that can't seek back: zipfile then writes sizes after the data."""

    def __init__(self, f):
        self.f = f

    def write(self, b):
        return self.f.write(b)

    def flush(self):
        self.f.flush()


def _image(tmp_path, streamed=False):
    path = tmp_path / 'IMAGE.zip'
    with open(path, 'wb') as raw:
        with zipfile.ZipFile(_Pipe(raw) if streamed else raw, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('filesystem2/mobile/', b'')
            for name, data in FILES.items():
                info = zipfile.ZipInfo(name, (2024, 7, 28, 1, 2, 4))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.extra = b'UT\x05\x00\x01\x01\x02\x03\x04'
                z.writestr(info, data)
    return path


def _reduce(image, out, *more):
    done = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'reduce_image.py'),
                           str(image), '--out', str(out), '--pictures', '2', '--large', '1', '--logs', '2', '--others', '2',
                           '--test-data', 'made up', '--confirm', reduce_image.CONFIRM, *more],
                          capture_output=True, text=True, encoding='utf-8',
                          env=dict(os.environ, PYTHONUTF8='1'))
    assert done.returncode == 0, done.stdout + done.stderr
    return out / 'IMAGE_REDUCED_TEST_IMAGE.zip', json.loads((out / 'IMAGE_REDUCED_TEST_IMAGE.json').read_text('utf-8'))


@pytest.mark.parametrize('streamed', [False, True])
def test_user_data_stays_and_the_rest_is_listed(tmp_path, streamed):
    small, report = _reduce(_image(tmp_path, streamed), tmp_path / 'out')
    why = {r['path']: r['why'] for r in report['removed']}
    assert why == {
        'filesystem2/containers/Bundle/Application/A/X.app/X': 'system',
        'filesystem1/System/Library/big.bin': 'system',
        'filesystem2/db/timezone/zoneinfo/x': 'system',
        U + 'Library/lib.dylib': 'program',
        U + 'Library/model.bin': 'large',
        U + 'Library/Caches/com.apple.geod/MapTiles/MapTiles.sqlitedb': 'maps',
        U + 'Library/Caches/tiles/2': 'unknown',
        U + 'Library/Caches/tiles/3': 'unknown',
        'filesystem2/db/diagnostics/Persist/009.tracev3': 'logs',
        U + 'Media/DCIM/A.MOV': 'media',               # IMG_7.MOV is IMG_7.JPG's
        U + 'Media/DCIM/IMG_9.JPG': 'media',
        U + 'Media/DCIM/IMG_10.JPG': 'media',
        U + 'Media/DCIM/IMG_11.JPG': 'media',
        U + 'Library/Caches/hidden3': 'media',
    }
    with zipfile.ZipFile(small) as z:
        assert z.testzip() is None
        names = [n for n in z.namelist() if not n.endswith('/')]
        assert sorted(names) == sorted(set(FILES) - set(why))
        for n in names:
            assert z.read(n) == FILES[n]
            info = z.getinfo(n)
            assert info.date_time == (2024, 7, 28, 1, 2, 4) and info.extra.startswith(b'UT')
        kept = {n.rpartition('/')[2] for n in names if '/DCIM/' in n}
    assert kept == {'IMG_7.JPG', 'IMG_8.JPG', 'IMG_7.MOV'}
    assert report['not_a_complete_extraction']


def test_without_out_nothing_is_written(tmp_path):
    image = _image(tmp_path)
    subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'reduce_image.py'), str(image)],
                   check=True, capture_output=True)
    assert os.listdir(tmp_path) == ['IMAGE.zip']


def test_more_files_than_a_plain_zip_can_count(tmp_path):
    path, n = tmp_path / 'many.zip', 66_000
    with zipfile.ZipFile(path, 'w') as z:
        for i in range(n):
            z.writestr(f'{i}', b'')
    with open(path, 'rb') as f:
        entries = reduce_image.read_directory(f)
        assert len(entries) == n
        reduce_image.write_reduced(f, entries, entries, str(tmp_path / 'all.zip'))
        reduce_image.write_reduced(f, entries, entries[5:9], str(tmp_path / 'few.zip'))
    assert len(zipfile.ZipFile(tmp_path / 'all.zip').namelist()) == n
    assert zipfile.ZipFile(tmp_path / 'few.zip').namelist() == ['5', '6', '7', '8']


def test_an_offset_past_four_gigabytes_is_changed_in_its_own_field():
    import struct
    extra = struct.pack('<HHQ', 1, 8, 5_000_000_000)
    e = reduce_image.Entry()
    e.raw = b'\0' * 46 + b'n' + extra
    e.size, e.csize, e.offset, e.offset_at = 3, 3, 0xFFFFFFFF, None
    reduce_image._read_zip64(e, 47, len(extra))
    assert e.offset == 5_000_000_000 and e.raw[e.offset_at:] == struct.pack('<Q', e.offset)


# ── GrayKey: everything it stores about a file stays ────────────────────────

def _gk_block(tag: bytes, data: bytes) -> bytes:
    import struct
    return tag + struct.pack('<H', len(data)) + data


def _graykey_image(path):
    """A zip as GrayKey writes one: hashes zero in the local header, real in
    the directory and again in a trailer after the data (A-73); all four
    times only in the local header."""
    import hashlib
    import struct
    import zlib
    files = {'/private/var/mobile/Library/SMS/sms.db': SQL + b'a' * 300,
             '/private/var/containers/Bundle/Application/A/X.app/X': b'\xcf\xfa\xed\xfe' * 9,
             '/private/var/mobile/Library/Notes/n.sqlite': SQL + b'n' * 300,
             '/System/Library/x.bin': b's' * 50}
    trailers, directory = {}, []
    with open(path, 'wb') as f:
        for i, (name, data) in enumerate(files.items()):
            xattr = b'com.apple.lastuseddate#PS\0' + bytes([i]) * 16
            same = (_gk_block(b'ux', b'\x01\x04' + struct.pack('<I', 501) + b'\x04' + struct.pack('<I', 501))
                    + _gk_block(b'IN', struct.pack('<QL', 1000 + i, 7))
                    + _gk_block(b'GK', b'\x01\x02' + struct.pack('<II', 1, len(xattr)) + xattr))
            sha = hashlib.sha256(data).digest()
            times = [1_700_000_000 + i * 10 + n for n in range(4)]
            local = _gk_block(b'UT', struct.pack('<B4I', 15, *times)) + same + _gk_block(b'S2', bytes(32))
            central = _gk_block(b'UT', struct.pack('<BI', 15, times[0])) + same + _gk_block(b'S2', sha)
            n, at = name.encode(), f.tell()
            trailer = b'PK\x07\x08' + struct.pack('<III', zlib.crc32(data), len(data), len(data)) + _gk_block(b'S2', sha)
            fixed = struct.pack('<HHHHH', 20, 8, 0, 0x5000, 0x5800)
            f.write(b'PK\x03\x04' + fixed + bytes(12) + struct.pack('<HH', len(n), len(local))
                    + n + local + data + trailer)
            trailers[name] = local + data + trailer
            directory.append(b'PK\x01\x02' + b'\x14\x03' + fixed
                             + struct.pack('<IIIHHHHHII', zlib.crc32(data), len(data), len(data),
                                           len(n), len(central), 0, 0, 0, 0, at) + n + central)
        start = f.tell()
        f.write(b''.join(directory))
        f.write(b'PK\x05\x06' + struct.pack('<HHHHIIH', 0, 0, len(files), len(files),
                                            f.tell() - start, start, 0))
    return files, trailers


def test_graykey_stays_graykey_with_all_it_stores(tmp_path):
    from adapters import graykey
    from adapters.ffs import FfsAdapter
    image = tmp_path / 'IMAGE.zip'
    files, stored = _graykey_image(image)
    small, report = _reduce(image, tmp_path / 'out')
    assert {r['why'] for r in report['removed']} == {'system'} and len(report['removed']) == 2
    kept = [n for n in files if n.endswith(('sms.db', 'n.sqlite'))]
    raw = small.read_bytes()
    with zipfile.ZipFile(image) as a, zipfile.ZipFile(small) as b:
        assert [i.filename for i in b.infolist()] == kept
        assert FfsAdapter.detect(b).format == FfsAdapter.FORMAT_GRAYKEY
        for n in kept:
            assert b.read(n) == files[n]
            assert b.getinfo(n).extra == a.getinfo(n).extra
            assert graykey._parse_entry(b.getinfo(n)) == graykey._parse_entry(a.getinfo(n))
            assert stored[n] in raw      # all four times, owner, xattrs, the hash after the data
        meta = graykey._parse_entry(b.getinfo(kept[1]))
        assert meta['uid'] == 501 and meta['inode'] == 1002 and meta['sha256'] and meta['xattr']


def test_a_copy_whose_metadata_differs_is_refused(tmp_path):
    image, other = tmp_path / 'a.zip', tmp_path / 'b.zip'
    _graykey_image(image)
    raw = image.read_bytes()
    at = raw.rindex((1002).to_bytes(8, 'little'))
    other.write_bytes(raw[:at] + (1003).to_bytes(8, 'little') + raw[at + 8:])
    compared, differ = reduce_image.metadata_differences(str(image), str(other))
    assert compared == 4 and len(differ) == 1 and differ[0].endswith('n.sqlite')


# ── never for a case ────────────────────────────────────────────────────────

@pytest.mark.parametrize('args, said, why', [
    (['--out', 'out'], reduce_image.CONFIRM, 'which test image'),
    (['--out', 'out', '--test-data', ' '], reduce_image.CONFIRM, 'which test image'),
    (['--out', 'out', '--test-data', 'x'], 'yes', 'not typed'),
    (['--out', 'out', '--test-data', 'x'], '', 'not typed'),
    (['--out', '.', '--test-data', 'x'], reduce_image.CONFIRM, 'another folder')])
def test_nothing_is_written_unless_said_to_be_test_data(tmp_path, args, said, why):
    image = _image(tmp_path)
    before = image.read_bytes()
    done = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'reduce_image.py'),
                           str(image), *args], input=said + '\n', capture_output=True, text=True,
                          cwd=tmp_path)
    assert done.returncode and why in done.stderr and 'NOT WRITTEN' in done.stderr
    assert os.listdir(tmp_path) == ['IMAGE.zip'] and image.read_bytes() == before


def test_the_copy_says_what_it_is_and_the_image_is_untouched(tmp_path):
    import reduced_image
    image = _image(tmp_path)
    before = image.read_bytes()
    small, _report = _reduce(image, tmp_path / 'out')
    renamed = small.rename(tmp_path / 'EXTRACTION_FFS.zip')
    assert reduced_image.is_reduced(str(renamed)) and not reduced_image.is_reduced(str(image))
    assert not reduced_image.is_reduced(str(tmp_path / 'none.zip'))
    assert image.read_bytes() == before


def test_the_app_shows_it(tmp_path):
    from types import SimpleNamespace
    import reduced_image
    from test_bookmark_tree import _main_module
    main = _main_module()
    small, _report = _reduce(_image(tmp_path), tmp_path / 'out')
    shown = []
    for path in (small, tmp_path / 'IMAGE.zip'):
        window = SimpleNamespace(
            zip_path=str(path), _case_dir=str(tmp_path), folder_map={'': []}, shown=[],
            _os_coverage_banner=SimpleNamespace(setVisible=lambda on: None),
            _is_android_archive=lambda: False, _missing_ut_count=lambda: 0,
            _refresh_banner_seps=lambda: None,
            _set_header_banner=lambda banner, short, full, color: shown.append(short))
        main.FastZipBrowser._update_os_coverage_banner(window, fields=[])
    assert shown == [reduced_image.SHORT]


def test_an_app_with_many_folders_keeps_a_few_from_different_ones():
    folders = {(f'mobile/containers/data/application/a/{n}', 'picture'): [10 * n, 10 * n + 1]
               for n in range(9)}
    folders['mobile/media/dcim/100apple', 'picture'] = [990, 991, 992]
    gone = reduce_image.beyond_limit(folders, 1)
    kept = {i for found in folders.values() for i in found} - gone
    assert kept == {0, 10, 20, 30, 40, 990}


def test_the_download_holds_the_image_as_it_is_and_says_what_was_removed(tmp_path):
    small, _report = _reduce(_image(tmp_path), tmp_path / 'out')
    with zipfile.ZipFile(str(small)[:-4] + '_UNZIP_BEFORE_USE.zip') as z:
        assert z.read(small.name) == small.read_bytes()
        ends = {n.replace(small.stem, '') for n in z.namelist()}
        text = z.read(small.stem + '_README.txt').decode()
    assert ends == {'.zip', '.json', '_APPS.txt', '_README.txt'}
    assert 'NOT EVIDENCE' in text and 'pictures, video and sound' in text and 'Never use it' in text


def test_files_stay_uncompressed_as_the_image_has_them(tmp_path):
    image = _image(tmp_path)
    small, _report = _reduce(image, tmp_path / 'out')
    with zipfile.ZipFile(image) as a, zipfile.ZipFile(small) as b:
        for i in b.infolist():
            was = a.getinfo(i.filename)
            assert (i.compress_type, i.compress_size, i.extra) == (was.compress_type, was.compress_size, was.extra)


# ── an app is whole or not there ────────────────────────────────────────────

def _app(guid: str, app: str) -> dict:
    import plistlib
    home = U + f'Containers/Data/Application/{guid}/'
    return {home + '.com.apple.mobile_container_manager.metadata.plist':
            plistlib.dumps({'MCMMetadataIdentifier': app}),
            **{home + f'Library/Caches/{i}.jpg': JPG + bytes([i]) for i in range(9)},
            home + 'Documents/big.bin': b'm' * 2_000_000,
            home + 'Documents/MapTiles/x': b'\x01' * 70_000}


def test_an_app_keeps_its_evidence_and_the_list_says_what_is_left_out(tmp_path, monkeypatch):
    chat = _app('0' * 8 + '-0000-0000-0000-000000000000', 'org.example.chat')
    home = next(iter(chat)).rpartition('/')[0]
    evidence = {home + '/Documents/chat.db': SQL + b'c' * 3_000_000, home + '/a.plist': b'bplist00',
                home + '/Library/Caches/note': b'small'}
    monkeypatch.setattr(sys.modules[__name__], 'FILES', {**FILES, **chat, **evidence})
    small, _report = _reduce(_image(tmp_path), tmp_path / 'out')
    names = set(zipfile.ZipFile(small).namelist())
    assert set(evidence) <= names and len([n for n in names if n.startswith(home) and '.jpg' in n]) == 2
    line = next(x for x in (tmp_path / 'out' / 'IMAGE_REDUCED_TEST_IMAGE_APPS.txt')
                .read_text('utf-8').splitlines() if 'org.example.chat' in x)
    assert '7 media' in line and '1 maps' in line and '1 large' in line


def test_apps_stay_whole_or_go_whole_and_are_listed(tmp_path, monkeypatch):
    guids = ['0' * 8 + f'-0000-0000-0000-00000000000{i}' for i in range(2)]
    chat, music = _app(guids[0], 'org.example.chat'), _app(guids[1], 'com.example.music')
    monkeypatch.setattr(sys.modules[__name__], 'FILES', {**FILES, **chat, **music})
    small, report = _reduce(_image(tmp_path), tmp_path / 'out', '--apps-whole', '--remove-app',
                            '*example.music')
    names = set(zipfile.ZipFile(small).namelist())
    assert set(chat) <= names and not set(music) & names
    assert {r['path'] for r in report['removed'] if r['why'] == 'app'} == set(music)
    here, gone = (tmp_path / 'out' / 'IMAGE_REDUCED_TEST_IMAGE_APPS.txt').read_text('utf-8').split(
        'APPS REMOVED COMPLETELY')
    assert 'org.example.chat' in here and 'com.example.music' in gone
    assert 'example.music' not in here


def test_android_packages_are_apps(tmp_path):
    ui = ['data/data/a.b/x', 'data/user_de/0/a.b/y', 'data/media/0/Android/data/a.b/z',
          'data/media/0/DCIM/1.jpg', 'data/system/packages.xml']
    owners, _names = reduce_image.apps_of(None, [None] * 5, ui)
    assert owners == ['a.b', 'a.b', 'a.b', None, None]


def test_a_copy_with_one_group_of_apps(tmp_path, monkeypatch):
    ids = ['org.whispersystems.signal', 'com.google.chrome.ios', 'com.apple.mobilesafari', 'org.example.game']
    homes = {a: _app('0' * 8 + f'-0000-0000-0000-00000000000{i}', a) for i, a in enumerate(ids)}
    monkeypatch.setattr(sys.modules[__name__], 'FILES', {**FILES, **{n: d for h in homes.values() for n, d in h.items()}})
    image = _image(tmp_path)
    for group, there in (('messaging', {ids[0], ids[2]}), ('others', {ids[2], ids[3]})):
        out = tmp_path / group
        subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'reduce_image.py'), str(image),
                        '--out', str(out), '--only', group, '--apps-whole', '--test-data', 'x',
                        '--confirm', reduce_image.CONFIRM], check=True, capture_output=True)
        names = set(zipfile.ZipFile(out / f'IMAGE_{group.upper()}_REDUCED_TEST_IMAGE.zip').namelist())
        assert {a for a, home in homes.items() if set(home) <= names} == there
        assert {a for a, home in homes.items() if set(home) & names} == there
        assert U + 'Library/SMS/sms.db' in names


@pytest.mark.parametrize('app, group', [
    ('group.com.apple.notes', 'phone'), ('com.apple.CarPlaySessionService', 'phone'),
    ('group.co.babypenguin', 'messaging'), ('243LU875E5.groups.com.apple.podcasts', 'phone'),
    ('com.android.providers.telephony', 'phone'), ('group.net.whatsapp.WhatsApp.shared', 'messaging'),
    ('com.android.chrome', 'browsers'), ('com.google.Gmail', 'mail'), ('com.burbn.instagram', 'social'),
    ('com.facebook.Messenger', 'messaging'), ('com.spotify.client', 'others')])
def test_the_group_of_an_app(app, group):
    assert reduce_image.group_of(app) == group


@pytest.mark.parametrize('app, plays_only', [
    ('com.spotify.client', True), ('group.com.spotify.music', True), ('com.apple.Music', True),
    ('group.com.apple.Music', True), ('com.netflix.Netflix', True), ('com.netflix.mediaclient', True),
    ('com.audible.iphone', True), ('com.google.ios.youtube', False), ('com.zhiliaoapp.musically', False),
    ('com.apple.MusicKit.x', False), ('com.apple.podcasts', False), ('org.example.unknown', False)])
def test_only_apps_that_just_play_media_go_unasked(app, plays_only):
    assert bool(reduce_image.MEDIA_APPS.search(app)) == plays_only


def test_an_unsupported_app_stays_and_a_media_app_goes(tmp_path, monkeypatch):
    guid = '0' * 8 + '-0000-0000-0000-00000000000'
    game, music = _app(guid + '0', 'org.example.unknown'), _app(guid + '1', 'com.spotify.client')
    monkeypatch.setattr(sys.modules[__name__], 'FILES', {**FILES, **game, **music})
    image = _image(tmp_path)
    small, _report = _reduce(image, tmp_path / 'out', '--apps-whole')
    names = set(zipfile.ZipFile(small).namelist())
    assert set(game) <= names and not set(music) & names
    small, _report = _reduce(image, tmp_path / 'all', '--apps-whole', '--media-apps')
    assert set(music) <= set(zipfile.ZipFile(small).namelist())


def test_files_the_app_reads_by_name_stay(tmp_path, monkeypatch):
    home = U + 'Containers/Data/Application/A/Library/Caches/'
    stay = {home + n: b'\x01\x02' * 50_000 for n in
            ('com.apple.LaunchServices-5019-v2.csstore', 'Cache/index', 'Cache/data_1', 'Cache/data_2',
             'Cache/data_3', 'thumbs/3324.ithmb', 'thumbs/4531.ithmb', 'mmkv/mmkv.default')}
    stay[home + 'OfflineData/RegionDatabase/offline.db'] = SQL
    go = {home + 'MapTiles/MapTiles.sqlitedb': SQL, home + 'OfflineData/index': b'\x01' * 70_000}
    monkeypatch.setattr(sys.modules[__name__], 'FILES', {**FILES, **stay, **go})
    small, _report = _reduce(_image(tmp_path), tmp_path / 'out', '--others', '0')
    names = set(zipfile.ZipFile(small).namelist())
    assert set(stay) <= names and not set(go) & names


def test_androids_binary_xml_is_known(tmp_path):
    path = tmp_path / 'a.zip'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('data/system/packages.xml', b'ABX\0' + b'\x01\x02' * 50_000)
    with open(path, 'rb') as f:
        assert reduce_image.kind_of(f, reduce_image.read_directory(f)[0], 'packages.xml') == 'known'


def test_an_android_image_keeps_the_phones_own_records(tmp_path):
    blob = b'\x01\x02' * 50_000                  # nothing says what it is
    stay = {'Dump/data/system_ce/0/usagestats/0/daily/%d' % i: blob for i in range(4)}
    stay |= {'Dump/data/system_ce/0/snapshots/%d.jpg' % i: JPG + bytes([i]) for i in range(9)}
    stay |= {'Dump/data/tombstones/tombstone_0%d.pb' % i: blob for i in range(4)}
    stay |= {'Dump/data/system/packages.xml': b'ABX\0' + blob,
             'Dump/data/misc/apexdata/com.android.tethering/netstats/uid.1-2': blob,
             'Dump/data/misc/apexdata/com.android.tethering/netstats/uid.2-3': blob,
             'Dump/data/data/org.example.chat/databases/chat.db': SQL + blob,
             'Dump/data/media/0/DCIM/Camera/1.jpg': JPG}
    go = {'Dump/data/data/org.example.chat/files/lib.apex': blob, 'Dump/data/app/~~a==/b/base.apk': b'PK',
          'Dump/system/framework/framework.jar': b'PK', 'Dump/data/data/com.spotify.music/databases/a.db': SQL}
    some = {'Dump/data/data/org.example.chat/cache/%d' % i: blob for i in range(4)}
    path = tmp_path / 'IMAGE.zip'
    with zipfile.ZipFile(path, 'w') as z:
        for n, d in {**stay, **go, **some}.items():
            info = zipfile.ZipInfo(n, (2024, 7, 28, 1, 2, 4))
            info.extra = b'UT\x05\x00\x01\x01\x02\x03\x04'     # by this and Dump/ the app knows it
            z.writestr(info, d)
    small, _report = _reduce(path, tmp_path / 'out')
    names = set(zipfile.ZipFile(small).namelist())
    assert set(stay) <= names and not set(go) & names and len(set(some) & names) == 2
