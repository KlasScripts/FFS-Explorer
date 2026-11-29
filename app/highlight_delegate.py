"""highlight_delegate.py — shared item delegate that highlights a search/filter term."""

import html
import re

from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate
from PySide6.QtGui import QTextDocument
from PySide6.QtCore import Qt


class HighlightDelegate(QStyledItemDelegate):
    """Renders cells with the active term highlighted in yellow.

    get_term — callable returning the current term ('' disables highlighting)
    column   — restrict highlighting to a single column index (None = all columns)
    """

    _HL_BG = "#ffeb3b"
    _HL_FG = "#000000"

    def __init__(self, get_term, column: int | None = None, parent=None, *, span_role=None):
        super().__init__(parent)
        self._get_term = get_term
        self._column = column
        self._span_role = span_role

    def _highlighted_html(self, text, term, span):
        if span:
            start, end = span
            matches = [(start, end)]
        else:
            matches = [m.span() for m in re.finditer(re.escape(term), text, re.IGNORECASE)]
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

        highlighted = self._highlighted_html(text, term, span)

        if option.state & QStyle.StateFlag.State_Selected:
            fg = option.palette.highlightedText().color().name()
        else:
            fg = option.palette.text().color().name()

        doc = QTextDocument()
        doc.setDefaultStyleSheet(f'body {{ color: {fg}; }}')
        doc.setHtml(f'<body>{highlighted}</body>')
        doc.setTextWidth(option.rect.width())

        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, option, option.widget)

        painter.save()
        painter.translate(text_rect.topLeft())
        painter.setClipRect(text_rect.translated(-text_rect.topLeft()))
        doc.drawContents(painter)
        painter.restore()
