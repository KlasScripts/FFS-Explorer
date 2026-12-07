# Independent review of AirDrop and Unified Logs

Review the merged AirDrop report, its shared Unified Log scan, and the on-demand Timeline window. Compare the results independently on the same captures.

- Read the [merged AirDrop report](artifacts/ios/airdrop_files.py) and its [evidence notes](artifacts/ios/airdrop_files.notes.md). Check how the [shared scan](app/unified_log_case.py), [case storage](app/unified_log_events.py), and [native decoder](native/unified_log/src/main.rs) supply the report and the Timeline.
- Check that all matches from the seven legacy ASCII case-insensitive rules still appear in the merged AirDrop evidence. Compare raw messages, duplicate counts, UTC times and source links. Check the additional lifecycle and discovery interpretations separately. Compare with the intended iLEAPP revision and account for its rule scope and timestamp precision.
- Inspect capture discovery and temporary staging for loose `diagnostics` plus `uuidtext`, a standalone logarchive in an acquisition, and a logarchive within a sysdiagnose. Verify the original evidence stays read-only, temporary files get cleaned up, and source paths lead back to the acquisition. Check the memory and disk cost of staging a large sysdiagnose.
- Check that per-worker reads retain oversize and string context from the whole capture. Verify identical results across 1, 2, 4, and 8 workers on stable snapshots. Verify that missing timesync does not turn raw timestamps into wall-clock values and that an interrupted or failed scan cannot mark an incomplete result as cached.
- Compare indexed and unindexed reads of the same Timeline window. Verify that logs interleave with file and artifact times and that the red boundary rows mark the displayed interval. Verify packaging and operation in the Windows EXE. Measure input staging, decoding and display separately.
- Use the Josh Hickman iOS 17 sysdiagnose, iOS 16.5 Cellebrite capture and iOS 27.2 simulator logs if available. Treat older Photos and Safari SQLite/Biome-only snapshots as separate sources from the simulator's Unified Log capture. Record any unavailable source and distinguish decoder agreement from ground truth for a known AirDrop transfer.

Report findings by severity with file and line references, then list independently verified results and remaining gaps. Keep raw messages, workstation paths and case data out of the review text.

## Historical verification of the standalone report

| Capture | FFS Explorer | iLEAPP | Comparison |
| --- | ---: | ---: | --- |
| Josh Hickman iOS 17 sysdiagnose | 89 | 89 | Exact match |
| iOS 16.5 Cellebrite FFS | 265 | 265 | Exact match |
| iOS 27.2 simulator snapshot | 12 | 12 | One PID differs. The other fields and row multiplicities match. |

The reference used iLEAPP v2026.3.0 with Mandiant's v0.7.0 iterator. The FFS Explorer helper uses the pinned library revision in its Cargo manifest. The iOS 17 FFS ZIP, iOS 18 Magnet FFS ZIP, and synthetic iPhone FFS ZIP had no Unified Log inputs going through this report. The iOS 17 comparison used the separate sysdiagnose.

The x86_64 Windows MSVC target passed `cargo check`. The Mac source GUI freeze check passed at 250 ms on a processed iOS case. Its report step was skipped because that case had no saved report. Check the packaged EXE and the simulator PID discrepancy independently.

## Follow-up on the review

The simulator state dump gives a process catalog key whose catalog entry stores PID 67,161. The older decoder reported the first component of that key, 3,149,197. The newer decoder resolves the catalog entry.

The seven original patterns were validated against iLEAPP v2026.3.0. Current iLEAPP main uses a different AirDrop predicate with subsystem, category, process, and message conditions. Treat migration to the current rule set as an evidence-selection change and verify it separately against the original captures. The merged report carries forward those legacy matches and adds scoped observations. Treat the historical row counts above as a reference for the legacy selection.
