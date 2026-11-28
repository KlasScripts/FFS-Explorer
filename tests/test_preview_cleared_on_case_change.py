"""Opening another case leaves nothing of the previous one in the preview
panel (owner request 2026-11-28): Hex, Text, Database and SEGB emptied, the
Database tab's connection closed."""
import importlib.util
import os
import sqlite3
import sys
import time
import zipfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]


def _main():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_preview_clear',
                                                  os.path.join(ROOT, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    # never the examiner's own settings
    m._SETTINGS_ORG, m._SETTINGS_APP = 'KlasScriptsHarness', 'FFS Explorer harness'
    return m


def _sqlite_bytes(tmp_path):
    p = str(tmp_path / 'p.db')
    c = sqlite3.connect(p)
    c.execute('CREATE TABLE t (a)')
    c.execute("INSERT INTO t VALUES ('row')")
    c.commit()
    c.close()
    return open(p, 'rb').read()


def test_opening_another_case_empties_the_preview(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    m = _main()
    w = m.FastZipBrowser()
    try:
        # the previous case's file on screen: bytes, text and a database
        w._display_preview_bytes('Dump/old/p.db', _sqlite_bytes(tmp_path), 'p.db')
        w._load_text_preview('previous case text', 'Dump/old/notes.txt')
        deadline = time.time() + 10
        while not w._sql_tables and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        assert w.hex_view.toPlainText() and w.text_view.toPlainText()
        assert w._sql_db_path is not None
        assert w._fb_last_preview_path

        zp = str(tmp_path / 'new.zip')
        with zipfile.ZipFile(zp, 'w', zipfile.ZIP_STORED) as z:
            z.writestr('Dump/', b'')
            z.writestr('Dump/f.txt', b'x')
        case = str(tmp_path / 'new_case')
        os.makedirs(case)
        monkeypatch.setattr(m.FastZipBrowser, '_get_or_ask_case_dir', lambda self, z: case)
        w.start_loading(zp)

        assert w.hex_view.toPlainText() == ''
        assert w.text_view.toPlainText() == '' and w.text_label.text() == ''
        assert w._sql_db_path is None and w._sql_meta_conn is None and w._sql_tables == []
        assert w._sql_model.rowCount() == 0
        assert w._segb_all == [] and w._segb_stream_key is None
        assert w._fb_last_preview_path is None
        worker = getattr(w, 'worker', None)
        if worker is not None:
            worker.requestInterruption()
            worker.wait(30000)
    finally:
        w.close()
        w.deleteLater()
