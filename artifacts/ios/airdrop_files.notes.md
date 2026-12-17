# AirDrop

This report shows evidence from the iOS Photos library, Biome and Unified Logs. Each row carries its own source and trace or file link. Log events and file evidence are displayed together as separate observations. An inbound row shows that Photos attributed an import to AirDrop's sharing daemon. An outbound row ties a specific Photos asset to an AirDrop share record. Transfer completion for an outbound item requires separate evidence.

The Unified Log rows come from the case database populated by **Unified Logs — Selected Records**. When the capture includes logs, selecting AirDrop also selects that parent report. The decoder processes the capture once for both reports. Re-run AirDrop in an older case to replace the standalone AirDrop log view with the combined report. Earlier saved results remain in the case database.

The default columns are **Timestamp**, **Source**, **Kind**, **Message**, and **Rule Labels**. Kind keeps a file, a share record, a transfer marker, and a discoverability or scan row apart from each other. The timestamp is the Photos added time, Biome event time, or Unified Log event time, depending on the row. A Photos added time records the import into the library. A Biome share record identifies the asset and share action, with delivery requiring separate evidence. An OutgoingTemp row has no time: the copy's zip time is not a send time.

Right-click a timestamped row to see **selected Unified Log records** within one minute before and after it. For a log row, the view also selects the original record when it is available. Nearby records establish timing context. Connecting a record to the same file or transfer requires corroborating evidence.

## iPhone 12, iOS 18.4 (8 Dec 2026)

Checked that day on an iPhone 12 running iOS 18.4 (build 22E240), extracted 8 Dec 2026. The points below are that phone on that version. They are not stated for every iOS, or for every iOS 18.4 device. The report matches these lines by their wording, with no OS version check, so a different version that logs the same words gets the same label. Joshua Hickman's image is a separate check, in [Physical iPhone ground truth](#physical-iphone-ground-truth).

- No log line said a transfer was accepted or declined: the phrases "was accepted" and "was declined" are absent, and no row is **Transfer accepted** or **Transfer declined**. Those labels stay for wording this image did not use. The word accepted does appear, in two other lines, and neither is shown as acceptance:
  - `Validation record data is accepted for <private>`: 65 lines, 12:44 to 13:13 UTC, while this phone was receiving. A validation record being accepted is not the user accepting a transfer. The report does not list these lines.
  - `Ask open/move END - accepted {destination: <private>}`: 6 lines, labelled **Open/move prompt ended**, Kind **Context**. Each matching `Ask open/move START` was logged 0.5 to 1.5 s after that item's Photos import (for example the import at 12:48:25.4 UTC, START at 12:48:26.9), so the item was already saved when the prompt began. One END came 7 s after its START (12:52:45). The other five came within 15 ms of each other at 13:07:30, for asks started between 12:48 and 13:04. Seven other asks have a START and no END. This line describes where a received item goes, not whether the transfer was accepted or delivered.
- **Upload finished** is the line `Finished sending UPLOAD`. **Send ended** is the line `Send StateMachine END`. This phone logged both for one send: `Finished sending UPLOAD` at 12:31:55.779 UTC, then `Send StateMachine END` at 12:31:55.820. Other sends logged END with no upload line before it. So:
  - **Upload finished** shows the sender logged that its upload completed. It does not show that the recipient saved a particular file.
  - **Send ended** shows the send state machine stopped. On its own it does not show a decline, a cancellation, a failure, or that nothing was sent; a Mac send on 6 Dec 2026 also logged END after its upload had finished. Read the two lines together.
- 22,704 of the 72,548 selected log lines are dated 1970-01-01, logged before the phone's clock was set; they include sends, uploads and ENDs. Their times are not real times and cannot be ordered against the dated lines.
- Peer names and file names in the log were `<private>`. Peer Device Name stayed empty, and the log did not name the file.
- Discoverability changes, Everyone-mode expiry, and scan-started rows stay. Their Kind is **Discoverability**, not File and not Transfer. On this phone a transfer between people who already knew each other still completed after Everyone mode had expired, with no change at that moment to who could see the phone. A discoverability or scan row is not the file and not the transfer.
- Photos imports stay. A modern `Photos.Share` record with AirDrop type 5 stays, and its message says it is the same share record **Photos — Biome Activity** can list, not a second event. This phone's outbound names were in the older `_DKEvent.Photos.Share.Airdrop` stream. Its modern `Photos.Share` segments held type 1 only, so the type-5 filter kept nothing from them.
- `PhotoData/OutgoingTemp` held copies prepared to send: IMG_7862.JPG and IMG_7863.JPG twice each, IMG_7864.MOV twice, and IMG_7866.MOV once. The report lists a file in that folder when one is present. The zip time on these copies was the empty DOS date, so the row has no time. The row is the file on disk, not proof it was delivered.
- A separate review parse on 17 Dec 2026 reproduced the 28 Photos imports from `com.apple.sharingd`, the 3 Biome share records and the 7 OutgoingTemp copies.
- A file, a share record, a transfer marker, and a discoverability or scan row are separate rows. The report never ties a file to a transfer, or a transfer to a peer, by nearness in time alone.

