# Photos deletion in FFS Explorer

## Which report to use

| Report | Evidence | How to read it |
|---|---|---|
| Photos Metadata | Current `Photos.sqlite` rows, including committed WAL state | A photo in Recently Deleted still has a live `ZASSET` row. Check `ZTRASHEDSTATE` and `ZTRASHEDDATE`. |
| Photos — Deleted & Changed Assets | Earlier versions of `ZASSET` rows recovered from SQLite storage | Changed means the current row still exists. Deleted means the recovered row is absent from current state. Several rows can represent the same asset at different times. |
| Photos — Deletion History | Asset delete events in `ACHANGE` joined to `ATRANSACTION` and transaction context from `ATRANSACTIONSTRING` where available | Deletion Recorded is the transaction time. Moved to Trash and Deletion Reason are decoded from recognized tombstone layouts. Asset Row Inserted is a database insert time when an unambiguous earlier insert survives. Match by UUID where available because row IDs can be reused. |

Keep `Photos.sqlite` with its available `-wal` and `-shm` sidecars from the same capture. Use the Deleted & Changed Additional Attributes and Extended Attributes reports for companion recovered records. A filename or UUID recovered from SQLite does not establish that the photo bytes can be recovered.

## Where the report information came from

- **MSAB** documents the persistent-history approach. Its experiment identifies a deletion in `ACHANGE` after the live asset row disappears, links it to the transaction, and shows how tombstones and WAL history can retain identifying metadata. The study is the external reference for the technique. Exact field placement is verified against the acquisition under examination. [MSAB study, pp. 16–21](https://www.msab.com/wp-content/uploads/2026/10/MSAB_BLOG_Traces_for_deleted_photo_video_Apple_pdf.pdf#page=16)
- **Legacy FFS Explorer validation** uses the Josh Hickman iOS 17 image for the layout with matching UUIDs in slots 0 and 5, trash flag in slot 1, reason in slot 2, and trash time in slot 3. [iOS 17 evidence fixture](../../test_data/josh_hickman_ios17/README.md)
- **iLEAPP** independently documents Biome Photos Delete, Share and Engagement. The pinned Photos parser reads written records in local SEGB v1/v2 segments and can compare their identifiers with `ZASSET.ZUUID`. It excludes tombstone directories and entries marked deleted. Its notes leave the meaning of the Photos Delete SEGB timestamp unresolved. The FFS Explorer Deletion History report reads SQLite. The watched experiment used iLEAPP's vendored CCL SEGB reader to examine the companion Biome evidence. [iLEAPP v2026.5.0](https://github.com/abrignoni/iLEAPP/releases/tag/v2026.5.0) · [Pinned Biome Photos source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/biomePhotos.py)
- **iOS 27.2 Simulator** established the new tombstone mapping. In both purges, slots 0, 1, 3 and 5 held NULL, `0`, `3` and `1` respectively. With that pattern, slot 6 matched the known asset UUID, slot 4 matched the previous live `ZTRASHEDDATE`, and slot 2 held the daemon's reason string. The report preserves all raw slots. The reason mentions a Settings storage tip even though both confirmed purges were performed in Photos → Recently Deleted. Use the transaction context and observed action when describing the UI route.

## Ground truth and report results

Both tests used iPhone 18 Pro Simulator `6EF1EBCB-3F59-4E59-B4A1-9745CCC1DB82` on 2026-12-02. Each run captured baseline, added, Recently Deleted and purged states. A byte-identical synthetic JPEG was imported for each run. Photos kept its original and thumbnail through Recently Deleted, then removed both with the live asset row on purge. All six baseline asset identities and original-file hashes matched after each purge.

| Run | Asset and event identity | Trash time (UTC) | Purge transaction (UTC) |
|---|---|---|---|
| Original | `IMG_0007.JPG`, UUID `6F7E080C-176E-49BD-AE80-482290A99ECA`, asset row 7, change 453, transaction 101 | 20:53:57.541726 | 21:16:36.419542 |
| Watched | `IMG_0008.JPG`, UUID `FA6707BA-893B-4770-88C9-205D95E2A62D`, asset row 8, change 488, transaction 113 | 21:45:09.158913 | 21:48:40.525834 |

The FFS Explorer artifact runner was run across all eight snapshots using temporary copies with paths normalized to the supported Cellebrite layout. Capture bytes were preserved. Both test assets appear in Photos Metadata when added and while trashed. Deleted & Changed Assets reports earlier versions as Changed at the trash stage and as Deleted after purge. Deletion History returns one matching purge event per test asset with UUID, trash time and reason after the layout update. Earlier history from the first run also appears in the second run's baseline. The original SQLite and WAL retained identifier bytes after purge. No media recovery was verified.

## Biome and other system artifacts

The native host FSEvents watcher covered the simulator's full `data` directory. Snapshots included `data/Library/Biome` and `data/private/var/db/biome`. The mobile restricted streams correspond to `mobile/Library/Biome/streams/restricted/` in the extraction layout.

- `Photos.Engagement` added a written SEGB record for the watched asset at `21:45:09.136776 UTC`, offset 128, type `High (3)`. It survived the purge. The UI also opened the photo during that step, so this is engagement evidence tied to the UUID.
- `Photos.Delete` had no files in the four snapshots and no matching watcher events. This is a result for this simulator run. Physical-device behavior remains unverified.
- `assetsd` independently logged the watched asset being trashed at `21:45:09.159 UTC` and its purge at `21:48:40.510 UTC`, with the exact UUID and DCIM path at purge. Nearby changes to the Biome installed-app store, preferences and trace files establish timing overlap. Their attribution remains unverified.

**Photos — Biome Activity** now uses FFS Explorer's shared CCL SEGB reader and correlates local Photos stream records with the acquired SQLite library. On the watched snapshots it reported the same engagement record as the independent examination. Its library state was Trashed before purge and Not in Photos.sqlite afterward. The shared SEGB v2 reader also handles unused trailer slots, repeated end offsets and stale offsets. [Biome Activity report notes](biome_photos.notes.md)

Lab evidence is under `~/.gtlab/ios/photos-gtd-1202.TuQ3Y0/`. Key files are `ffs-explorer-photos-artifact-results.json`, `photos-deletion-unified-log.txt`, and the watched run's `biome-findings.json`, `unified-asset.log`, `action-window-paths.json` and snapshot manifests.
