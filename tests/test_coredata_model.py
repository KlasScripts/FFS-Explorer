"""coredata_model: the kept-on-deletion properties of a Core Data entity,
read from the store's own model, name the persistent-history tombstones."""
import plistlib
import sqlite3
import zlib

import coredata_model
from artifact_runner import load_artifacts

UID = plistlib.UID


def model_blob(entity, props):
    """A Z_MODELCACHE blob: an archived model with one entity and its
    properties' NSFlagsKey values (the shape read from Photos.sqlite)."""
    objs = ['$null', entity]
    keys, values = [], []
    for name, flags in props.items():
        objs.append(name)
        keys.append(UID(len(objs) - 1))
        objs.append({'NSPropertyName': UID(len(objs) - 1), 'NSFlagsKey': flags})
        values.append(UID(len(objs) - 1))
    objs.append({'NS.keys': keys, 'NS.objects': values})
    objs.append({'NSEntityName': UID(1), 'NSProperties': UID(len(objs) - 1)})
    data = plistlib.dumps({'$archiver': 'NSKeyedArchiver', '$objects': objs, '$top': {},
                           '$version': 100000}, fmt=plistlib.FMT_BINARY)
    comp = zlib.compressobj(wbits=-15)
    return comp.compress(data) + comp.flush()


def test_kept_properties_in_name_order():
    blob = model_blob('Asset', {'uuid': 16, 'filename': 0, 'cloudDeleteState': 16,
                                'cloudAssetGUID': 16, 'trashedState': 0})
    assert coredata_model.history_tombstones(blob, 'Asset') == ['cloudAssetGUID', 'cloudDeleteState', 'uuid']
    assert coredata_model.history_tombstones(blob, 'Album') is None
    assert coredata_model.history_tombstones(b'not a model', 'Asset') is None
    assert coredata_model.history_tombstones(model_blob('Asset', {'uuid': 0}), 'Asset') is None


def test_deletion_history_reads_slots_by_the_model(tmp_path):
    """iOS 15 keeps cloudAssetGUID, cloudDeleteState, uuid: the asset's
    uuid is slot 2, not slot 0 (the iCloud id)."""
    db = tmp_path / 'Photos.sqlite'
    c = sqlite3.connect(db)
    c.executescript("""
        CREATE TABLE Z_PRIMARYKEY (Z_ENT INT, Z_NAME TEXT, Z_SUPER INT);
        INSERT INTO Z_PRIMARYKEY VALUES (3, 'Asset', 0);
        CREATE TABLE ACHANGE (Z_PK INTEGER PRIMARY KEY, ZENTITY INT, ZENTITYPK INT, ZCHANGETYPE INT,
          ZTRANSACTIONID INT, ZTOMBSTONE0, ZTOMBSTONE1, ZTOMBSTONE2, ZTOMBSTONE3, ZTOMBSTONE4, ZTOMBSTONE5);
        CREATE TABLE ATRANSACTION (Z_PK INTEGER PRIMARY KEY, ZTIMESTAMP REAL);
        INSERT INTO ATRANSACTION VALUES (1, 700000000);
        INSERT INTO ACHANGE VALUES (1, 3, 9, 2, 1, '11111111-1111-1111-1111-111111111111', 1,
          'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee', NULL, NULL, NULL);
        CREATE TABLE Z_MODELCACHE (Z_CONTENT BLOB);
    """)
    c.execute('INSERT INTO Z_MODELCACHE VALUES (?)', (model_blob('Asset', {
        'cloudAssetGUID': 16, 'cloudDeleteState': 16, 'uuid': 16, 'trashedDate': 0}),))
    c.commit(); c.close()
    mod = dict(load_artifacts('ios')[0])['photos_deletion_history']
    row = mod.run({'photos_db': str(db)})[0]
    assert row['asset_uuid'] == 'AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE'
    assert row['cloud_asset_guid'] == '11111111-1111-1111-1111-111111111111'
    assert (row['cloud_delete_state'], row['moved_to_trash'], row['source']) == (1, None, 'Photos library')
    assert row['tombstones_read_as'] == 'cloudAssetGUID, cloudDeleteState, uuid'
