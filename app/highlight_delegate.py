"""highlight_delegate.py — shared item delegate that highlights a search/filter term."""

import html
import re
from collections import OrderedDict

from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate
from PySide6.QtGui import QColor, QFontMetricsF, QPen, QTextDocument, QTextOption
from PySide6.QtCore import QRect, QRectF, Qt

# Roles an Artifact Viewer report sets (artifact_viewer.ArtifactTableModel):
# the row a jump landed on, and a bookmarked row's group colours in its
# Bookmarks cell. Any table without them paints as before.
LANDED_ROLE = Qt.ItemDataRole.UserRole + 60
BOOKMARK_COLORS_ROLE = Qt.ItemDataRole.UserRole + 61
# A report cell's picture when the cell holds an id, not a path (a Photos
# ZUUID, photo_uuid_fields): the file to show, '' for none (B-102).
MEDIA_PATH_ROLE = Qt.ItemDataRole.UserRole + 62
LANDED_COLOR = QColor("#d35400")      # an outline, never a fill: fills are bookmark colours


def paint_bookmark_bands(painter, option, index) -> None:
    """A cell in 2+ bookmark groups: equal hard-edged bands, one per group
    colour, as the File Browser's Name column (BookmarkSplitColorDelegate)."""
    colors = index.data(BOOKMARK_COLORS_ROLE)
    if not colors or len(colors) < 2 or option.state & QStyle.StateFlag.State_Selected:
        return
    r = option.rect
    for i, color in enumerate(colors):
        left = r.left() + r.width() * i // len(colors)
        right = r.left() + r.width() * (i + 1) // len(colors)
        painter.fillRect(QRect(left, r.top(), right - left, r.height()), QColor(color))


def paint_landed_outline(painter, option, index) -> None:
    """The landed row's outline, drawn a cell at a time: top and bottom
    edges on every cell, the left edge on the first column, the right on
    the last."""
    if not index.data(LANDED_ROLE):
        return
    r = option.rect.adjusted(0, 1, -1, -1)
    painter.save()
    painter.setPen(QPen(LANDED_COLOR, 2))
    painter.drawLine(r.topLeft(), r.topRight())
    painter.drawLine(r.bottomLeft(), r.bottomRight())
    if index.column() == 0:
        painter.drawLine(r.topLeft(), r.bottomLeft())
    model = index.model()
    if model is not None and index.column() == model.columnCount() - 1:
        painter.drawLine(r.topRight(), r.bottomRight())
    painter.restore()


