"""The "Selected Only" folder tree creates only what is shown open
(2026-12-05): every item at once took 80-360 ms of frozen window for
2,295 items on IOS17's User Media. A collapsed chain item gets its chain
children when opened, never the real folder's other children, and the
branch reads the same as the eager build did."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from test_gui_pauses import _main_module  # noqa: E402

# C is a container parent (an app folder under it is the landmark); M a media folder
FOLDERS = {
    '': ['C', 'M', 'X'],
    'C': ['C/app1', 'C/app2', 'C/app3'],
    'C/app1': ['C/app1/x', 'C/app1/z', 'C/app1/other'],
    'C/app1/x': ['C/app1/x/y', 'C/app1/x/q'],
    'C/app1/x/y': [],
    'C/app1/x/q': [],
    'C/app1/z': ['C/app1/z/deep'],
    'C/app1/z/deep': [],
    'C/app1/other': [],
    'C/app2': ['C/app2/w'],
    'C/app2/w': [],
    'C/app3': [],
    'M': ['M/dcim', 'M/other'],
    'M/dcim': ['M/dcim/100'],
    'M/dcim/100': [],
    'M/other': [],
    'X': ['X/a'],
    'X/a': [],
}
SCOPE = {'C/app1/x/y', 'C/app1/z', 'C/app2/w', 'M/dcim', 'X/a'}


def _rebuild(b):
    """Rebuild the branch and wait until it has landed (planned off the window)."""
    import time
    from PySide6.QtWidgets import QApplication
    b._rebuild_selected_only_children()
    end = time.monotonic() + 10
    while getattr(b, '_sel_plan_pending', False) and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)
    assert not b._sel_plan_pending


def _browser(scope):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    m = _main_module()
    b = m.FastZipBrowser()
    b.full_metadata = {}
    b.folder_map = {k: list(v) for k, v in FOLDERS.items()}
    b._selected_only_landmark_sets = lambda: ({'C'}, {'M'})
    b.on_folder_selected = lambda _idx: None     # the File Browser load: not this test
    b.reload_tree_entirely()
    b._selected_only_scope = set(scope)
    b._selected_only_mode = True
    b._apply_selected_only_visibility()
    _rebuild(b)
    return m, b


def _kids(m, item):
    from PySide6.QtCore import Qt
    return [item.child(r).data(Qt.ItemDataRole.UserRole) for r in range(item.rowCount())]


def test_only_what_is_shown_open_is_created():
    m, b = _browser(SCOPE)
    try:
        made = set(b._sel_items)
        # above the landmark: built and open; the landmarks themselves (an
        # app folder under C, the media folder M) are shown but collapsed,
        # their children not made
        assert made == {'', 'C', 'C/app1', 'C/app2', 'M', 'X', 'X/a'}
        tv, tm = b.tree_view, b.tree_model
        assert tv.isExpanded(tm.indexFromItem(b._sel_items['C']))
        assert not tv.isExpanded(tm.indexFromItem(b._sel_items['C/app1']))
        assert _kids(m, b._sel_items['C/app1']) == [m._TREE_PLACEHOLDER]
        assert _kids(m, b._sel_items['M']) == [m._TREE_PLACEHOLDER]
        # a scope folder with subfolders keeps the real lazy placeholder
        assert _kids(m, b._selected_chain_item('M/dcim')) == [m._TREE_PLACEHOLDER]
        assert _kids(m, b._sel_items['X/a']) == []
    finally:
        b.close()


def test_opening_a_chain_item_shows_only_its_chain_children():
    m, b = _browser(SCOPE)
    try:
        app1 = b._sel_items['C/app1']
        b.tree_view.expand(b.tree_model.indexFromItem(app1))     # the expanded signal
        assert sorted(_kids(m, app1)) == ['C/app1/x', 'C/app1/z']   # never C/app1/other
        x = b._sel_items['C/app1/x']
        b._ensure_children_loaded(x)                             # navigation's way in
        assert _kids(m, x) == ['C/app1/x/y']                     # never C/app1/x/q
        # the scope folder z opens to its real subtree
        z = b._sel_items['C/app1/z']
        b._ensure_children_loaded(z)
        assert _kids(m, z) == ['C/app1/z/deep']
    finally:
        b.close()


def test_navigation_makes_the_chain_and_stays_out_of_other_folders():
    m, b = _browser(SCOPE)
    try:
        item = b._selected_chain_item('C/app1/x/y')
        assert item is not None and item.data(0x0100) == 'C/app1/x/y'
        assert b._selected_chain_item('C/app1/other') is None
        assert b._selected_chain_item('C/app3') is None
        b.navigate_tree_to_path('C/app2/w')
        assert b._selected_only_mode
        assert b.tree_model.itemFromIndex(b.tree_view.currentIndex()).data(0x0100) == 'C/app2/w'
    finally:
        b.close()


def test_rebuild_keeps_what_was_opened_and_the_selection():
    m, b = _browser(SCOPE)
    try:
        b.navigate_tree_to_path('C/app1/x/y')
        b._selected_only_scope = SCOPE | {'C/app3'}
        _rebuild(b)
        tv, tm = b.tree_view, b.tree_model
        for p in ('C/app1', 'C/app1/x'):
            assert tv.isExpanded(tm.indexFromItem(b._sel_items[p])), p
        assert tm.itemFromIndex(tv.currentIndex()).data(0x0100) == 'C/app1/x/y'
        # the path selected is gone from the scope: lands on what is left above it
        b._selected_only_scope = {'C/app2/w', 'M/dcim', 'X/a', 'C/app1/z'}
        _rebuild(b)
        assert tm.itemFromIndex(tv.currentIndex()).data(0x0100) == 'C/app1'
    finally:
        b.close()


def test_fully_opened_branch_matches_the_scope_chain():
    """Opened all the way, the branch is the scope's ancestor chains, in
    each item once (the order follows the depth-sorted scope, as before)."""
    m, b = _browser(SCOPE)
    try:
        def walk(item, path):
            b._selected_chain_expand(item)
            out = []
            for r in range(item.rowCount()):
                c = item.child(r)
                p = c.data(0x0100)
                if p == m._TREE_PLACEHOLDER:
                    continue
                out.append(p)
                if p in b._sel_chain:
                    out += walk(c, p)
            return out
        got = walk(b._selected_root_item, '')
        assert sorted(got) == [
            'C', 'C/app1', 'C/app1/x', 'C/app1/x/y', 'C/app1/z', 'C/app2', 'C/app2/w',
            'M', 'M/dcim', 'X', 'X/a']
    finally:
        b.close()
