"""A long Search Context keeps its hit visible in a one-line cell: the
text used to wrap, and the hit fell on a line below the row, leaving only the
yellow edge (seen on the iOS 17 case, v0.50.89)."""
import os
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]


def _render(context, span, width=320):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QStandardItem, QStandardItemModel
    from PySide6.QtWidgets import QApplication, QTableView
    from highlight_delegate import HighlightDelegate

    QApplication.instance() or QApplication([])
    model = QStandardItemModel(1, 1)
    item = QStandardItem(context)
    item.setData(span, Qt.ItemDataRole.UserRole)
    model.setItem(0, 0, item)
    view = QTableView()
    view.setModel(model)
    view.setColumnWidth(0, width)
    view.setItemDelegate(HighlightDelegate(lambda: 'x', span_role=Qt.ItemDataRole.UserRole))
    view.resize(width + 60, 80)
    rect = view.visualRect(model.index(0, 0))
    img = view.viewport().grab().toImage()
    yellow = dark = 0
    for y in range(rect.top(), rect.bottom()):
        for x in range(rect.left(), rect.right()):
            c = img.pixelColor(x, y)
            if c.red() > 200 and c.green() > 200 and c.blue() < 120:
                yellow += 1
            elif c.red() < 90 and c.green() < 90 and c.blue() < 90:
                dark += 1
    return yellow, dark


def test_hit_far_into_long_context_is_drawn():
    for context, span in [
            ('ab ' * 100 + 'needle' + ' cd' * 50, (300, 306)),        # words before
            ('Q' * 400 + 'needle' + 'z' * 50, (400, 406)),            # one long run
            ('aaaa bbbb ' * 3 + 'K' * 200 + ' tail', (30, 230))]:     # hit wider than the cell
        yellow, dark = _render(context, span)
        assert yellow > 200, (context[:20], yellow)


def test_short_context_unchanged():
    yellow, dark = _render('before needle after', (7, 13))
    assert yellow > 50 and dark > 20
