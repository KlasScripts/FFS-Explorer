# AirDrop

AirDrop evidence from three places, one row per observation: Photos imports
made by AirDrop, Biome records of Photos shares, and Unified Log records.
Rows are never joined into one "transfer"; read them in time order. The log rows
come from **Unified Logs — Selected Records**, which is selected and run with this report.

Interpreted columns: **Message** (plain-language wording of the record),
**Kind** (Transfer or Background) and **Rule Labels**. The record as logged is in
**Raw Message** (All columns), and right-click ▸ Unified Log context shows the
records around it.

## What could catch you out

| ⚠️ Risk | What it means for you | Section |
|---|---|---|
| "Receiver declined" also means "did not answer" | On the sending phone, a receiver who never answered is logged the same way as one who tapped Decline. | [Transfer outcomes](#transfer-outcomes-ios-184) |
| "Not accepted" is not "declined" | An incoming request that ends unaccepted is a decline only when a separate "Decline tapped" row is there too. | [Transfer outcomes](#transfer-outcomes-ios-184) |
| Outcome rows depend on the iOS version | iOS 18.4 saved them; the iOS 16.5 and 17.3 test images did not. No outcome row on an older phone is not evidence that nothing was sent. | [Transfer outcomes](#transfer-outcomes-ios-184) |
| "AirDrop mode" is this phone's setting | It is this phone's receiving mode at the time (Contacts Only / Everyone), not who the user chose to send to. | [Transfer outcomes](#transfer-outcomes-ios-184) |
| A share record is not a delivery | A Biome share row, or a server transaction with status 0, does not show that a given file arrived. | [Photos and Biome](#photos-and-biome) |
| Device names can be changed | A logged peer name is the name the device had, not its owner. | [Peer names](#peer-names) |

## Kind column

- **Transfer**: what was sent or received and what became of it: started,
  accepted, declined, not accepted, completed or cancelled, size, the Photos
  import of a received file, a Biome share record.
- **Background**: scans, setting changes, state snapshots, Share Sheet
  activity. Kept, and they can still matter (a scan shows AirDrop was open
  even when nothing was sent), but they describe no transfer.

Filter Kind = Transfer to read the transfers. Nothing is hidden by default.

## Transfer outcomes (iOS 18.4)

Lines `sharingd` and `AirDropUI` saved on an iOS 18.4 iPhone, worded as follows:

| Message starts with | Logged line | Meaning | Confidence |
|---|---|---|---|
| Outgoing / Incoming AirDrop transfer started | `SDAirDropSendService` / `SDAirDropReceiveService.transfers ADD` | A transfer began on this phone. | Ground truth |
| Incoming AirDrop accepted on this device | `Ask request END - Accept` | This phone accepted the request. | Ground truth |
| Incoming AirDrop declined on this device (Decline tapped) | `User declined AirDrop` (AirDropUI) | Decline was tapped on this phone. | Ground truth |
| Incoming AirDrop not accepted | `Receive StateMachine PostAccept SKIPPED` | The request ended unaccepted: declined (then a Decline row is next to it), not answered, or another end. | Ground truth for decline; the rest per lab brief |
| Outgoing AirDrop completed · size · transport | `send-finish` metric, result 0 | The send finished; size in bytes as logged. | Ground truth |
| Outgoing AirDrop not accepted: receiver declined or did not answer | `send-finish`, `failureSubType receiverDeclined` | The receiver declined **or never answered**: both were logged so. | Ground truth |
| Outgoing AirDrop cancelled (as logged) | `send-finish`, `failureSubType cancelled` | Logged as cancelled within a second, each time followed by a new send that completed. Not on the test sheet: cause unconfirmed. | Observed only |
| Outgoing / Incoming AirDrop completed (transfer result) · size bucket · AirDrop mode · app | `TransferResult` metric | Direction (`sender` 1/0), success, size bucket, this phone's mode (`discoverabilityLevel` 1 Contacts Only, 2 Everyone) and the sending app (`bundleID`). `fromShareSheet` is not used: the lab found it wrong. | Ground truth (mode per lab brief) |

**Worked example** (iPhone 12, iOS 18.4, 8 Dec 2026, owner's test sheet; log times UTC):
12:31:50 send IMG_7863 → `Outgoing AirDrop completed · 4,195,808 bytes · transport awdl`;
12:39:31 send, declined on the other phone → `not accepted: receiver declined or did not answer`;
12:34:20 send the other phone did **not answer** → the same `receiverDeclined` at 12:35:07;
12:49:30 receive, Decline tapped → `transfer started`, `declined on this device (Decline tapped)`, `not accepted`.

#### ✅ Validation

- **Verified on ground truth:** every send and receive on the owner's sheet for the
  iPhone 12 (iOS 18.4, Cellebrite FFS, 2026-12-08) has the matching outcome rows,
  including both declines on this phone (12:49:35, 12:54:05) and the sent sizes.
- **Not matched:** at 12:46:55 a request ended without a Decline row although the
  sheet notes a decline at 12:47; a second request followed and was accepted at
  12:47:03 (1 MB). The four `cancelled` sends are not on the sheet.
- **Not saved on older iOS:** none of these lines are in the iOS 16.5 CTF23 FFS or
  the Josh Hickman iOS 17.3 sysdiagnose, though CTF23 has AirDrop activity.
- **Not tested:** Boop (`type airdrop-boop`), sends from Files or Notes, lock-screen requests.

## Photos and Biome

| Source | Row |
|---|---|
| `mobile/Media/PhotoData/Photos.sqlite` | A photo or video whose import names `com.apple.sharingd`: received by AirDrop. Original and library file names, added time, the file when in the extraction. |
| Biome `_DKEvent.Photos.Share.Airdrop` (older) and `Photos.Share` (type 5) | A Photos asset shared by AirDrop, by UUID. Not proof the file was delivered. |

#### ✅ Validation

- **Verified on ground truth (Josh Hickman iOS 17, 23 Jan 2024):** the received
  `IMG_2577.JPG` is in Photos as `IMG_0126.JPG`, added 14:34:10 UTC (09:34 local,
  as documented). A Biome share at 2024-01-24 13:50:45 UTC links to `IMG_0124.PNG`;
  no documented send matches that minute, so its outcome is unverified.
- **iPhone 12 (iOS 18.4):** each received file on the sheet has its Photos import row
  next to the incoming outcome rows (IMG_4746, IMG_4968, IMG_4970, 7A49091E…).

## Peer names

A record that names the remote device shows "Sender/Receiver device name: …" in
Message, with the AirDrop ID when the same record holds one. Discovery names,
`<private>` values and names guessed from nearby times are not used.

#### ✅ Validation

- **Published:** outbound name field on a Mac capture (Jamf).
- **Tested with fixtures only:** the inbound name field; needs a physical iOS check.

## Background rows

Scans, discoverability changes (the new value is often `<private>`), Everyone
mode expiry, state snapshots and Share Sheet activity. A scan or mode change on
its own shows neither a send nor a receive. Apple documents Everyone as limited
to ten minutes from iOS 16.2; the report shows only the mode as logged.

## Not in this report

- File names of sent photos from the log (Photos' share lines; owner decision 2026-12-19).
- One combined row per transfer: rows are separate observations.
- Notes, Contacts or other apps' AirDrop actions beyond what `sharingd` logs.

## Sources

- Owner's AirDrop lab: iPhone 12, iOS 18.4, Cellebrite FFS and test sheet, 2026-12-08; lab brief F-198 (ffs-notes `research/FFS_EXPLORER_UNIFIED_LOG_BRIEF.md`).
- [Hickman iOS 17 procedure, pp. 119–120](https://thebinaryhick.blog/wp-content/uploads/2024/08/iOS17-ImageCreation.pdf#page=119)
- iLEAPP: [AirDrop ID](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/airdropId.py) · [Unified Logs](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/logarchive.py) · [Biome Photos](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/biomePhotos.py)
- [Jamf outbound example](https://www.jamf.com/blog/stop-potential-airdrop-transfer-data-leaks-with-jamf-protect/) · [mac4n6 inbound example](https://www.mac4n6.com/blog/2018/12/3/airdrop-analysis-of-the-udp-unsolicited-dick-pic) · [mac4n6 iOS AirDrop logs](https://www.mac4n6.com/blog/2020/6/5/analysis-of-apple-unified-logs-quarantine-edition-entry-11-airdropping-some-knowledge)
- [Apple AirDrop guide](https://support.apple.com/en-gb/119857)
