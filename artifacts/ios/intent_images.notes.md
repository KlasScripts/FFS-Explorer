# Intents — Image Provenance

The report inventories recognizable images in `mobile/Library/Intents/Images/`, including its subdirectories. It records the archive path, file size, format, dimensions and SHA-256. Each matching CoreDuet row is shown separately. Images with no matching reference in the acquired database still appear.

| Reference | What it supports |
|---|---|
| `interactionC.db → ZCONTACTS.ZDISPLAYIMAGEURL` | The contact row references this cache filename as a display image. |
| `interactionC.db → ZINTERACTIONS.ZCONTENTURL` | The interaction row references this cache filename. Its recorded app bundle ID, times and direction help establish context. |
| Incoming or outgoing interaction | CoreDuet direction values 0 and 1 follow the APOLLO InteractionC mapping. Other values remain raw. This is the direction of the interaction. Whether the image itself was sent or received requires corroboration. |

The match is the complete `proxyIdentifier` filename from an `intents-remote-image-proxy:` URL. A reference is flagged as ambiguous when multiple recognized cache files share that leaf name. The report reads the acquired current database state with available SQLite sidecars. A missing match leaves provenance undetermined. To establish that the image itself was sent or received, look for a matching attachment in the app's message records, supported by message direction and delivery evidence where available.

## Sources and verification

- Apple documents sender avatars and group images as inputs to communication intent donations. A cache file can therefore be referenced without being the attachment to a message. [Apple communication notifications](https://developer.apple.com/documentation/usernotifications/implementing-communication-notifications) · [Apple share suggestions](https://developer.apple.com/documentation/foundation/supporting-suggestions-in-your-app-s-share-extension)
- iLEAPP InteractionC exposes interaction dates, bundle ID, direction and content URL. Biome Intents provides app and intent context when those records survive. APOLLO provides the database direction mapping. [iLEAPP InteractionC](https://github.com/abrignoni/iLEAPP/blob/0b8125f79f111bd779eb313b2e8be5aa46443023/scripts/artifacts/interactionCcontacts.py) · [iLEAPP Biome Intents](https://github.com/abrignoni/iLEAPP/blob/bf9d9bf17a6e3a90a490952ed2e54ee4f8132d2d/scripts/artifacts/biomeIntents.py) · [APOLLO](https://github.com/mac4n6/APOLLO/blob/master/modules/interaction_contact_interactions.txt)
- On the Joshua Hickman iOS 17 Cellebrite extraction, the report inventoried 76 images and linked 13 distinct images to 98 reference rows. One PNG had both a contact display-image reference and multiple outgoing interaction references with LINE's bundle ID `jp.naver.line`. No Intents image had a byte-identical match among the acquired SMS attachment files. This comparison was limited to exact bytes and the SMS attachment store.
- On the iOS 27.2 simulator, both the synthetic incoming intent control and the donation carrying a 150 × 150 PNG reported success. Neither produced an observed file in the target folder.
- On the same simulator, selecting the synthetic photo in the Messages picker showed one selected item and a compose field labelled “Add comment or Send”. No message was sent. The watched selection produced no events under `Library/Intents/Images/` and no files there in the post-selection inventory. This tests draft selection on that simulator. Physical-device and actual send or receive behavior remains unverified.

## Follow-up cache creation tests

The iOS 27.2 simulator wrote a 150 × 150 PNG into this exact folder during sender-avatar notification preparation. The test prepared notification content locally and sent no message. A second run with the same synthetic sender image as a control produced these results:

| Action | New cached PNG |
|---|---|
| Donate the incoming sender intent with the image, without preparing notification content | None observed |
| Donate a supported outgoing group intent with an image set on `speakableGroupName` | Yes, blue test PNG |
| Donate the incoming sender intent and prepare notification content using `updating(from:)` | Yes, purple test PNG |
| Open the Photos share sheet for a synthetic JPEG in the first run | None observed during that action |

The filesystem event times and marker pixels tied the PNGs to their test actions. The first attempt at the outgoing group donation was rejected because the test app lacked the intent declaration. The declared-app retry succeeded.

The **Filename SHA256 Prefix Match** field compares the UUID-shaped filename stem with the first 16 bytes of the cached file's SHA-256. All three generated cache PNGs matched. In the physical iOS 17 reference extraction, 71 of 72 UUID-named images matched and four images used other names. The field documents a property of the cached bytes. It does not link the bytes to an original photo, an app by itself, a sent message, or a deletion.

The follow-up compared the 76 reference cache images with 20 decodable iOS Messages attachment images using orientation normalization, resizing and a center-crop comparison. That screen established no attachment link. It covers the available SMS attachment bytes and the transformations tested. A deleted or otherwise absent attachment cannot be evaluated from this comparison.

Lab data is under `~/.gtlab/ios/intent-image-followup.RCAf5L/`. It includes the action logs, filesystem event records, synthetic PNGs, attachment comparison and report validation.
