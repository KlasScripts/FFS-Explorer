"""Observed simulator records and upstream-only app launch formats."""

from unified_log_activity import activity_fields


def test_generic_orientation_transition_does_not_identify_a_launch():
    row = {"process": "/System/SpringBoard", "subsystem": "com.apple.SpringBoard",
           "category": "Workspace", "message": "[SwitcherOrientation] transition source: Rotation"}
    assert activity_fields("app_launches", row) is None
    row["message"] = 'Received trusted open application request for "com.apple.Preferences" from <FBProcess>.'
    assert activity_fields("app_launches", row) == {
        "observation": "SpringBoard received an app open request",
        "app_bundle": "com.apple.Preferences",
    }
    # The shared scan does not keep "eventLabel: OpenApplication(" transitions,
    # so the report does not classify them (no row could ever reach it).
    row["message"] = "eventLabel: OpenApplication(sceneID:lab.gtlab.launchlinkhost-default)ForRequester(bridge)"
    assert activity_fields("app_launches", row) is None
    row["message"] = "Launching application com.example.app from icon ABC, location: HomeScreen"
    assert activity_fields("app_launches", row)["icon_location"] == "HomeScreen"
    row["process"] = "notSpringBoard"
    assert activity_fields("app_launches", row) is None


def test_frontboard_directions_and_unhandled_scheme_remain_distinct():
    row = {"process": "SpringBoard", "subsystem": "com.apple.FrontBoard",
           "category": "Scene", "message":
           "[(FBSceneManager):sceneID:lab.gtlab.launchlinkhost-default] Sending action(s) in update: UIOpenURLAction"}
    assert activity_fields("link_opens", row) == {
        "observation": "URL action sent to app scene", "app_bundle": "lab.gtlab.launchlinkhost",
    }
    row.update(category="SceneClient", message=
               "[(FBSceneManager):sceneID:com.apple.mobilesafari-E3402AA3-66C1-468D-BEEC-836BA267B203] "
               "Received action(s) in scene-create: UIOpenURLAction")
    assert activity_fields("link_opens", row) == {
        "observation": "URL action received by app scene", "app_bundle": "com.apple.mobilesafari",
    }
    row["subsystem"] = "com.example.app"
    assert activity_fields("link_opens", row) == {"observation": "URL action mentioned in log"}
    row.update(subsystem="com.apple.launchservices", category="open",
               message="ERROR: There is no registered handler for URL scheme gtlab-unregistered-control")
    assert activity_fields("link_opens", row) == {
        "observation": "No registered handler for URL scheme", "url_scheme": "gtlab-unregistered-control",
    }
