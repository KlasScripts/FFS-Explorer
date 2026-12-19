# CarPlay

CarPlay evidence from five places, one row per observation, never joined
into "drives". Read the rows in time order. **Kind** says which source a row
comes from: Paired car, Session (Biome), Last connection (locationd),
Connection event (CarKit) or Recent app (CarPlay app).

This report was checked against **one** documented image. Read the risks
before relying on a missing row or on a row's meaning.

## What could catch you out

| ⚠️ Risk | What it means for you |
|---|---|
| History is short | On the checked phone, Biome's live records went back only to May 2024, although the documented drives began in July 2023; CarKit kept exactly 100 events (on both images that had any) and the oldest are dropped. **No row for a date is not evidence that CarPlay was not used.** |
| Deleted Biome records are not shown | The Biome stream's deleted (tombstone) segment is counted in the run log but not decoded: recovering those records is not verified. On the checked phone it held 30 records; they may include the January 2024 drives that the live records lack (not checked). |
| A Recent app time's meaning is not established | On the checked phone 5 of 7 fell within 3 seconds of a CarPlay connect, disconnect or CarKit event, and 2 fell during a drive. It is **not** shown to be when the app was opened or used. |
| CarKit event names and type numbers are as stored | No source names the type numbers. Wi-Fi association events (Basic assoc completed, WPA HS completed, DHCP completed) are also kept in this store; on the checked phone, whose car is USB-only, none of their 24 timed events fell in a documented drive (one came a minute before the undocumented 24 Jan connection). |
| locationd's Other Time is unexplained | The third time in LastVehicleConnection(V2) is shown as stored; its meaning is not established (iLEAPP says the same). |
| A car name is the name the car gave | "NissanConnect" is the head unit's name, not the make or model, and it can be changed. |
| One image of ground truth | CTF23 (iOS 16.5) is read but has no documentation; iOS 18 (CTF25) had no CarPlay use at all. Other iOS versions or wireless CarPlay are not tested. |

## Sources and fields

| Kind | File | Row |
|---|---|---|
| Paired car | `mobile/Library/Preferences/com.apple.carplay.plist` (`pairings`) | One per paired car: name, pairing id, USB / wireless support. No time is stored with a pairing. Not read by iLEAPP. |
| Session | Biome `_DKEvent.Carplay.IsConnected` (written records) | Start and end of a period, and the value as stored: 1 Connected, 0 Not connected. Field meanings from iLEAPP's Biome - Carplay (CoreDuet's `_DKPREvent`: startDate, endDate, creationDate, the value's integerValue). |
| Last connection | `root/Library/Caches/locationd/cache.plist` (`LastVehicleConnectionV2` / `LastVehicleConnection`) | Connected and disconnected times and the car's name ("CarKit …"), mapped as iLEAPP's Last Car Connection maps them; Other Time as stored. |
| Connection event | `mobile/Library/Preferences/com.apple.internal.carkitd.plist` (`CARConnectionTimeEventStoreKey`) | Event name and type number as stored, transport, vehicle details when the event carries them. A stored time equal to the Cocoa reference date (2001-01-01) is a zero: the time is blank and Detail says so. |
| Recent app | `mobile/Library/Preferences/com.apple.CarPlayApp.plist` (`CARRecentAppHistory`) | App bundle id and the stored Unix time. |

Times are UTC (shown in the case's display setting).

#### ✅ Validation

- **Verified on ground truth: Josh Hickman's iOS 17.3 image** (Cellebrite
  FFS; his procedure document, page 91, logs each "Connect to car" and
  "Disconnect from car" in US Eastern time):
  - all 13 documented connects (8, 15 and 21 Jul 2023; 18 Nov 2023; 16 and
    17 Jan 2024; 27 Jul 2024) have a CarKit `CARCarKitTransportEvent`
    within a minute;
  - 12 of the 13 documented disconnects have a lone CarKit
    `EndpointAvailable` within a minute. These are observations: the event
    names are not documented to mean connect or disconnect;
  - 27 Jul 2024: the Biome session (12:13–12:21 local) and the locationd
    last connection (12:13:44–12:21:39) match "12:14 Connect / 12:21
    Disconnect"; the 27 Jul disconnect has no lone `EndpointAvailable`;
  - the paired car is "NissanConnect", USB only, consistent with the
    owner's Nissan Rogue (CarPlay research note, below).
- **Not matched / not documented:** CarKit connections on 11 Aug 2023 and
  24 Jan 2024 have no entry in the document. The January 2024 drives are
  not in Biome's live records.
- **Read, no ground truth:** CTF23 (iOS 16.5): 164 rows, 26 connected
  sessions, 6 paired cars.
- **Control:** iOS 18 CTF25 has the files but no pairing, event or
  connection: 0 rows.
- **Unified Log:** the iOS 17 phone's sysdiagnose log starts on 28 Jul
  2024, after the last documented drive: its 511 CarPlay mentions are
  settings and state (`carPlay: 0`), no sessions. Not a source in this
  report.

## Not in this report

- The Biome stream `CarPlay.Connected`. A research note (iPhone 14 on iOS
  17.5, iPhone 14 Pro on iOS 18.2, iPhone 16 Pro on iOS 18.3.1, connected to
  a Nissan Rogue; "Ridin' With Apple CarPlay 2") found it logs raw
  connected/disconnected flips, often with a redundant "coming from
  disconnected" record just before a real connection, so it duplicates
  `_DKEvent.Carplay.IsConnected`, which gives cleaner session start and end
  times. Not tested here.
- Deleted (tombstone) Biome records (see the risks above).
- What was done in the car (navigation, music, messages): see the apps' own
  reports and the Timeline around a session.

## Sources

- Josh Hickman, *iOS 17 Image Creation* (procedure document with the test image), p. 91.
- Josh Hickman, [Ridin' With Apple CarPlay (2019)](https://thebinaryhick.blog/2019/05/08/ridin-with-apple-carplay/).
- iLEAPP: [Biome - Carplay](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/biomeCarplayisconnected.py) · [Last Car Connection](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/carCD.py) · [CarKit Connection Events](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/carkitConnectionEvents.py) · [CarPlay Recent App History](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/recentApphistory.py)
