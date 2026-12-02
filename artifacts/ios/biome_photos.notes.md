# Photos — Biome Activity

This report reads written local SEGB records from `Photos.Delete`, `Photos.Share` and `Photos.Engagement` in mobile and system Biome stores. It uses FFS Explorer's shared CCL SEGB reader and the same Photos protobuf field definitions as the SEGB viewer.

| Field | Source and interpretation |
|---|---|
| SEGB Timestamp | The record timestamp from the SEGB reader. The event represented by this timestamp for `Photos.Delete` remains unverified. |
| Asset Identifier, Subset, Type Code | Protobuf fields 1, 2 and 3. Subset is displayed for Share. Type labels depend on the stream and the numeric value is retained. |
| Library State, Filename, Moved to Trash | The acquired `Photos.sqlite` and its sidecars, joined by asset identifier. These fields describe the database at acquisition. If the database or the identifier is unavailable, the state is blank. |
| Source Path, Archive Entry, Offset | The segment location and offset reported by the SEGB reader. Source Path links to the File Browser when that part of the archive has a visible path. |

Use **Photos — Deletion History** for the permanent-delete transaction. A missing asset row can be consistent with a purge. Confirm the purge with transaction evidence or a corroborating log. This Biome report excludes tombstone folders, remote segments and SEGB entries marked deleted. Segment retention and acquisition scope affect coverage.

## Sources and validation

- iLEAPP's Biome Photos parser provides the field mapping and type labels. Its source attributes these to the BiomeLibrary framework and describes the limitations of its sample coverage. FFS Explorer uses the CCL reader already bundled in the app, with SEGB v2 trailer handling informed by the pinned iLEAPP copy. [iLEAPP Biome Photos source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/artifacts/biomePhotos.py) · [iLEAPP SEGB v2 source](https://github.com/abrignoni/iLEAPP/blob/71d0b4656fc300d4b0c870a91122aae1e6c7a474/scripts/ccl_segb/ccl_segb2.py)
- The iOS 27.2 watched simulator run found a `Photos.Engagement` record for UUID `FA6707BA-893B-4770-88C9-205D95E2A62D` at offset 128 and `21:45:09.136776 UTC`. The report decoded type `High (3)`. Its observed library state changed from Trashed to Not in Photos.sqlite after purge, while the SEGB record survived. The photo was opened during the trash step. No `Photos.Delete` records appeared in the four watched snapshots.
- MSAB's study supplies the complementary SQLite persistent-history method. The simulator's `assetsd` logs and SQLite transactions establish when the trash and purge occurred. [MSAB study, pp. 16–21](https://www.msab.com/wp-content/uploads/2026/10/MSAB_BLOG_Traces_for_deleted_photo_video_Apple_pdf.pdf#page=16) · [Photos Deletion History notes](photos_deletion_history.notes.md)

Lab output is under `~/.gtlab/ios/photos-gtd-1202.TuQ3Y0/watched-run/`. The artifact runner output is `ffs-explorer-biome-photos-results.json`. The runner used temporary copies with paths normalized to the supported Cellebrite layout and preserved the capture bytes.
