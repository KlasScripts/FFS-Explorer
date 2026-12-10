# AirDrop

This report shows evidence from the iOS Photos library, Biome and Unified Logs. Each row carries its own source and trace or file link. Log events and file evidence are displayed together as separate observations. An inbound row shows that Photos attributed an import to AirDrop's sharing daemon. An outbound row ties a specific Photos asset to an AirDrop share record. Transfer completion for an outbound item requires separate evidence.

The Unified Log rows come from the case database populated by **Unified Logs — Selected Records**. When the capture includes logs, selecting AirDrop also selects that parent report. The decoder processes the capture once for both reports. Re-run AirDrop in an older case to replace the standalone AirDrop log view with the combined report. Earlier saved results remain in the case database.

The default columns are **Timestamp**, **Source**, **Message**, and **Rule Labels**. The timestamp is the Photos added time, Biome event time, or Unified Log event time, depending on the row. A Photos added time records the import into the library. A Biome share record identifies the asset and share action, with delivery requiring separate evidence.

Right-click a timestamped row to see **selected Unified Log records** within one minute before and after it. For a log row, the view also selects the original record when it is available. Nearby records establish timing context. Connecting a record to the same file or transfer requires corroborating evidence.

## Sources

| Source | What the report shows |
|---|---|
| `mobile/Media/PhotoData/Photos.sqlite` and its available sidecars | Inbound photo and video imports whose additional attributes name `com.apple.sharingd`. Shows the original filename, on-device filename, Photos added time and the file when present in the extraction. |
| `Biome/streams/restricted/_DKEvent.Photos.Share.Airdrop/local/` | Older outbound Photos share events. Uses the nested `_DKPhotosMetadataKey.identifier` value to look up the asset. |
| `Biome/streams/restricted/Photos.Share/local/` | Outbound Photos share events with AirDrop type code 5 and an asset UUID. The report uses FFS Explorer's shared SEGB and schema support. |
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

The included August 2 sysdiagnose's AirDrop-category `sharingd` results span July 28 through August 2. They do not cover the January photo transfers. Discovery and settings events should remain outside the file list. A current iPhone-to-Mac test in both directions with freshly collected logs is needed to validate current transfer identifiers, item names, terminal states and any private fields. A Mac-to-Mac test can validate the macOS side. [Apple AirDrop device requirements](https://support.apple.com/en-ie/guide/mac-help/mh35868/27/mac/27)
