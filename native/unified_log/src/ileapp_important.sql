-- Source: iLEAPP scripts/artifacts/logarchive.py, logarchive_artifacts
-- Revision: 32133913e6306124662bf1247ff4cc879ddde9f1. Distributed under the MIT license.
SELECT *
    FROM logarchive
    WHERE (event_message LIKE '%Take screenshot%'
        OR event_message LIKE '%Time change: Clock shifted by%'
        OR event_message LIKE '%BoutDetector (stepBout): Identified potential walking bout%'
        OR event_message LIKE '%Has contact name and phone number%'
        OR event_message LIKE '%charger connected state change%'
        OR event_message LIKE '%Motion State Transition:%'
        OR event_message LIKE '%CarPlay Connection Event:%'
        OR event_message LIKE '%CoreAnalytics event: com.apple.accessories.connection.added%'
        OR event_message LIKE '%CoreAnalytics event: com.apple.accessories.endpoint.accessroryInfoChanged%'
        OR event_message LIKE '%Start #SpeechRequest id%'
        OR event_message LIKE '%Received Orientation%'
        OR event_message LIKE '%Effective device orientation%'
        OR event_message LIKE '%Received: Match Started%'
        OR event_message LIKE '%Received: Face%'
        OR event_message LIKE '%Received: Authenticated%'
        OR event_message LIKE '%AppleAccount Authenticated:%'
        OR event_message LIKE '%=> Transitioning to state:%'
        OR event_message LIKE '%Received: Screen%'
        OR event_message LIKE '%Screen did lock%'
        OR event_message LIKE '%ScreenOn changed%'
        OR event_message LIKE '%Screen shut off%'
        OR event_message LIKE '%screen is locked%'
        OR event_message LIKE '%screen is unlocked%'
        OR event_message LIKE '%Device unlocked%'
        OR event_message LIKE '%Device lock status%'
        OR event_message LIKE '%Biometric match complete%'
        OR (subsystem LIKE 'com.apple.SpringBoard' AND event_message LIKE 'UILocked:%')
        OR event_message LIKE '%SBIconView touches began with event:%'
        OR event_message LIKE '%Setting process visibility%'
        OR event_message LIKE '%WiFi state changed:%'
        OR event_message LIKE '%Toggled WiFi state%'
        OR event_message LIKE '%is WiFi associated?%'
        OR event_message LIKE '%link status changed%'
        OR event_message LIKE '%reachability changed%'
        OR event_message LIKE '%ISNetworkObserver%'
        OR event_message LIKE '%ForgetSSID%'
        OR event_message LIKE '%en0: SSID%'
        OR event_message LIKE '%Removing Lease SSID%'
        OR event_message LIKE '%SysMon: WiFi state changed:%'
        OR event_message LIKE '%WiFiManagerClientRemoveNetworkWithReason:%'
        OR event_message LIKE '%WiFiSecurityRemovePassword%'
        OR event_message LIKE '%AlwaysOnWifi:%'
        OR event_message LIKE '%WiFiDeviceManagerSetNetworks:%'
        OR event_message LIKE '%Scanning For Broadcast found:%'
        OR event_message LIKE '%Scanning Remaining Channels%'
        OR event_message LIKE '%WiFiSettlementObserver _handleScanResults%'
        OR event_message LIKE '%Attempting to join%'
        OR event_message LIKE '%WiFiLQAMgrSetCurrentNetwork: Joined SSID:%'
        OR event_message LIKE '%Preparing background scan request for %'
        OR event_message LIKE '%WiFiNetworkPrepareKnownBssList%'
        OR event_message LIKE '%to list of known networks%'
        OR event_message LIKE '%{AUTOJOIN, SCAN*} Scanning 2Ghz Channels found:%'
        OR event_message LIKE '%{AUTOJOIN, SCAN*} Scanning 5Ghz Channels found:%'
        OR event_message LIKE '%Auto join association succeeded%'
        OR event_message LIKE '%ATXModeDrivingFeaturizer: Driving mode%'
        OR event_message LIKE '%ATXModeCorrelatedAppsDataSource: user%'
        -- The observed locationd form is 'VEHICULAR: vehicularStartTime' with a
        -- space after the colon, which the original unspaced pattern missed; the
        -- bare token matches both.
        OR event_message LIKE '%vehicularStartTime%'
        OR event_message LIKE '%Handling com.apple.vehiclePolicy.DNDMode notification%'
        OR event_message LIKE '%Get mode configuration, identifier=com.apple.donotdisturb.mode.driving%'
        OR event_message LIKE '%Engaging Driving%'
        OR event_message LIKE '%ATXModeDrivingFeaturizer: received new DNDWD event%'
        OR event_message LIKE '%Airplane Mode is now 1%'
        OR event_message LIKE '%Airplane Mode is now On%'
        OR event_message LIKE '%Setting airplane mode to true%'
        OR event_message LIKE '%Airplane mode now active%'
        OR event_message LIKE '%Airplane mode now active%'
        OR event_message LIKE '%enabling airplanemode%'
        OR event_message LIKE '%Airplane mode changed%'
        OR event_message LIKE '%Airplane Mode is now 0%'
        OR event_message LIKE '%Airplane Mode is now Off%'
        OR event_message LIKE '%Airplane Mode is now On%'
        OR event_message LIKE '%Setting airplane mode to false%'
        OR event_message LIKE '%Airplane mode now inactive%'
        OR event_message LIKE '%Airplane mode Disabled%'
        OR event_message LIKE '%Bluetooth state changed%'
        OR event_message LIKE '%Sending new bluetooth state%'
        OR event_message LIKE '%Bluetooth state changed PoweredOn%'
        OR event_message LIKE '%ServiceManager disconnection result for%'
        OR event_message LIKE '%Device type is%'
        OR event_message LIKE '%is asking to connect device%'
        OR event_message LIKE '%Received connection result for%'
        OR event_message LIKE '%Received disconnection result for%'
        OR event_message LIKE '%Received handsfree disconnection%'
        OR event_message LIKE '%Sending ring notification for call%'
        OR event_message LIKE '%Accepting incoming audio connection%'
        OR event_message LIKE '%Received voice audio connected%'
        OR event_message LIKE '%Stopping A2DP audio streaming%'
        OR event_message LIKE '%Bluetooth A2DP device%'
        OR event_message LIKE '%Bluetooth Daemon: A2DP streaming%'
        OR event_message LIKE '%Starting Media connection to device%'
        OR event_message LIKE '%Received voice disconnection%'
        OR event_message LIKE '%Disconnecting audio from device%'
        OR event_message LIKE '%Audio was already disconnected%'
        OR event_message LIKE '%Toggled Bluetooth state from%'
        OR event_message LIKE '%CUBluetoothDevice%'
        OR event_message LIKE '%handsfree device disconnected%'
        OR event_message LIKE '%handsfree device connected%'
        OR event_message LIKE '%Bluetooth state updated%'
        OR event_message LIKE '%Bluetooth power is now off%'
        OR event_message LIKE '%Bluetooth state%'
        OR event_message LIKE '%Sending call state update%'
        OR event_message LIKE '%A2DP LinkQualityReport%'
        OR event_message LIKE '%AudioQueueIsPlaying%'
        OR event_message LIKE '%VolumeIncrement%'
        OR event_message LIKE '%VolumeIncreasePress%'
        OR event_message LIKE '%VolumeDecreasePress%'
        OR event_message LIKE '%Volume active%'
        OR event_message LIKE '%PlaybackQueueInvalidation%'
        OR event_message LIKE '%volumeValueDidChange%'
        OR event_message LIKE '%SBVolumeControl%'
        OR event_message LIKE '%SBSOSClawGestureObserver - button press noted%'
        OR event_message LIKE '%brightness change:%'
        OR event_message LIKE '%SBRingerControl activateRingerHUD%'
        OR event_message LIKE '%SBRingerHUDViewController setRingerSilent:%'
        OR event_message LIKE '%ringer state changed to:%'
        OR event_message LIKE '%Allowing tap for icon view%'
        OR event_message LIKE '%Launching application%'
        OR event_message LIKE '%transition source:%'
        OR (event_message LIKE '%Launch application%' AND subsystem LIKE '%com.apple.UserNotifications%')
        -- Not iLEAPP: the iOS 27.2 wording of the notification tap, and the workspace
        -- request that names who asked for an app to open (rules/app_launches.json).
        OR event_message LIKE '%Notification cell tap performing default action%'
        OR event_message LIKE '%eventLabel: OpenApplication(%'
        OR event_message LIKE '%[Flashlight Controller]%'
        OR event_message LIKE '%<<<<AVFlashlight>>>>-%'
        -- AVFoundation's logging macro renders as '<<<< AVFlashlight >>>> -[AVFlashlight
        -- turnPowerOff]: ...' with spaces inside the brackets on iOS 17.1, which the
        -- unspaced predicate above misses entirely. Both forms are kept because the
        -- unspaced one was written from observed output on another release. The method
        -- prefix is not matched, so class methods ('+[') are picked up too.
        OR event_message LIKE '%<<<< AVFlashlight >>>>%'
        OR event_message LIKE '%Tethering is now enabled with%'
        OR event_message LIKE '%Tethering is now disabled with%'
        OR event_message LIKE '%Received notification that wireless modem state changed%'
        OR event_message LIKE '%Previous tethering state was%'
        -- logarchive_navigation. Collected by subsystem rather than by spoken
        -- guidance text. The MapsNavigation framework logs under com.apple.Navigation
        -- out of navd; the categories beneath it differ completely between iOS 16-18
        -- (MNNavigationStateManager, MNNavigationXPC) and iOS 26
        -- (FamiliarRouteAuthorizationChecker, GEONavigationListener), so the subsystem
        -- prefix is matched rather than a category list. Keep this as LIKE: the
        -- com.apple.navigation.VirtualGarage subsystem has a lowercase n and is only
        -- matched because SQLite LIKE is case-insensitive for ASCII.
        OR subsystem LIKE 'com.apple.Navigation%'
        -- Patterns below were added by the 2026-08-01 unified log predicate survey.
        -- Each is documented in the source cited by the artifact that consumes it
        -- (see __artifacts_v2__ notes) and, unless noted there, was observed in an
        -- iOS 18.7 image. Grouped by consuming artifact.
        -- logarchive_calls
        OR event_message LIKE '%Started tracking call%'
        OR event_message LIKE '%Dialed call%'
        OR event_message LIKE '%Call started outgoing%'
        OR event_message LIKE '%All calls ended%'
        OR event_message LIKE '%Received trusted open application request%'
        OR event_message LIKE '%Resuming to tab type%'
        OR event_message LIKE '%tab bar tab changed%'
        OR (category LIKE 'ims'
            AND (event_message LIKE '%Incoming call %from %'
                 OR event_message LIKE '%Alerting user of incoming call%'
                 OR event_message LIKE '%Sending Incoming Call notification%'))
        -- logarchive_dialed_numbers. The whole call.provider category is collected
        -- rather than a message pattern: the teardown block carries only kActionType
        -- and kUuid, with no distinctive text to anchor on. On the iOS 26.5.2 image
        -- the category held 328 records across three calls, and 1,482 records on the
        -- iOS 18.7 image, so the volume is small either way. The sibling 'call'
        -- category, 199 records on that image, carries the Call(StatusUpdate) state
        -- chain the artifact reads plus the surrounding CommCenter call bookkeeping.
        -- ContactSearchManager is matched by category for the same reason its message
        -- text is not: 'Searching for' on its own matched 808 unrelated records on
        -- the iOS 26.5.2 image.
        OR category = 'call.provider'
        OR category = 'call'
        OR category = 'ContactSearchManager'
        -- logarchive_calls (keypad tones) and logarchive_typing (key sounds); the
        -- actionID space also carries other UI sounds, which stay in this table
        -- for context without a dedicated artifact
        OR event_message LIKE '%Incoming Request : actionID%'
        -- logarchive_typing
        OR category = 'KeyboardSignposts'
        -- logarchive_faceid_presence
        OR event_message LIKE '%PearlCamFrameReceived%'
        OR event_message LIKE '%getFaceDetectInfo%'
        OR event_message LIKE '%[User Presence Monitor]%'
        -- logarchive_pocket_state
        OR event_message LIKE '%Doppler in pocket state%'
        OR event_message LIKE '%PocketState changed%'
        -- logarchive_touch
        OR event_message LIKE '%contact _ presence:%'
        OR event_message LIKE '%touchstats%'
        OR event_message LIKE '%received tapToWake%'
        OR event_message LIKE '%send tapToWake%'
        OR event_message LIKE '%tapToWakeDidRecognize%'
        OR event_message LIKE '%AttentionAwareness.Touch%'
        -- logarchive_usb_connections
        OR event_message LIKE '%plugin state changed to%'
        OR event_message LIKE '%IOAccessoryUSBConnectShim%'
        -- logarchive_camera
        OR event_message LIKE '%will change to: Photo%'
        OR event_message LIKE '%MomentCapture%'
        OR event_message LIKE '%Still image capture type%'
        OR event_message LIKE '%IrisWillBeginCapture%'
        OR event_message LIKE '%added photo to library%'
        OR event_message LIKE '%added video to library%'
        OR event_message LIKE '%Created asset IMG%'
        -- logarchive_notifications
        OR event_message LIKE '%removing notification request%'
        OR event_message LIKE '%expanding notification group%'
        OR event_message LIKE '%notification cell executing default action%'
        OR event_message LIKE '%will present long look%'
        OR event_message LIKE '%action reply for notification%'
        -- logarchive_app_focus
        OR event_message LIKE '%/device/app/inFocus%'
        OR event_message LIKE '%Bootstrapping app<%'
        OR event_message LIKE '%Bootstrapping application<%'
        OR event_message LIKE '%killed from app switcher%'
        OR event_message LIKE '%elementWithFocusBundleID changed%'
        OR event_message LIKE '%Icon tapped%'
        OR event_message LIKE '%Initiating launch from icon view%'
        OR event_message LIKE '%Scene lifecycle state did change%'
        -- logarchive_media_playback
        OR (subsystem = 'com.apple.amp.mediaremote' AND (
            event_message LIKE '%AccessoryController%'
            OR event_message LIKE '%ActiveNowPlaying%'
            OR event_message LIKE '%PlaybackState changed%'
            OR event_message LIKE '%isPlaying changed%'
            OR event_message LIKE '%playbackRate changed%'
            OR event_message LIKE '%MRDRRC%'
            OR event_message LIKE '%MediaServerNowPlayingDataSource%'
            OR event_message LIKE '%PlaybackQueueInvalidation%'
            OR event_message LIKE '%AVDiscoverySession%'
            OR event_message LIKE '%SystemEndpoint changed%'))
        -- logarchive_sim_cellular
        OR event_message LIKE '%kCTSIMSupportSIMStatus%'
        OR event_message LIKE '%dataNetwork changed to%'
        OR event_message LIKE '%disabling dataNetwork%'
        -- logarchive_unlock_auth
        OR event_message LIKE '%Screen did unlock%'
        OR event_message LIKE '%Processed authentication request%'
        OR event_message LIKE '%Transition: locked ->%'
        OR event_message LIKE '%apfs is being UN-locked%'
        OR event_message LIKE '%lock button source%'
        -- logarchive_dictation
        OR event_message LIKE '%DictationConnection startDictation%'
        OR event_message LIKE '%Dictation did begin%'
        OR event_message LIKE '%Dictation did end%'
        OR event_message LIKE '%CSAudioRecordTypeDictation%'
        -- logarchive_audio_routes
        OR event_message LIKE '%vaemConfigurePVMSettings%'
        OR event_message LIKE '%vaemVADRouteChangeListener%'
        OR event_message LIKE '%cmsmActivateEndpointFromRouteDescription%'
        OR event_message LIKE '%currently activating endpoint%'
        -- logarchive_battery_state
        OR event_message LIKE '%Battery capacity change posted%'
        OR event_message LIKE '%battery info changed to%'
        -- logarchive_battery_center_sources and logarchive_battery_center_devices
        OR (subsystem = 'com.apple.BatteryCenter'
            AND (event_message LIKE '%Found power source: {%'
                 OR event_message LIKE '%Found device: <BCBatteryDevice:%'))
        -- logarchive_ui_navigation
        OR event_message LIKE '%Control Center launched%'
        OR event_message LIKE '%Control Center Visible%'
        OR event_message LIKE '%Setting visibility of widget%'
        OR event_message LIKE '%Today view overlay%'
        OR event_message LIKE '%user-initiated scroll%'
        -- logarchive_airplane_mode additions (Control Center and Settings/Siri
        -- toggle forms; https://www.ios-unifiedlogs.com/post/ios-unified-logs-wifi-and-airplane-mode)
        OR event_message LIKE '%Toggle AirPlane Mode state%'
        OR event_message LIKE '%Setting airplane mode enabled%'
        -- logarchive_wifi_status additions (per-network MAC randomisation records
        -- and hand-picked network joins; Notari SQL queries post)
        OR event_message LIKE '%WFMacRandomisation%'
        OR event_message LIKE '%manual association%'
        -- logarchive_time_change additions (system time-shift broadcast and
        -- on-device manual clock setting; Notari clock-trust post)
        OR event_message LIKE '%Significant time change%'
        OR event_message LIKE '%TMSetManualTime%'
        OR event_message LIKE '%setting manual time%'
        -- Patterns below were confirmed against iOS 16.5 and 17.1 images where
        -- the corresponding events occurred; grouped by consuming artifact.
        -- logarchive_driving (Engaging Driving, DND driving mode and
        -- ATXModeDrivingFeaturizer are already collected above)
        OR event_message LIKE '%MotionState: Driving%'
        OR event_message LIKE '%PedestrianAfterDriving%'
        -- logarchive_bluetooth_pairing
        OR event_message LIKE '%Device found: CBDevice%'
        OR event_message LIKE '%pairing complete%'
        OR event_message LIKE '%pairing started%'
        OR event_message LIKE '%numeric comparison%'
        OR event_message LIKE '%Running SDP%'
        -- logarchive_emergency_sos
        OR event_message LIKE '%broadcasting SOSStatus%'
        OR event_message LIKE '%flowStartedOnEitherDevice%'
        OR event_message LIKE '%sosTriggeredOnPairedDevice%'
        -- logarchive_power_events
        OR event_message LIKE '%iBoot version%'
        OR event_message LIKE '%Deferring device orientation updates for reason: shutdown%'
        OR event_message LIKE '%locationd shutting down%'
        -- logarchive_airdrop
        OR (subsystem = 'com.apple.sharing' AND category LIKE 'AirDrop%')
        OR (subsystem = 'com.apple.sharing' AND category = 'Daemon'
            AND event_message LIKE 'Everyone mode expired%')
        OR (subsystem = 'com.apple.ShareSheet' AND category = 'ShareSheet')
        OR (process_image_path LIKE '%/sharingd' AND event_message LIKE 'SharingDaemon State%')
        OR (process_image_path LIKE '%/sharingd' AND event_message LIKE 'title: SharingDaemon State%')
        -- logarchive_wifi_status additions (password retrieval, auto-join with
        -- SSID in the clear, link loss, session duration)
        OR event_message LIKE '%Copy password for Network%'
        OR event_message LIKE '%Attempting auto join association%'
        OR event_message LIKE '%Link went down%'
        OR event_message LIKE '%Total connection time%'
        -- logarchive_faceid_presence additions (Touch ID sensor events on home
        -- button devices; home button press form is documented-only)
        OR event_message LIKE '%kAppleBiometricFinger%'
        OR event_message LIKE '%Home Button Was Pressed%'
        -- logarchive_usb_connections addition: the kernel VBUS/CON_DET line the
        -- CarPlay research calls the most consistent connect marker, and whose
        -- 'VBUS) Present: 0' form is the reliable detach signal
        OR event_message LIKE '%USB Power (VBUS) Present%'
        -- logarchive_carplay_session: accessory messages and handshake markers
        OR ((process_image_path = 'CarPlay' OR process_image_path LIKE '%/CarPlay')
            AND event_message LIKE '[#ExternalAccessory] % connectionID %')
        OR event_message LIKE '%Found USB DirectLink%'
        OR event_message LIKE '%session isAuthenticated%'
        OR event_message LIKE '%vehicle ID%'
        OR event_message LIKE '%Persisting widget state%'
        OR event_message LIKE '%WiFiDeviceManagerSetCarPlaySessionState%'
        OR event_message LIKE '%CarPlay session vehicle inform%'
        -- Patterns below were added 2026-10-03 from the cheatsheet cited in the
        -- consuming artifacts' notes, grouped by consuming artifact.
        -- logarchive_unlock_auth: the kernel keybag endpoint. iOS 12.4 writes
        -- 'apfs Data is now UN-locked', later releases 'apfs is now UN-locked'.
        OR event_message LIKE '%is now UN-locked%'
        OR event_message LIKE '%Unlock attempt succeeded%'
        -- logarchive_unlock_auth: every keybag state transition, not only those
        -- leaving 'locked', and the kernel's volume lock and unlock notification.
        OR (subsystem = 'com.apple.chrono' AND category = 'keybag'
            AND event_message LIKE 'Transition:%')
        OR event_message LIKE '%Sending notification for volume%'
        -- logarchive_biometric_match
        OR event_message LIKE '%matchResultHandler: MATCH%'
        OR event_message LIKE '%matchResult:timestamp:%'
        OR event_message LIKE '%has received no-match%'
        OR event_message LIKE '%Base unlock behavior received biometric event%'
        -- logarchive_passcode_field
        OR event_message LIKE '%forSetDelegate:<SBUIPasscodeTextField%'
        OR event_message LIKE '%_teardownExistingDelegate:<SBUIPasscodeTextField%'
        -- logarchive_hardware_buttons
        OR (category = 'Button' AND event_message LIKE '%firstDown:%')
        OR (subsystem = 'com.apple.SpringBoard.buttons'
            AND (event_message LIKE 'press count:%'
                 OR event_message LIKE 'Lock button single press recognized%'
                 OR event_message LIKE 'RECEIVED rawVolume%Press%'
                 OR event_message LIKE 'SOS button gesture: press type=%'))
        -- logarchive_orientation ('Received orientation' is already collected by
        -- the case-insensitive 'Received Orientation' pattern above)
        OR event_message LIKE '%Gesture notification:%'
        OR event_message LIKE '%[TTW] Orientation changed%'
        -- logarchive_system_gestures
        OR event_message LIKE '%system gesture stealing the touches%'
        OR (category LIKE 'SystemGesture%' AND event_message LIKE '%gestureRecognizerShouldBegin%')
        -- logarchive_usb_host
        OR event_message LIKE '%AppleUSBCableType%'
        OR event_message LIKE '%launching clients due to connectType%'
        OR event_message LIKE '%usb_host_connected%'
        OR event_message LIKE '%bump_connection_count%'
        -- logarchive_touch addition (iOS 26)
        OR event_message LIKE '%Touch entered%'
        -- logarchive_app_state
        OR (category LIKE 'TransactionLog%' AND subsystem LIKE '%com.apple.appinstallation%' AND process_image_path LIKE '%/usr/libexec/installd%')
        OR (subsystem LIKE '%com.apple.CommCenter%' AND category LIKE '%ct.server%' AND event_message LIKE 'App state%')
        OR (process_image_path LIKE '%/usr/libexec/installd%' AND event_message LIKE '%Made container live for%')
        -- logarchive_device_id
        OR (subsystem LIKE '%com.apple.networkrelay%' AND process_image_path LIKE '%/usr/libexec/terminusd%' AND event_message LIKE '%Starting terminusd%')
        OR (process_image_path LIKE '%/usr/libexec/sharingd%' AND event_message LIKE '%Device Information:%')
        OR (process_image_path LIKE '%/usr/libexec/securityd%' AND category LIKE '%accountLogState%' AND event_message LIKE '%name:%')
        -- logarchive_wake_source
        OR (subsystem LIKE '%com.apple.SpringBoard%' AND event_message LIKE 'wake source:%')
        -- logarchive_weather
        OR ((category = 'WeatherService' OR category = 'ForecastWeatherWidget') AND event_message LIKE '%About to fetch%')
        OR (category LIKE 'ForecastWeatherWidget' AND event_message LIKE '%Data operation succeeded%')
        OR (category LIKE 'WeatherService' AND (event_message LIKE '%Successfully built%' OR event_message LIKE '%Got response for fetch of%'))
        OR (category LIKE 'WeatherWidget' AND event_message LIKE '%successfully built%')
        -- logarchive_family_hotspot
        OR event_message LIKE '%Family Hotspot State%'
        -- logarchive_urlopens. Collected here as well as filtered in the dependent
        -- artifact, or the rows never reach the table it reads.
        OR event_message LIKE '%UIOpenURLAction%'
        OR event_message LIKE '%openURLContexts%'
        OR event_message LIKE '%no registered handler for URL scheme%'
        -- (statedump markers begin) logarchive_tcc_cache, logarchive_tcc_cache_summary,
        -- logarchive_location_state and logarchive_location_state_summary. A statedump
        -- record has no subsystem or category, and this table does not keep the event
        -- type, so the first line of the message ('title: ...') is the only handle. The
        -- patterns are anchored at the start of the message and must stay collected here
        -- as well as filtered in the dependent artifacts, or the rows never reach the table
        -- they read.
        OR event_message LIKE 'title: TCC Authorization Cache%'
        OR event_message LIKE 'title: CLLocationManagerStateTracker%'
        -- (statedump markers end)
        -- logarchive_charging_state
        OR (process_image_path LIKE '%/powerd' AND event_message LIKE 'handleChargingStateUpdate %')
        -- logarchive_capture_sessions and logarchive_capture_streaming. Collected here as
        -- well as filtered in the dependent artifacts, or the rows never reach the table
        -- they read. The subsystem condition keeps this to the capture daemon's session
        -- and power-log lines: in the iOS 27.0 log read, the same subsystem carried tens of
        -- thousands of torch (FigFlashlightLocal) and device-vendor lines that no marker below
        -- matches. The
        -- ClientStartedSession state lines are collected whole; the dependent artifact
        -- lists only those with a start or a stolen flag set.
        OR (subsystem = 'com.apple.cameracapture'
            AND (event_message LIKE '%FigCaptureSessionCreate:%'
                 OR event_message LIKE '%captureSession_StartRunning:%'
                 OR event_message LIKE '%captureSession_StopRunning:%'
                 OR event_message LIKE '%captureSession_transitionToSessionStatus:%'
                 OR event_message LIKE '%captureSession_didStopRunning:%'
                 OR event_message LIKE '%FigCaptureSessionDetachFromClient%'
                 OR event_message LIKE '%-[AVCaptureSession startRunning]%'
                 OR event_message LIKE '%-[AVCaptureSession stopRunning]%'
                 OR event_message LIKE '%ClientStartedSession:%'
                 OR event_message LIKE '%FigCaptureLogCameraStreamingPowerEvent:%'))
        -- logarchive_recording_indicator
        OR (subsystem = 'com.apple.SpringBoard'
            AND (event_message LIKE '%[Recording Indicator] Active camera/microphone activity changed%'
                 OR event_message LIKE '%[Recording Indicator] creating secure indicator layer%'
                 OR event_message LIKE '%[Recording Indicator] updating live rendering assertion%'))
        -- logarchive_app_snapshots
        OR (subsystem LIKE 'com.apple.SplashBoard' AND event_message LIKE '%Snapshot data for%')
        -- logarchive_data_usage
        OR (category LIKE 'analytics' AND event_message LIKE '%Data Usage for%')
        -- logarchive_lockdown_mode
        OR (subsystem LIKE 'com.apple.photos.backend' AND event_message LIKE '%isLockdownMode:%')
        -- logarchive_passkey_store
        OR (subsystem LIKE 'com.apple.mobilesafari' AND event_message LIKE '%passkey keychain records from%')
        -- logarchive_shortcut_actions
        OR (subsystem = 'com.apple.shortcuts' AND category = 'RunningLifecycle' AND event_message LIKE '%actionID=%')
        -- logarchive_app_interaction_deletes. Collected here as well as filtered in the
        -- dependent artifact, or the rows never reach the table it reads.
        OR (subsystem = 'com.apple.corespotlight'
            AND event_message LIKE '%deleteInteractionsWithGroupIdentifiers, protectionClass:%')
        OR (subsystem = 'com.apple.coreduet.interaction'
            AND event_message LIKE 'Deleted % interactions with reason deleteInteractionsWithBundleId:%')
        -- logarchive_vpn_state
        OR (subsystem = 'com.apple.networkextension' AND event_message LIKE '%VPN connectivity state is now%')
        -- Not iLEAPP: lab brief F-198 (ffs-notes research/FFS_EXPLORER_UNIFIED_LOG_BRIEF.md,
        -- 18 Dec 2026, live stream of an iOS 18.4 iPhone 12). Only the lines also found in
        -- logs a phone saved to disk are added (owner, 2026-12-19: the rest wait for a live
        -- dump and a full file system dump of the same tests). Counts are records on the
        -- iOS 16.5 CTF23 FFS / the Josh Hickman iOS 17.3 sysdiagnose, none kept before.
        -- Screen locked and woken, with what did it (IdleTimer, LockButton, LiftToWake,
        -- Touch, Notification, ...): 59 / 12 locks, 70 / 14 wakes. The UI lock, not the
        -- passcode: the passcode state is the 'passcodeLocked' line already collected.
        OR (subsystem = 'com.apple.SpringBoard'
            AND (event_message LIKE 'lockUIFromSource:%' OR event_message LIKE 'unlockUIFromSource:%'))
        OR event_message LIKE 'UI lock state changed: isUILocked=%'
        -- Face ID failure sound (Pearl is Face ID): 6 / 0 records (3 failures on CTF23);
        -- the lab tied SSID 1162 PearlFailure to a failed Face ID before a passcode.
        OR event_message LIKE '%systemSoundCategory = PearlFailure%'
        -- Photos preparing items to share: one line per asset with its Primary Filename,
        -- and the count prepared (3 / 0 records; lab T8: the names of the shared files).
        OR (subsystem = 'com.apple.photos.ui'
            AND (event_message LIKE '%Preparing asset%Primary Filename%'
                 OR event_message LIKE '%Begin preparing % assets for activity%'
                 OR event_message LIKE '%PUActivityItemSourceController succeeded%prepared %items%'))
        -- Home screen shown again (39 / 3 records); the lab saw it after leaving the
        -- app switcher. A record only: what led to it is not in this line.
        OR (subsystem = 'com.apple.SpringBoard' AND event_message = 'Restoring home screen')
    )