### The test spreadsheet

The actions were written down by hand during the test, so its times are approximate and some entries are wrong. Kept as found, and the report is not changed to match it:

- IMG_4746 is recorded as "Decline on device" at 12:47, but Photos imported it at 12:47:04 UTC as IMG_7868.HEIC (original name IMG_4746.HEIC).
- The 12:31:50 send of IMG_7863 logged `Finished sending UPLOAD` at 12:31:55. The ground-truth write-up puts the decline written at 12:33:55 with a separate interaction.
- The device and iOS columns are inconsistent: rows for the iPhone 12 give 27.2.1, and rows for the other phone give 18.4.

## Sources

| Source | What the report shows |
|---|---|
| `mobile/Media/PhotoData/Photos.sqlite` and its available sidecars | Inbound photo and video imports whose additional attributes name `com.apple.sharingd`. Shows the original filename, on-device filename, Photos added time and the file when present in the extraction. |
| `mobile/Media/PhotoData/OutgoingTemp/` | A file left in that folder, Kind **File**. Not a delivery record, and not given the zip time as a send time. An empty folder adds no row. |
| `Biome/streams/restricted/_DKEvent.Photos.Share.Airdrop/local/` | Older outbound Photos share events. Uses the nested `_DKPhotosMetadataKey.identifier` value to look up the asset. |
| `Biome/streams/restricted/Photos.Share/local/` | Outbound Photos share events with AirDrop type code 5 and an asset UUID. The report uses FFS Explorer's shared SEGB and schema support. The message says this is the same record Photos — Biome Activity can show, not a second event. |
| Unified Log trace files or sysdiagnose | AirDrop, Share Sheet and sharing daemon event rows. Initiation, server transaction completion and opening a received item are separate markers. A status-0 server transaction does not establish delivery of a particular file. |

Mobile and system Biome locations are searched. A missing filename can occur when the asset is no longer in the acquired library. The report preserves the available UUID and segment location. The file-level sources cover Photos media. Unified Logs supply additional activity and context, which can include transfers outside Photos.

iLEAPP's AirDrop ID module reads `AirDropID` and `DiscoverableMode` from `com.apple.sharingd.plist`. Its Unified Logs AirDrop module filters AirDrop, Share Sheet and sharing daemon events, including send, receive, accept, decline, cancellation and state changes. It emits evidence rows rather than reconstructing a completed per-file ledger. Its Biome Photos module supplies the newer Share field and type mapping used here. [AirDrop ID source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/airdropId.py) · [Unified Logs source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/logarchive.py) · [Biome Photos source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/biomePhotos.py)

## Unified Log event labels

When a scoped transfer record explicitly names the remote device, its Message shows the sender or receiver name as logged. The **All** view includes the peer role, the original name field and the AirDrop ID when an unambiguous value occurs in the same record. Discovery names, redacted values and names inferred from nearby timestamps do not populate those fields. A logged device name is changeable and does not establish the owner's identity. The outbound field was demonstrated on a published Mac capture. The inbound field extraction is tested with fixtures, with additional physical iOS validation still needed. [Jamf outbound example](https://www.jamf.com/blog/stop-potential-airdrop-transfer-data-leaks-with-jamf-protect/) · [mac4n6 inbound example](https://www.mac4n6.com/blog/2018/12/3/airdrop-analysis-of-the-udp-unsolicited-dick-pic)

Scanning-mode rows are discovery context. They are visible on the Timeline and in the selected Unified Log context, and are hidden from the AirDrop table. Explicit discoverability changes and expiry remain visible in the AirDrop table. A scoped scanning-mode row shows the mode as written, including unfamiliar numerical values. A scan or mode change alone establishes neither a send nor a receive.

