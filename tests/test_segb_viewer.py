"""Binary plist fields in the generic SEGB record view."""
import os
import plistlib
from types import SimpleNamespace

import blackboxprotobuf
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget

from segb_schemas import get_schema
from segb_viewer import SegbViewerMixin


class Viewer(QWidget, SegbViewerMixin):
    pass


@pytest.fixture
def viewer():
    app = QApplication.instance() or QApplication([])
    host = Viewer()
    tab = host._setup_segb_tab()
    yield host
    tab.close()
    host.close()
    app.processEvents()


def _display(viewer, fields, typedef, stream):
    viewer._segb_schema = get_schema(stream)
    viewer._segb_view = [(0, SimpleNamespace(
        data=bytes(blackboxprotobuf.encode_message(fields, typedef)),
    ))]
    viewer._on_segb_record_selected(0)
    return viewer._segb_tree_model.invisibleRootItem()


@pytest.mark.parametrize(("stream", "field"), [
    ("UserActivityMetadata", "2"),
    ("UniversalRecents.UserActivity.Metadata", "2"),
    ("App.Intent", "8"),
    ("Unrecognised", "19"),
])
def test_open_plist_and_nested_nsdata(viewer, stream, field):
    inner = plistlib.dumps({"title": "Nested title"}, fmt=plistlib.FMT_BINARY)
    outer = plistlib.dumps({"contentAttributeSetData": {"NS.data": inner}},
                           fmt=plistlib.FMT_BINARY)
    root = _display(viewer, {field: outer, "30": b"ordinary"},
                    {field: {"type": "bytes", "name": ""}, "30": {"type": "bytes", "name": ""}}, stream)
    outer_row = root.child(0)
    assert root.child(0, 1).text() == "Binary plist"
    assert root.child(1, 1).text() == "bytes"
    assert root.child(1).child(0).text() == "(hex)"

    viewer._segb_tree_view.activated.emit(root.child(0, 2).index())
    outer_dict = outer_row.child(0)
    nsdata_parent = outer_dict.child(0)
    nested_row = nsdata_parent.child(0)
    assert nested_row.text() == "NS.data"
    assert nsdata_parent.child(0, 1).text() == "Binary plist"
    viewer._segb_tree_view.expand(nested_row.index())
    assert nested_row.child(0).child(0, 2).text() == "Nested title"


def test_nested_protobuf_location_plist(viewer):
    blob = plistlib.dumps({"location": "fixture"}, fmt=plistlib.FMT_BINARY)
    fields = {"7": {"2": {"6": blob}}}
    typedef = {"7": {"type": "message", "name": "", "message_typedef": {
        "2": {"type": "message", "name": "", "message_typedef": {"6": {"type": "bytes", "name": ""}}},
    }}}
    root = _display(viewer, fields, typedef, "_DKEvent.App.LocationActivity")
    parent = root.child(0).child(0)
    assert parent.child(0, 1).text() == "Binary plist"
    viewer._segb_tree_view.expand(parent.child(0).index())
    assert parent.child(0).child(0).child(0, 2).text() == "fixture"


def test_invalid_plist_keeps_hex_available(viewer):
    root = _display(viewer, {"1": b"bplist-invalid"}, {"1": {"type": "bytes", "name": ""}}, None)
    row = root.child(0)
    viewer._segb_tree_view.expand(row.index())
    assert row.child(0).text() == "(hex)"
    assert row.child(0, 1).text() == "Decode failed"


def test_export_json_includes_plist_values_when_schema_says_double():
    import blackboxprotobuf

    from segb_schemas import get_schema
    from segb_viewer import _export_segb_protobuf

    inner = plistlib.dumps({"title": "Nested title"}, fmt=plistlib.FMT_BINARY)
    outer = plistlib.dumps({"contentAttributeSetData": {"NS.data": inner}},
                           fmt=plistlib.FMT_BINARY)
    schema = get_schema("UserActivityMetadata")["typedef"]
    data = bytes(blackboxprotobuf.encode_message(
        {"2": outer, "30": b"ordinary"},
        {"2": {"type": "bytes", "name": ""}, "30": {"type": "bytes", "name": ""}},
    ))
    exported = _export_segb_protobuf(blackboxprotobuf, data, schema)
    assert exported["2"]["contentAttributeSetData"]["NS.data"]["title"] == "Nested title"
    assert exported["30"] == b"ordinary"


def test_repeated_bytes_require_header_at_start(viewer):
    blob = plistlib.dumps({"title": "fixture"}, fmt=plistlib.FMT_BINARY)
    root = _display(viewer, {"1": [b"prefix " + blob, blob]},
                    {"1": {"type": "bytes", "name": ""}}, None)
    repeated = root.child(0)
    assert repeated.child(0, 1).text() == "bytes"
    assert repeated.child(1, 1).text() == "Binary plist"
