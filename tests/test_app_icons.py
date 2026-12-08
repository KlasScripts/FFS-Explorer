"""App icons read from the phone (app_icons.py) for the report tree:

- an Apple "CgBI" PNG (raw deflate, BGRA) decodes with the right colours;
- iOS: the icon Info.plist names, iPhone before iPad, biggest first; an
  app whose bundle is not in the extraction gets none;
- Android: the launcher's app_icons.db, the main user's icon first;
- which app a report belongs to; stored once per case.
"""
import io
import plistlib
import sqlite3
import struct
import zlib

from PIL import Image

import app_icons


def _png(color, size=60) -> bytes:
    out = io.BytesIO()
    Image.new('RGBA', (size, size), color).save(out, 'PNG')
    return out.getvalue()


def _cgbi(color, size=60) -> bytes:
    """What Xcode's pngcrush makes: a CgBI chunk first, BGRA rows, IDAT
    as raw deflate (no zlib header)."""
    r, g, b, a = color
    row = b'\x00' + bytes([b, g, r, a]) * size
    idat = zlib.compress(row * size)[2:-4]

    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF))
    ihdr = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'CgBI', b'\x50\x00\x20\x02') + chunk(b'IHDR', ihdr)
            + chunk(b'IDAT', idat) + chunk(b'IEND', b''))


def _pixel(png: bytes):
    im = Image.open(io.BytesIO(png)).convert('RGBA')
    assert im.size == (app_icons.ICON_PX, app_icons.ICON_PX)
    return im.getpixel((10, 10))


def test_cgbi_png_decodes_with_red_and_blue_right():
    assert _pixel(app_icons.small_png(_cgbi((200, 30, 10, 255)))) == (200, 30, 10, 255)
    assert _pixel(app_icons.small_png(_png((5, 100, 250, 255)))) == (5, 100, 250, 255)
    assert app_icons.small_png(b'not a picture') is None


def _ios_case():
    app = 'containers/Bundle/Application/AAAA-1/Chat.app'
    plist = plistlib.dumps({'CFBundleIcons': {'CFBundlePrimaryIcon': {
        'CFBundleIconFiles': ['AppIcon60x60'], 'CFBundleIconName': 'AppIcon'}}})
    files = {f'{app}/Info.plist': plist,
             f'{app}/AppIcon60x60@2x.png': _cgbi((0, 200, 0, 255)),
             f'{app}/AppIcon60x60@3x.png': _cgbi((200, 0, 0, 255)),
             f'{app}/AppIcon76x76@2x~ipad.png': _png((0, 0, 200, 255)),
             f'{app}/Other.png': _png((9, 9, 9, 255))}
    folder_map = {app: list(files)}
    registry = [{'bundle_id': 'com.example.chat',
                 'bundle_container_path': '/private/var/' + app + '/',
                 'app_group_paths': {'group.com.example.chat': 'x'}},
                {'bundle_id': 'com.example.chat.share', 'bundle_container_path': None,
                 'app_group_paths': {'group.com.example.chat': 'x'}},
                {'bundle_id': 'com.apple.mobilesafari',
                 'bundle_container_path': '/Applications/MobileSafari.app/',
                 'app_group_paths': {}}]
    return registry, folder_map, files.get


def test_ios_icon_from_the_bundle():
    registry, folder_map, read = _ios_case()
    icons = app_icons.ios_icons(registry, folder_map, read)
    assert set(icons) == {'com.example.chat'}      # Safari's bundle is not in the extraction
    png, source = icons['com.example.chat']
    assert source.endswith('AppIcon60x60@3x.png')  # iPhone, biggest
    assert _pixel(png) == (200, 0, 0, 255)


def _launcher_db(path):
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE icons (componentName TEXT NOT NULL, profileId INTEGER NOT NULL, '
               'icon BLOB, label TEXT, PRIMARY KEY (componentName, profileId))')
    db.executemany('INSERT INTO icons VALUES (?, ?, ?, ?)', [
        ('com.whatsapp/com.whatsapp.Main', 10, _png((1, 2, 3, 255)), 'x'),
        ('com.whatsapp/com.whatsapp.Main', 0, _png((0, 200, 0, 255)), 'x'),
        ('com.android.chrome/Main', 0, None, 'x'),
    ])
    db.commit()
    db.close()


def test_android_icons_from_the_launcher_cache(tmp_path):
    _launcher_db(tmp_path / 'app_icons.db')
    data = (tmp_path / 'app_icons.db').read_bytes()
    dbs = 'data/data/com.google.android.apps.nexuslauncher/databases'
    folder_map = {'data/data': ['data/data/com.google.android.apps.nexuslauncher', 'data/data/com.whatsapp'],
                  dbs: [f'{dbs}/app_icons.db']}
    found = app_icons.android_icon_dbs(folder_map)
    assert found == [f'{dbs}/app_icons.db']
    icons = app_icons.android_icons(found, folder_map, {f'{dbs}/app_icons.db': data}.get)
    assert set(icons) == {'com.whatsapp'}
    assert _pixel(icons['com.whatsapp'][0]) == (0, 200, 0, 255)   # profile 0 first


class _Mod:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def test_report_app_id():
    owners = app_icons.group_owners(_ios_case()[0])
    assert owners == {'group.com.example.chat': 'com.example.chat'}  # the app, not its extension
    assert app_icons.report_app_id(_Mod(app_bundle_id='com.a')) == 'com.a'
    assert app_icons.report_app_id(_Mod(app_path='data/data/com.whatsapp')) == 'com.whatsapp'
    assert app_icons.report_app_id(_Mod(app_group='group.com.example.chat'), owners) == 'com.example.chat'
    assert app_icons.report_app_id(_Mod(app_path='mobile/Library/SMS')) is None
    assert app_icons.report_app_id(None) is None


def test_only_report_apps_read_once_per_case(tmp_path):
    registry, folder_map, read = _ios_case()
    calls = []

    def counted(p):
        calls.append(p)
        return read(p)
    case = str(tmp_path)
    from contextlib import closing
    from db_utils import _open_cache_db, save_app_registry
    with closing(_open_cache_db(case)) as db:
        save_app_registry(db, [dict(r, display_name='', team_id='', data_container_path=None)
                               for r in registry])
        db.commit()
    # no report app: nothing read
    assert app_icons.ensure(case, False, folder_map, counted, set()) == {} and not calls
    first = app_icons.ensure(case, False, folder_map, counted,
                             {'com.example.chat', 'com.apple.mobilesafari'})
    assert first['com.example.chat'] and first['com.apple.mobilesafari'] is None
    assert calls
    calls.clear()     # both stored, the one without an icon too: not read again
    assert app_icons.ensure(case, False, folder_map, counted,
                            {'com.example.chat', 'com.apple.mobilesafari'}) == first
    assert not calls


def test_android_reads_only_the_wanted_packages(tmp_path):
    _launcher_db(tmp_path / 'app_icons.db')
    data = (tmp_path / 'app_icons.db').read_bytes()
    dbs = 'data/data/com.google.android.apps.nexuslauncher/databases'
    folder_map = {'data/data': ['data/data/com.google.android.apps.nexuslauncher'],
                  dbs: [f'{dbs}/app_icons.db']}
    got = app_icons.android_icons([f'{dbs}/app_icons.db'], folder_map,
                                  {f'{dbs}/app_icons.db': data}.get, wanted={'com.other'})
    assert got == {}