Scoped discoverability records show the new setting as logged. Apple documents the ten-minute Everyone setting on iOS 16.2 and later. The report uses the mode written in the evidence and does not fill in an unobserved change or duration. Milestones such as acceptance, upload, cancellation and failure describe what the corresponding log record reports. The original text is available in **Raw Message** under **All** columns and via the Unified Log context action. [Apple AirDrop guide](https://support.apple.com/en-gb/119857) · [iLEAPP AirDrop predicates at commit 2491ac3](https://github.com/abrignoni/iLEAPP/blob/2491ac3ac2df5fa7b8af709a0151394be9718d99/scripts/artifacts/logarchive.py#L2806-L2932)

The report applies independent rules from `native/unified_log/rules/airdrop.json`. The legacy iLEAPP text rules preserve the existing activity rows. The lifecycle rules add a Stage where a record supplies a supported marker. Filter the Event Stages column to focus the review.

- **Initiated** covers the sender's start message or the receiver's new incoming-transfer message. [Jamf send-initiation example](https://www.jamf.com/blog/stop-potential-airdrop-transfer-data-leaks-with-jamf-protect/) · [iOS AirDrop log examples](https://www.mac4n6.com/blog/2020/6/5/analysis-of-apple-unified-logs-quarantine-edition-entry-11-airdropping-some-knowledge)
- **Completed** identifies a sharing daemon AirDrop server transaction that logged end status 0. The documented example is from the receiving Mac for an iPhone-to-Mac transfer. The marker describes the transaction. Establish file-level completion with file or transfer evidence on the receiving device. [Published transaction example](https://smarterforensics.com/wp-content/uploads/2014/06/The-Cider-Press-DFIR_Summit2017.pdf#page=15)
- **Received item opened** identifies the AirDrop opening-URLs message. It is shown separately from transaction completion. [Receiver-side examples](https://www.mac4n6.com/blog/2020/6/5/analysis-of-apple-unified-logs-quarantine-edition-entry-11-airdropping-some-knowledge)

Each rule evaluates the original record independently. An initiation record is unnecessary for a completion marker to appear. Multiple matches on the same record produce one row with all matched labels. Source references remain on the row. The report does not link separate log records into a transfer.

## Physical iPhone ground truth

Joshua Hickman's iOS 17 procedure records four photos sent and one received on January 23, 2024, followed by additional AirDrop actions. FFS Explorer ran this report against the original Cellebrite archive and produced two file rows. [Hickman procedure, pp. 119–120](https://thebinaryhick.blog/wp-content/uploads/2024/08/iOS17-ImageCreation.pdf#page=119)

- **Inbound:** `IMG_2577.JPG` was saved in Photos as `IMG_0126.JPG`. The added time was `2024-01-23 14:34:10.103340 UTC`, matching the documented 09:34 local receive.
- **Outbound:** The legacy Biome record at offset 88 and `2024-01-24 13:50:45.117035 UTC` linked by UUID to `IMG_0124.PNG`. The procedure does not list a matching transfer at that minute. The row therefore establishes the asset link to an AirDrop share record, with its outcome and exact correspondence to a documented send unverified.

The included August 2 sysdiagnose's AirDrop-category `sharingd` results span July 28 through August 2. They do not cover the January photo transfers. Discovery and settings events should remain outside the file list. Their Kind is **Discoverability** or **Context**, not File.

Checked again with the iOS 18.4 notes. The sharingd import is still only `IMG_2577.JPG` saved as `IMG_0126.JPG`, added `2024-01-23 14:34:10.103340 UTC`. `PhotoData/OutgoingTemp` is an empty folder on this image, so the report adds no file from it, and the documented January sends are not recovered from that folder. The legacy share message is unchanged (offset 88, `2024-01-24 13:50:45.117035 UTC`, `IMG_0124.PNG`), and it does not claim the share was delivered or that it is the Photos — Biome Activity record: this image has no modern `Photos.Share` stream.

**OS version:** the image was acquired on iOS 17.3, but the January activity happened before that. Hickman's procedure (iOS17-ImageCreation.pdf, pp. 119–120) lists the 23 and 24 January AirDrops, then "Started upgrade to iOS 17.3" on 25 January. The acquisition version is not the version that was running when these records were made. The iOS 18.4 log labels are not applied to this image as if the wording were the same, and the August sysdiagnose decoding was not re-run in this check.

A current iPhone-to-Mac test in both directions with freshly collected logs is needed to validate current transfer identifiers, item names, terminal states and any private fields. A Mac-to-Mac test can validate the macOS side. [Apple AirDrop device requirements](https://support.apple.com/en-ie/guide/mac-help/mh35868/27/mac/27)
