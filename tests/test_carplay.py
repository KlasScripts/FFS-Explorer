"""CarPlay report: each source's rows from small synthetic files, and the
values whose meaning is not established are labelled so (artifacts/ios/carplay.py)."""
import datetime
import importlib.util
import os
import plistlib
import sys

ROOT = os.path.join(os.path.dirname(__file__), '..')
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

spec = importlib.util.spec_from_file_location('carplay', os.path.join(ROOT, 'artifacts', 'ios', 'carplay.py'))
carplay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(carplay)

COCOA = datetime.datetime(2001, 1, 1, tzinfo=datetime.timezone.utc).timestamp()


def test_paired_cars_have_no_time():
    rows = list(carplay._paired_cars({'pairings': {'ID1': {
        'name': 'NissanConnect', 'supportsUSBCarPlay': True, 'supportsWirelessCarPlay': False}}},
        'p', 'com.apple.carplay.plist'))
    assert len(rows) == 1 and rows[0]['vehicle'] == 'NissanConnect'
    assert rows[0]['timestamp'] is None and 'USB' in rows[0]['detail'] and 'wireless' not in rows[0]['detail']


def test_last_connection_v2_and_v1_mapping():
    v2 = list(carplay._last_connection({'LastVehicleConnectionV2': [
        743789624.3, 743790099.8, 'CarKit NissanConnect', '', '', 743790299.2]}, 'p', 'l'))[0]
    assert v2['timestamp'] == 743789624.3 + COCOA and v2['end_time'] == 743790099.8 + COCOA
    assert v2['other_time'] == 743790299.2 + COCOA and 'not established' in v2['detail']
    v1 = list(carplay._last_connection({'LastVehicleConnection': [
        100.0, 200.0, 'CarKit Car', 300.0]}, 'p', 'l'))[0]
    assert (v1['timestamp'], v1['other_time'], v1['end_time']) == (100 + COCOA, 200 + COCOA, 300 + COCOA)


def test_carkit_event_reference_date_is_not_a_time():
    ref = datetime.datetime(2001, 1, 1)
    rows = list(carplay._carkit_events({'CARConnectionTimeEventStoreKey': [
        {'event': 'CARCarKitTransportEvent', 'eventType': '4', 'transportType': 'USB',
         'timestamp': datetime.datetime(2024, 7, 27, 16, 13, 43)},
        {'event': 'DHCP completed', 'eventType': '2', 'timestamp': ref}]}, 'p', 'k'))
    assert rows[0]['timestamp'] == datetime.datetime(2024, 7, 27, 16, 13, 43,
                                                     tzinfo=datetime.timezone.utc).timestamp()
    assert 'type 4' in rows[0]['detail'] and 'USB' in rows[0]['detail']
    assert rows[1]['timestamp'] is None and 'reference date' in rows[1]['detail']


def test_recent_app_time_meaning_not_claimed():
    rows = list(carplay._recent_apps({'CARRecentAppHistory': {'com.apple.Maps': 1705426544.68}}, 'p', 'r'))
    assert rows[0]['app'] == 'com.apple.Maps' and 'not established' in rows[0]['event']


def test_cocoa_rejects_non_times():
    assert carplay._cocoa(float('nan')) is None and carplay._cocoa('x') is None
    assert carplay._cocoa(63113904000.0) is None            # NSDate distantFuture
