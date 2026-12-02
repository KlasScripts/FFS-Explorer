# AirDrop — File Evidence

This report lists file-level evidence from the iOS Photos library and Biome. An inbound row shows that Photos attributed an import to AirDrop's sharing daemon. An outbound row ties a specific Photos asset to an AirDrop share record. Transfer completion for an outbound item requires separate evidence.

## Sources

| Source | What the report shows |
|---|---|
| `mobile/Media/PhotoData/Photos.sqlite` and its available sidecars | Inbound photo and video imports whose additional attributes name `com.apple.sharingd`. Shows the original filename, on-device filename, Photos added time and the file when present in the extraction. |
| `Biome/streams/restricted/_DKEvent.Photos.Share.Airdrop/local/` | Older outbound Photos share events. Uses the nested `_DKPhotosMetadataKey.identifier` value to look up the asset. |
| `Biome/streams/restricted/Photos.Share/local/` | Outbound Photos share events with AirDrop type code 5 and an asset UUID. The report uses FFS Explorer's shared SEGB and schema support. |

Mobile and system Biome locations are searched. A missing filename can occur when the asset is no longer in the acquired library. The report preserves the available UUID and segment location. It currently covers Photos media. Files sent outside Photos, peer attribution, and transfer outcomes may require Unified Logs or other evidence.

iLEAPP's AirDrop ID module reads `AirDropID` and `DiscoverableMode` from `com.apple.sharingd.plist`. Its Unified Logs AirDrop module filters AirDrop, Share Sheet and sharing daemon events, including send, receive, accept, decline, cancellation and state changes. It emits evidence rows rather than reconstructing a completed per-file ledger. Its Biome Photos module supplies the newer Share field and type mapping used here. [AirDrop ID source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/airdropId.py) · [Unified Logs source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/logarchive.py) · [Biome Photos source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/biomePhotos.py)

## Physical iPhone ground truth

Joshua Hickman's iOS 17 procedure records four photos sent and one received on January 23, 2024, followed by additional AirDrop actions. FFS Explorer ran this report against the original Cellebrite archive and produced two file rows. [Hickman procedure, pp. 119–120](https://thebinaryhick.blog/wp-content/uploads/2024/08/iOS17-ImageCreation.pdf#page=119)

- **Inbound:** `IMG_2577.JPG` was saved in Photos as `IMG_0126.JPG`. The added time was `2024-01-23 14:34:10.103340 UTC`, matching the documented 09:34 local receive.
- **Outbound:** The legacy Biome record at offset 88 and `2024-01-24 13:50:45.117035 UTC` linked by UUID to `IMG_0124.PNG`. The procedure does not list a matching transfer at that minute. The row therefore establishes the asset link to an AirDrop share record, with its outcome and exact correspondence to a documented send unverified.

The included August 2 sysdiagnose's AirDrop-category `sharingd` results span July 28 through August 2. They do not cover the January photo transfers. Discovery and settings events should remain outside the file list. A current iPhone-to-Mac test in both directions with freshly collected logs is needed to validate current transfer identifiers, item names, terminal states and any private fields. A Mac-to-Mac test can validate the macOS side. [Apple AirDrop device requirements](https://support.apple.com/en-ie/guide/mac-help/mh35868/27/mac/27)
