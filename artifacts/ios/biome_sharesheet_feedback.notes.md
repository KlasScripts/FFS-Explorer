# Share Sheet — Feedback

This report reads written local SEGB records from the Biome stream
`ShareSheet.Feedback` (`Biome/streams/*/ShareSheet.Feedback/local/`). Each
row is one share-sheet feedback event: which app opened the sheet, which
share activity or extension was involved, how the sheet was engaged, and
what was attached when that was recorded.

| Field | What it shows |
|---|---|
| SEGB Timestamp | Record time from the SEGB reader (UTC). |
| Source Bundle ID | App that presented the share sheet (`sourceBundleID`, field 15). |
| Target Bundle ID | Chosen activity or extension (`targetBundleID`, field 2). On tested images this often holds a UIKit activity id (copy to pasteboard, save to Camera Roll, and similar). |
| Transport Bundle ID | Transport for the share (`transportBundleID`, field 16). On tested images this usually matches Target Bundle ID. |
| Supported Bundle IDs | Candidate activities offered on the sheet (`supportedBundleIDs`, field 11). Whether each listed bundle was installed is not established. |
| Engagement Type | Named value from field 20 when it is one of: Unknown (0), EngagementWithSuggestion (1), EngagementWithNonSuggestion (2), Abandonment (3), SPICall (4). Names come from `BMShareSheetFeedback` in BiomeLibrary.framework (macOS 27.2.1). |
| Engagement Type (raw) | The integer from field 20. Kept when the value is outside the named list (seen on some images). |
| Index Selected | Field 21 as a signed 32-bit integer. Often `-1` on tested images; the meaning of `-1` is not established. |
| Visible Suggestions | Field 17 (`numberOfVisibleSuggestions`), a double. On tested images it was fractional when set. |
| Reason Type / Reason | Fields 13 and 14 when present (uncommon on tested images). |
| Location UUIDs | Field 5 when present. |
| Extension Context UUID | Field 3. On tested images a short hex string, not a standard UUID. |
| Attachment Count / UTIs / URLs / Photo IDs | Field 4 is an NSKeyedArchiver archive of `_PSAttachment` objects. The report counts them and lists non-empty `UTI`, `contentURL`, and `photoLocalIdentifier` values. |
| Matched Filenames | When Photos.sqlite is available, `photoLocalIdentifier` values that equal a `ZASSET.ZUUID` are joined to the library filename. A match is string equality only; it does not by itself prove the share sent that file. |

## What this is not

- It is **not** proof that a listed attachment was delivered or accepted.
- It is **not** the same as Photos — Biome Activity (`Photos.Share` / `Photos.Engagement`) or the AirDrop Unified Log report. Those are separate streams and sources.
- Tombstone folders and SEGB entries marked deleted are omitted.

## Open review

- **Photo UUIDs in the attachments bplist:** are `photoLocalIdentifier` values only assets the user had selected for that share, or can they also include images that were merely shown as selectable options when the share was started? Field naming (`_PSAttachment`) points to session attachments, but that distinction is unproven. Controlled checks to run: share one photo; multi-select several; open the sheet then abandon; leave photos visible without selecting. Until then, do not word a UUID as “chosen to send” or as “only offered.” Tracked as **I-43** in ffs-notes.

## Sources

Field names and engagement labels follow iLEAPP’s Biome Share Sheet Feedback
artifact, which attributes them to `BMShareSheetFeedback` in
BiomeLibrary.framework. [iLEAPP source](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/biomeShareSheetFeedback.py)
