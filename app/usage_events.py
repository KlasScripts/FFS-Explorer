"""usage_events.py — Android's UsageEvents.Event type codes and their names
(AOSP UsageEvents.Event constants), shared by the reports that store them:
Usage Stats, and Digital Wellbeing (Google and Samsung), which copy its
events. Qt-free.
"""

EVENT_TYPES = {
    0: "NONE",
    1: "ACTIVITY_RESUMED",
    2: "ACTIVITY_PAUSED",
    3: "END_OF_DAY",
    4: "CONTINUE_PREVIOUS_DAY",
    5: "CONFIGURATION_CHANGE",
    6: "SYSTEM_INTERACTION",
    7: "USER_INTERACTION",
    8: "SHORTCUT_INVOCATION",
    9: "CHOOSER_ACTION",
    10: "NOTIFICATION_SEEN",
    11: "STANDBY_BUCKET_CHANGED",
    12: "NOTIFICATION_INTERRUPTION",
    13: "SLICE_PINNED_PRIV",
    14: "SLICE_PINNED",
    15: "SCREEN_INTERACTIVE",
    16: "SCREEN_NON_INTERACTIVE",
    17: "KEYGUARD_SHOWN",
    18: "KEYGUARD_HIDDEN",
    19: "FOREGROUND_SERVICE_START",
    20: "FOREGROUND_SERVICE_STOP",
    21: "CONTINUING_FOREGROUND_SERVICE",
    22: "ROLLOVER_FOREGROUND_SERVICE",
    23: "ACTIVITY_STOPPED",
    24: "ACTIVITY_DESTROYED",
    25: "FLUSH_TO_DISK",
    26: "DEVICE_SHUTDOWN",
    27: "DEVICE_STARTUP",
    28: "USER_UNLOCKED",
    29: "USER_STOPPED",
    30: "LOCUS_ID_SET",
    31: "APP_COMPONENT_USED",
}
