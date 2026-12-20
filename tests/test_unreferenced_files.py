"""unreferenced_files: a report of the files under a folder of the app that
no row of the main report names (B-14, 2026-12-20)."""
import types

from artifact_runner import load_artifacts, unreferenced_files_report


class _Adapter:
    """Archive names are 'fs/' + the ui path."""
    def user_candidates(self, *suffixes):
        return ['fs/' + s for s in suffixes]

    def ui_path_from_physical(self, name):
        return name[len('fs/'):]


def test_lists_files_no_row_names():
    base = 'mobile/Containers/Shared/AppGroup/G'
    main = types.SimpleNamespace(run=lambda paths: [
        {'attachment_path': f'{base}/Message/Media/1@s.whatsapp.net/a/b/kept.jpg', 'thumbnail_link': ''},
        {'attachment_path': '', 'thumbnail_link': f'{base}/Message/Media/2@g.us/c/d/thumb.jpg'}])
    names = [f'fs/{base}/Message/Media/1@s.whatsapp.net/a/b/kept.jpg',
             f'fs/{base}/Message/Media/1@s.whatsapp.net/a/b/gone.jpg',
             f'fs/{base}/Message/Media/2@g.us/c/d/thumb.jpg',
             f'fs/{base}/Message/Media/2@g.us/',
             f'fs/{base}/Message/Other/x.jpg']
    rows = unreferenced_files_report(main, {'folder': 'Message/Media',
                                            'path_columns': ['attachment_path', 'thumbnail_link'],
                                            'path_fields': {'chat': r'^([^/]+)/'}},
                                     {'_app_base_ui_path': base, '_adapter': _Adapter(), '_zip_names': names})
    assert rows == [{'file_path': f'{base}/Message/Media/1@s.whatsapp.net/a/b/gone.jpg',
                     'chat': '1@s.whatsapp.net', 'file_name': 'gone.jpg', 'folder': '1@s.whatsapp.net/a/b'}]


def test_whatsapp_declares_it_under_its_report():
    mods = dict(load_artifacts('ios')[0])
    m = mods['whatsapp_unreferenced_media']
    assert (m.deleted_of, m.link_fields, m.files_folder) == ('whatsapp', ['file_path'], mods['whatsapp'].name)


def test_archive_files_names_paths_as_the_file_browser_does():
    from adapters.ffs import FfsAdapter
    from artifact_runner import archive_files
    names = ['Dump/data/system_ce/0/usagestats/daily/1', 'Dump/data/system_ce/0/usagestats/',
             'Dump/data/system_ce/10/usagestats/mappings', 'Dump/data/other/file']
    paths = {'_zip_names': names, '_adapter': FfsAdapter(FfsAdapter.FORMAT_CELLEBRITE, 'Dump', 'Dump', False)}
    assert archive_files(paths, r'/usagestats(/|$)') == [
        ('data/system_ce/0/usagestats/daily/1', names[0]),
        ('data/system_ce/10/usagestats/mappings', names[2])]


def test_archive_files_can_include_folders():
    from adapters.ffs import FfsAdapter
    from artifact_runner import archive_files
    names = ['Dump/data/x/IndexedDB/https_a_0.indexeddb.leveldb/', 'Dump/data/x/IndexedDB/https_b_0/CURRENT']
    paths = {'_zip_names': names, '_adapter': FfsAdapter(FfsAdapter.FORMAT_CELLEBRITE, 'Dump', 'Dump', False)}
    assert [ui for ui, _ in archive_files(paths, '/IndexedDB/.', folders=True)] == [
        'data/x/IndexedDB/https_a_0.indexeddb.leveldb', 'data/x/IndexedDB/https_b_0/CURRENT']
    assert [ui for ui, _ in archive_files(paths, '/IndexedDB/.')] == ['data/x/IndexedDB/https_b_0/CURRENT']
