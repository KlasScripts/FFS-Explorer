# Independent review request for the Unified Log AirDrop report

Review the AirDrop Unified Logs change in FFS Explorer. Check source and run the report independently of the implementation transcript.

- Read the thin report in `artifacts/ios/airdrop_unified_logs.py`, the shared case and SQLite code in `app/unified_log_case.py` and `app/unified_log_events.py`, and the threaded Mandiant visitor in `native/unified_log/src/main.rs`. Check that the report stays declarative and delegates the scan and storage.
- Compare the seven ASCII case-insensitive rules with iLEAPP's `logarchive_airdrop` implementation. Compare row multisets with iLEAPP on the same captures, including the full message, duplicate counts and UTC times. Account for source path layout and iLEAPP's timestamp precision when comparing. AirDrop messages and state snapshots should remain evidence rows without implying a completed transfer.
- Inspect capture discovery and temporary staging for loose `diagnostics` plus `uuidtext`, a standalone logarchive in an acquisition, and a logarchive within a sysdiagnose. Verify the original evidence stays read-only, temporary files get cleaned up, and source paths lead back to the acquisition. Check the memory and disk cost of staging a large sysdiagnose.
- Check that per-worker reads retain oversize and string context from the whole capture. Verify identical results across 1, 2, 4, and 8 workers on stable snapshots. Verify that missing timesync does not turn raw timestamps into wall-clock values and that an interrupted or failed scan cannot mark an incomplete result as cached.
- Verify packaging from the tag workflow through PyInstaller and run the report in the Windows EXE. Measure open-to-report time and cached rerun separately. The Mac prototype measured decoder-through-commit, which excludes input staging.
- Use the Josh Hickman iOS 17 sysdiagnose, iOS 16.5 Cellebrite capture and iOS 27.2 simulator logs if available. Treat older Photos and Safari SQLite/Biome-only snapshots as separate sources from the simulator's Unified Log capture. Record any unavailable source and distinguish decoder agreement from ground truth for a known AirDrop transfer.

Report findings by severity with file and line references, then list independently verified results and remaining gaps. Keep raw messages, workstation paths and case data out of the review text.

## Initial verification

| Capture | FFS Explorer | iLEAPP | Comparison |
| --- | ---: | ---: | --- |
| Josh Hickman iOS 17 sysdiagnose | 89 | 89 | Exact match |
| iOS 16.5 Cellebrite FFS | 265 | 265 | Exact match |
| iOS 27.2 simulator snapshot | 12 | 12 | One PID differs. The other fields and row multiplicities match. |

The reference used iLEAPP v2026.3.0 with Mandiant's v0.7.0 iterator. The FFS Explorer helper uses the pinned library revision in its Cargo manifest. The iOS 17 FFS ZIP, iOS 18 Magnet FFS ZIP, and synthetic iPhone FFS ZIP had no Unified Log inputs going through this report. The iOS 17 comparison used the separate sysdiagnose.

The x86_64 Windows MSVC target passed `cargo check`. The Mac source GUI freeze check passed at 250 ms on a processed iOS case. Its report step was skipped because that case had no saved report. Check the packaged EXE and the simulator PID discrepancy independently.

## Follow-up on the review

The simulator state dump gives a process catalog key whose catalog entry stores PID 67,161. The older decoder reported the first component of that key, 3,149,197. The newer decoder resolves the catalog entry.

The seven original patterns were validated against iLEAPP v2026.3.0. Current iLEAPP main uses a different AirDrop predicate with subsystem, category, process, and message conditions. Treat migration to the current rule set as an evidence-selection change and verify it separately against the original captures. The report in this change retains the validated rule set.
