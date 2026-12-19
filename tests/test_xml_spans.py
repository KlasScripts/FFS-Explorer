"""B-103: each Android XML element's own bytes, for Record hex."""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))
import xml.etree.ElementTree as ET

import ccl_abx
import xml_spans


def _texts(raw):
    root, spans = xml_spans.parse_with_spans(raw)
    return root, [(e.tag, raw[spans[id(e)][0]:sum(spans[id(e)])]) for e in root.iter()]


def test_text_xml_element_spans():
    raw = (b'<?xml version="1.0"?>\n<settings version="1">'
           b'<setting id="1" name="a" value="x>y" />\n'
           b'<setting id="2" name="b">t</setting><c/><d></d></settings>')
    root, got = _texts(raw)
    assert got == [
        ('settings', raw[raw.index(b'<settings'):]),
        ('setting', b'<setting id="1" name="a" value="x>y" />'),
        ('setting', b'<setting id="2" name="b">t</setting>'),
        ('c', b'<c/>'),
        ('d', b'<d></d>'),
    ]
    # the same tree ElementTree builds
    ref = ET.fromstring(raw)
    assert [(e.tag, e.attrib, e.text) for e in root.iter()] == \
        [(e.tag, e.attrib, e.text) for e in ref.iter()]


def _abx_sample():
    """A small ABX document written by hand: <a><b k="v"/></a>."""
    out = io.BytesIO()
    out.write(ccl_abx.AbxReader.MAGIC)
    out.write(bytes([0x10]))                    # START_DOCUMENT, TYPE_NULL

    def interned(name):
        b = name.encode()
        out.write((0xFFFF).to_bytes(2, 'big', signed=False))
        out.write(len(b).to_bytes(2, 'big')); out.write(b)

    def tag(kind, name, index=None):
        out.write(bytes([0x30 | kind]))          # TYPE_STRING_INTERNED
        if index is None:
            interned(name)
        else:
            out.write(index.to_bytes(2, 'big'))
    tag(2, 'a'); start_b = out.tell(); tag(2, 'b')
    out.write(bytes([0x2F])); interned('k')     # ATTRIBUTE, TYPE_STRING
    out.write((1).to_bytes(2, 'big')); out.write(b'v')
    tag(3, None, 1); end_b = out.tell()         # </b> (interned index 1)
    tag(3, None, 0)                             # </a>
    out.write(bytes([0x11]))                    # END_DOCUMENT, TYPE_NULL
    return out.getvalue(), start_b, end_b


def test_abx_element_spans():
    raw, start_b, end_b = _abx_sample()
    root, spans = xml_spans.parse_with_spans(raw)
    b = root.find('b')
    assert b.get('k') == 'v'
    assert spans[id(b)] == (start_b, end_b - start_b)
    # decoding without spans is unchanged
    assert ET.tostring(ccl_abx.abx_bytes_to_xml_root(raw)) == ET.tostring(root)
