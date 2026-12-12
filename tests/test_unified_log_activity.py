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
    transition = ("<SBMainWorkspaceTransitionRequest: 0x1244b9ae0; eventLabel: "
                  "OpenApplication(sceneID:com.apple.mobileslideshow-default)ForRequester(SpringBoard.98470); display")
    row["message"] = "Executing request: " + transition
    assert activity_fields("app_launches", row) == {
        "observation": "SpringBoard executed an app open request",
        "app_bundle": "com.apple.mobileslideshow", "requester": "SpringBoard", "requester_pid": 98470,
    }
    row["message"] = "Can execute transition request: " + transition
    assert activity_fields("app_launches", row) is None
    row["message"] = "Launching application com.example.app from icon ABC, location: HomeScreen"
    assert activity_fields("app_launches", row)["icon_location"] == "HomeScreen"
    row["message"] = ("Launching application com.apple.MobileSMS from icon <SBApplicationIcon: 0x1167195c0; "
                      "uniqueIdentifier: com.apple.MobileSMS; bundleID: com.apple.MobileSMS>, "
                      "location: SBIconLocationAppLibraryCategoryPodExpanded")
    assert activity_fields("app_launches", row) == {
        "observation": "SpringBoard recorded a launch from an icon", "app_bundle": "com.apple.MobileSMS",
        "icon_location": "SBIconLocationAppLibraryCategoryPodExpanded",
    }
    row["process"] = "notSpringBoard"
    assert activity_fields("app_launches", row) is None


def test_notification_tap_names_the_launched_app_and_delivery_stays_a_request():
    # iOS 27.2 simulator, 2026-12-09: a banner tap, then its launch and open request.
    row = {"process": "SpringBoard", "subsystem": "com.apple.UserNotificationsKit", "category": "Lists",
           "message": "Notification cell tap performing default action for request 7A80-83A8"}
    assert activity_fields("app_launches", row) == {"observation": "SpringBoard recorded a notification tap"}
    row.update(subsystem="com.apple.UserNotifications", category="AppLaunching", message=(
        "[com.apple.mobileslideshow] Launch application in foreground for notification response action "
        "com.apple.UNNotificationDefaultActionIdentifier"))
    assert activity_fields("app_launches", row) == {
        "observation": "App launched for a notification's response action",
        "app_bundle": "com.apple.mobileslideshow",
        "notification_action": "com.apple.UNNotificationDefaultActionIdentifier",
    }
    row["message"] = "Launch application com.example.app"
    assert activity_fields("app_launches", row) == {
        "observation": "UserNotifications logged an application launch message",
    }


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
