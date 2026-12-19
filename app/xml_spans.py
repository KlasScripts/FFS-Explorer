"""xml_spans.py — an Android XML file (text XML or ABX) parsed to an
ElementTree root together with each element's own bytes in the file, so a
report row built from one element can open Record hex at it (B-103).

parse_with_spans(raw) -> (root, spans): *spans* maps id(element) to
(offset, length): from the first byte of the start tag to the last byte of
the end tag (text XML), or from the START_TAG token to the end of the
END_TAG token (ABX). Keep *root* alive while using *spans* (ids are only
unique while the elements exist). Qt-free.
"""
import xml.etree.ElementTree as ET
from xml.parsers import expat

import ccl_abx


def _text_xml(raw: bytes):
    parser = expat.ParserCreate()
    parser.buffer_text = True
    stack, spans, starts = [], {}, {}
    holder = {'fresh': None}      # the element whose start was the last event

    def start(tag, attrs):
        elem = ET.Element(tag, attrs) if not stack else ET.SubElement(stack[-1], tag, attrs)
        if not stack:
            holder['root'] = elem
        stack.append(elem)
        starts[id(elem)] = parser.CurrentByteIndex
        holder['fresh'] = id(elem)

    def end(_tag):
        elem = stack.pop()
        begin = starts.pop(id(elem))
        at = parser.CurrentByteIndex
        # expat reports an end tag at its '</', and an empty element
        # (<a .../>) just past its '/>' with no event between (an attribute
        # may hold a '>', so the tag is not searched for one)
        empty = holder['fresh'] == id(elem) and raw[max(at - 2, 0):at] == b'/>'
        holder['fresh'] = None
        if not empty:
            close = raw.find(b'>', at)
            at = close + 1 if close >= 0 else len(raw)
        spans[id(elem)] = (begin, at - begin)

    def chars(data):
        holder['fresh'] = None
        if not stack:
            return
        elem = stack[-1]
        if len(elem):
            last = elem[-1]
            last.tail = (last.tail or '') + data
        else:
            elem.text = (elem.text or '') + data

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    parser.Parse(raw, True)
    return holder['root'], spans


def parse_with_spans(raw: bytes):
    """(root, {id(element): (offset, length)}) for text XML or ABX."""
    if ccl_abx.is_abx(raw):
        return ccl_abx.abx_bytes_to_xml_root_with_spans(raw)
    return _text_xml(raw)


def span_fields(spans: dict, elem) -> dict:
    """{'raw_offset', 'raw_length'} for *elem*, or blanks when unknown."""
    span = spans.get(id(elem))
    return {"raw_offset": span[0], "raw_length": span[1]} if span else \
        {"raw_offset": "", "raw_length": ""}
