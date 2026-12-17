"""The Bookmarks panel under the Folder Tree: dragged taller, the list gets
the room (it was the title); dragged down, it stops at the title alone;
and a size the examiner dragged to stays through a refresh (owner
2026-12-12)."""
import os
import sys
from contextlib import closing

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT, os.path.join(ROOT, "tests")]


def test_list_takes_the_room_and_title_alone_is_allowed(tmp_path):
    from PySide6.QtWidgets import QApplication, QLabel
    from test_bookmark_tree import _main_module, _settle
    from db_utils import _open_results_db, get_or_create_bookmark_group
    app = QApplication.instance() or QApplication([])
    with closing(_open_results_db(str(tmp_path))) as db:
        for name in ("Evidence", "Interesting", "Later"):
            get_or_create_bookmark_group(db, name)
    w = _main_module().FastZipBrowser()
    w.resize(1280, 800)
    w.show()
    w._case_dir = str(tmp_path)
    w._refresh_bookmark_panel()

    def groups_under_parent():
        tree = w._bookmark_list
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            if item.text().startswith("All bookmarks") and item.childCount() >= 3:
                return True
        return False
    _settle(app, groups_under_parent)
    _settle(app, lambda: False, 0.3)
    sp, panel, lst = w.left_splitter, w._bookmark_panel, w._bookmark_list
    title = next(c for c in panel.findChildren(QLabel) if c.text() == "Bookmarks")
    total = sum(sp.sizes())
    fitted = sp.sizes()[1]
    assert 0 < fitted < total / 2                       # fitted to its rows

    # taller: the list grows, the title does not
    title_h, list_h, panel_h = title.height(), lst.height(), panel.height()
    sp.setSizes([total - fitted - 200, fitted + 200])
    _settle(app, lambda: False, 0.2)
    grew = panel.height() - panel_h
    assert grew > 100
    assert title.height() == title_h and lst.height() - list_h == grew   # all to the list

    # all the way down: the title alone stays
    sp.setSizes([total, 0])
    _settle(app, lambda: False, 0.2)
    assert sp.sizes()[1] == panel.minimumSizeHint().height() <= title_h + 4
    assert title.isVisible() and title.height() == title_h

    # dragged (splitterMoved): a refresh keeps it
    sp.splitterMoved.emit(sp.sizes()[0], 1)
    w._refresh_bookmark_panel()
    _settle(app, lambda: False, 0.5)
    assert sp.sizes()[1] <= title_h + 4
    w.close()
