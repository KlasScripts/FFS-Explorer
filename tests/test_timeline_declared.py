"""Every report time column says what it means on the Timeline, or why it is
not an event (owner, 2026-12-19: "make sure all reports do that"). A time with
neither was left off the Timeline as "meaning not written yet"; a new report
fails here until each of its times is declared in timeline_fields or
timeline_skip."""
import pytest

from artifact_runner import load_artifacts


@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_every_time_column_is_declared(platform):
    mods, errors = load_artifacts(platform)
    assert not errors, errors
    missing = []
    for name, mod in mods:
        units = getattr(mod, 'timestamp_fields', None) or {}
        decl = getattr(mod, 'timeline_fields', None) or {}
        skip = getattr(mod, 'timeline_skip', None) or {}
        for field in units:
            if field not in decl and field not in skip:
                missing.append(f"{name}.{field}")
            if field in decl and not str(decl[field].get('meaning') or '').strip():
                missing.append(f"{name}.{field} (no meaning)")
            if field in skip and not str(skip[field] or '').strip():
                missing.append(f"{name}.{field} (no reason)")
    assert not missing, missing
