"""process_stages (Process Case's stages without Qt, phase 1 of running them
in a child process, 2026-12-07): the Qt-free versions of what the window
worked out from its own state give what the window's versions give.

- plan_leveldb_jobs plans the same jobs as LevelDbViewerMixin.
  plan_leveldb_search_index (a flat LevelDB folder, a subfolder skipped, a
  child missing from the archive, an IndexedDB store with its nested blob
  folder).
- local_media_metadata_candidates names embedded hits as the window's
  injection does (repeats get " (2)"), types them by media kind only when
  nothing else does, and leaves out what is not a picture or video.
- MediaGroupConfirmer decides as the dialog's closure did, and can be
  sent to another process before and after its first use.
- The re-tick rules name the stages in the dialog's order.
"""
import os
import pickle
import zipfile
from contextlib import closing

import pytest

import process_stages
from db_utils import _open_results_db, save_embedded_media_hits


class _Adapter:
    inode_trusted = False

    @staticmethod
    def resolve(ui_path):
        return ui_path


def _zip(tmp_path, names):
    zp = tmp_path / 'ffs.zip'
    with zipfile.ZipFile(zp, 'w') as z:
        for n in names:
            z.writestr(n, f'data of {n}'.encode())
    return str(zp)


def _folder_map(paths):
    """folder → children, every parent folder included."""
    fm = {}
    for p in paths:
        parts = p.split('/')
        for i in range(1, len(parts)):
            parent, child = '/'.join(parts[:i]), '/'.join(parts[:i + 1])
            kids = fm.setdefault(parent, [])
            if child not in kids:
                kids.append(child)
    return fm


def _shape(job):
    return {**job, 'to_fetch': sorted((e.physical_path, d) for e, d in job['to_fetch'])}


def test_leveldb_plan_matches_the_window(tmp_path):
    from leveldb_viewer import LevelDbViewerMixin
    ldb = 'app/Local Storage/leveldb'
    idb = 'app/IndexedDB/https_x_0.indexeddb.leveldb'
    blob = 'app/IndexedDB/https_x_0.indexeddb.blob'
    in_zip = [f'{ldb}/CURRENT', f'{ldb}/000003.log', f'{ldb}/MANIFEST-000001',
              f'{ldb}/sub/inner', f'{idb}/CURRENT', f'{idb}/000005.ldb',
              f'{blob}/1/00/5', f'{blob}/1/00/6']
    zip_path = _zip(tmp_path, in_zip)
    fm = _folder_map(in_zip + [f'{ldb}/LOCK'])      # LOCK: listed, not in the zip
    case = tmp_path / 'case'
    case.mkdir()
    z = zipfile.ZipFile(zip_path)

    class Window(LevelDbViewerMixin):
        pass
    w = Window()
    w._case_dir, w.folder_map, w._adapter, w.zip_path = str(case), fm, _Adapter(), zip_path
    w._get_zip_handle = lambda: z
    want = [w.plan_leveldb_search_index(p, list(fm[p])) for p in (ldb, idb)]
    got, failed, cancelled = process_stages.plan_leveldb_jobs(
        zip_path, str(case), _Adapter(), fm, z, [ldb, idb])
    assert not failed and not cancelled
    assert [_shape(j) for j in got] == [_shape(j) for j in want]
    assert got[0]['errors'] == [f'{ldb}/LOCK: not found in the archive']
    assert len(got[1]['to_fetch']) == 4             # the store's two files and the blobs


def test_leveldb_folders_and_unindexed(tmp_path):
    fm = _folder_map(['a/leveldb/CURRENT', 'a/leveldb/000003.log', 'b/other/file'])
    folders = process_stages.leveldb_folders(fm)
    assert folders == ['a/leveldb']
    assert process_stages.leveldb_unindexed(str(tmp_path), folders) == folders


def _hit(container, name, kind='image', path='x'):
    return {'source_ui_path': container, 'source_kind': 'sqlite', 'location': name + path,
            'display_name': name, 'media_kind': kind, 'extracted_path': path,
            'sha256': name + path, 'byte_length': 10, 'recovered': 0,
            'recovery_source': None, 'http_wrapped': 0, 'content_type_hint': None,
            'scan_scope': 'everywhere', 'notes': None}


def test_local_media_candidates_from_embedded_hits(tmp_path):
    case = str(tmp_path)
    with closing(_open_results_db(case)) as db:
        save_embedded_media_hits(db, [
            _hit('app/db.sqlite', 'photo.jpg', path='e/1.jpg'),
            _hit('app/db.sqlite', 'photo.jpg', path='e/2.jpg'),
            _hit('app/db.sqlite', 'clip', kind='video', path='e/3'),
            _hit('app/db.sqlite', 'notes.txt', path='e/4.txt'),
        ])
        db.commit()
    got = sorted(process_stages.local_media_metadata_candidates(case, {}))
    # hits are read newest first (load_embedded_media_hits), as the window
    # reads them: the later copy keeps the plain name
    assert got == sorted([
        ('app/db.sqlite/clip', 'e/3', ''),
        ('app/db.sqlite/photo (2).jpg', 'e/1.jpg', '.jpg'),
        ('app/db.sqlite/photo.jpg', 'e/2.jpg', '.jpg'),
    ])
    # a header type for the child wins over the media-kind fallback
    got = process_stages.local_media_metadata_candidates(case, {'app/db.sqlite/clip': 'Other'})
    assert 'app/db.sqlite/clip' not in [p for p, _s, _e in got]


def test_media_group_confirmer(tmp_path):
    overrides = {'a/blob': 'Picture', 'a/doc': 'Text'}
    c = process_stages.MediaGroupConfirmer(overrides)
    assert c(['x/one.JPG', 'y/two'])
    assert c(['a/blob', 'b/other'])
    assert not c(['a/doc', 'b/other.txt'])
    lazy = process_stages.MediaGroupConfirmer(case_dir=str(tmp_path))
    pickle.loads(pickle.dumps(lazy))                 # before first use
    assert not lazy(['a/blob'])                      # no header types in this case
    assert pickle.loads(pickle.dumps(lazy))(['v.mov'])


def test_retick_rules_in_dialog_order(tmp_path):
    case = str(tmp_path)
    assert process_stages.due_after_header_upgrade(case) == []
    assert process_stages.due_after_unpacking(case) == [
        process_stages.STAGE_LEVELDB, process_stages.STAGE_MEDIA_METADATA,
        process_stages.STAGE_DUPLICATES]


def test_stage_functions_have_no_qt():
    src = open(process_stages.__file__, encoding='utf-8').read()
    assert 'import PySide6' not in src and 'from PySide6' not in src


@pytest.mark.parametrize('cancel', [False, True])
def test_integrity_hash(tmp_path, cancel):
    import hashlib
    p = tmp_path / 'f.bin'
    p.write_bytes(b'x' * 1000)
    got = process_stages.integrity_hash(str(p), cancel_check=lambda: cancel)
    assert got == ('' if cancel else hashlib.sha256(b'x' * 1000).hexdigest())