class HighlightDelegate(QStyledItemDelegate):
    """Renders cells with the active term highlighted in yellow.

    get_term — callable returning the current term ('' disables highlighting)
    column   — restrict highlighting to a single column index (None = all columns)
    """

    _HL_BG = "#ffeb3b"
    _HL_FG = "#000000"
    # Laid-out documents kept for the cells painted lately: building one is
    # the cost of a paint (0.40 s for one page of search results on the
    # 300k-picture phone), and a repaint (scrolling back, hover, selection)
    # needs the same ones again. Bounded, so memory doesn't grow.
    _CACHE_SIZE = 512

    def __init__(self, get_term, column: int | None = None, parent=None, *, span_role=None):
        super().__init__(parent)
        self._get_term = get_term
        self._column = column
        self._span_role = span_role
        self._docs: OrderedDict = OrderedDict()

    def _cached_doc(self, key, build):
        doc = self._docs.get(key)
        if doc is None:
            doc = self._docs[key] = build()
            if len(self._docs) > self._CACHE_SIZE:
                self._docs.popitem(last=False)
        else:
            self._docs.move_to_end(key)
        return doc

    _FLAT = {9: 32, 10: 32, 11: 32, 12: 32, 13: 32}   # tabs and breaks as spaces

    @staticmethod
    def _matches(text, term, span):
        if span:
            return [tuple(span)]
        return [m.span() for m in re.finditer(re.escape(term), text, re.IGNORECASE)]

    def _highlighted_html(self, text, term, span):
        matches = self._matches(text, term, span)
        parts = []
        pos = 0
        for start, end in matches:
            parts.append(html.escape(text[pos:start]))
            parts.append(f'<span style="background:{self._HL_BG};color:{self._HL_FG};">'
                         f'{html.escape(text[start:end])}</span>')
            pos = end
        parts.append(html.escape(text[pos:]))
        return ''.join(parts)

    def paint(self, painter, option, index):
        paint_bookmark_bands(painter, option, index)
        self._paint_cell(painter, option, index)
        paint_landed_outline(painter, option, index)

    def _paint_cell(self, painter, option, index):
        if self._column is not None and index.column() != self._column:
            super().paint(painter, option, index)
            return

        text = index.data(Qt.ItemDataRole.DisplayRole) or ''
        term = self._get_term()
        span = index.data(self._span_role) if self._span_role is not None else None
        if not text or (not term and not span):
            super().paint(painter, option, index)
            return

        self.initStyleOption(option, index)

        style = option.widget.style() if option.widget else QApplication.style()
        option.text = ''
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)

        if option.state & QStyle.StateFlag.State_Selected:
            fg = option.palette.highlightedText().color().name()
        else:
            fg = option.palette.text().color().name()

        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, option, option.widget)

        width = text_rect.width()

        def build():
            d = QTextDocument()
            d.setDefaultFont(option.font)
            d.setDefaultStyleSheet(f'body {{ color: {fg}; }}')
            d.setHtml(f'<body>{self._highlighted_html(text, term, span)}</body>')
            d.setTextWidth(width)
            d.size()
            return d
        doc = self._cached_doc(('wrap', text, term, span and tuple(span), fg,
                                option.font.key(), width), build)

        hit = self._first_hit(text, term, span)
        if hit is not None and doc.size().height() > text_rect.height() + 0.5:
            self._paint_one_line(painter, option, text, term, span, hit, fg, text_rect)
            return

        painter.save()
        painter.translate(text_rect.topLeft())
        painter.setClipRect(text_rect.translated(-text_rect.topLeft()))
        doc.drawContents(painter)
        painter.restore()

    def _first_hit(self, text, term, span):
        matches = self._matches(text, term, span) if (span or term) else []
        return matches[0] if matches else None

    def _paint_one_line(self, painter, option, text, term, span, hit, fg, rect):
        """Text too long for the cell (a long Search Context or file name in a
        one-line row). Wrapped, the hit could land on a line below the row,
        leaving only a yellow edge. Instead: one line, moved left so the hit
        shows (with some of the text before it when there is room), and "…"
        where text is cut off on either side."""
        # Tabs and line breaks as spaces (same length, so the span stays
        # right); whitespace kept so positions match the text.
        flat = text.translate(self._FLAT)

        def build():
            d = QTextDocument()
            d.setDefaultFont(option.font)
            d.setDocumentMargin(0)
            d.setDefaultStyleSheet(f'body {{ color: {fg}; }}')
            opt = QTextOption()
            opt.setWrapMode(QTextOption.WrapMode.NoWrap)
            d.setDefaultTextOption(opt)
            d.setHtml(f'<body style="white-space:pre">'
                      f'{self._highlighted_html(flat, term, span)}</body>')
            d.size()
            return d
        doc = self._cached_doc(('line', flat, term, span and tuple(span), fg,
                                option.font.key()), build)
        line = doc.firstBlock().layout().lineAt(0)
        start, end = hit
        x0, x1 = line.cursorToX(start)[0], line.cursorToX(end)[0]
        full = line.naturalTextWidth()
        width = rect.width()
        ell = QFontMetricsF(option.font).horizontalAdvance('…')

        shift = 0.0
        if x1 > width - ell:                          # the hit is past the right edge
            avail = max(1.0, width - 2 * ell)
            lead = max(0.0, min(avail / 4, avail - (x1 - x0)))
            shift = max(0.0, x0 - lead)
        left = ell if shift > 0 else 0.0
        right = ell if full - shift > width - left else 0.0
        top = (rect.height() - line.height()) / 2

        painter.save()
        painter.translate(rect.topLeft())
        painter.save()
        painter.setClipRect(QRectF(left, 0, max(0.0, width - left - right), rect.height()))
        painter.translate(left - shift, top)
        doc.drawContents(painter)
        painter.restore()
        painter.setFont(option.font)
        painter.setPen(QColor(fg))
        if left:
            painter.drawText(QRectF(0, top, ell, line.height()),
                             int(Qt.AlignmentFlag.AlignLeft), '…')
        if right:
            painter.drawText(QRectF(width - ell, top, ell, line.height()),
                             int(Qt.AlignmentFlag.AlignLeft), '…')
        painter.restore()
