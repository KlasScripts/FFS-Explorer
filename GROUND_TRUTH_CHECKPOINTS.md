# Optional ground-truth checkpoints

Use a checkpoint before a release or when a change could affect evidence discovery,
parsing, recovery, source links or result display. Run the relevant fixture before
and after the change. Use the ordinary focused tests during development.

## What to compare

- Check the new result against independent ground truth. Josh Hickman's Android 14
  and iOS 17 action logs are under `test_data/josh_hickman_*`. The Android VM
  Ground Truth Lab keeps newer expectations in `packages/<scenario>/<run>/expected_records.json`.
  Verify survival separately against the acquired database, WAL or journal before
  expecting recovery of a documented deletion.
- Compare the new run with the last reviewed FFS Explorer run. Review record values,
  duplicate counts, status, and source references. Record the fixture and the
  expected, actual and independently verified outcome. Record skipped checks and
  missing inputs. Review the examiner-facing view or source jump when affected.
  The baseline script compares outputs across runs. The ground-truth assertions
  and GUI checks above are manual.

## Capture and compare Josh checkpoints

From the FFS Explorer repository, pick the archive the change affects. The commands
below use Josh's iOS 17 image. Substitute `Android14_JoshHickman` for Android.
For a change that should preserve outputs, use the same inputs on both versions.

```sh
venv/bin/python scripts/baseline.py run --out ~/script/ffs-baseline \
  --archive IOS17_JoshHickman --run before-change --discard-case

# Run this from the candidate checkout.
venv/bin/python scripts/baseline.py run --out ~/script/ffs-baseline \
  --archive IOS17_JoshHickman --run after-change --discard-case

venv/bin/python scripts/baseline.py compare ~/script/ffs-baseline before-change after-change
```

The run summary records the FFS Explorer version, Git commit, Python version and
archive path and size. Prefer a committed checkout so the version identifies the
reviewed code. Use the same source ZIP by reference, and record its known checksum
when available. Each run name must be new. Compare exits with 0 for matching runs,
1 for differences and 2 for incomplete comparisons. Review parser errors and
missing-source notes even when the two runs match.

## Storage and Android lab packages

Keep checkpoints outside the repository. The tool reads the original ZIP in place
and saves compressed report rows, metadata, digests and diagnostics. With
`--discard-case` it deletes the generated case folder after a completed run; an
incomplete run keeps its scratch case for diagnosis. A full run still needs
temporary working space. Retain the last reviewed checkpoint and selected release
checkpoints. For a small targeted review, retain just the expected records, actual
rows, source references and diagnostics, with the same version and input details.

The baseline CLI's archive list includes Josh's images. For Android lab fixtures,
run the relevant reports against the existing lab ZIP in a scratch case and save
the compact comparison records described above. Keep the full and reduced
acquisitions identified separately. In `chrome-delete-one-item-002`, the reduced
package lacks the segmentation database. The full acquisition should recover both
deleted URLs from that database's WAL, with the URLs absent from live History.
An empty live report, an absent recovery source and an examined source with no
recoverable rows are distinct outcomes.

## Every report, before and after a change

`scripts/report_snapshot.py` runs every report on a case (a copy of an opened
case folder) and saves each report's rows; `--compare` with an earlier
snapshot lists exactly which reports' rows changed, with examples, and
counts the rest as unchanged. Take a snapshot before changing shared code
(a reader, a recipe, the carver) and compare after it. About 20 s per test
image; repeat runs with no change compare as unchanged. Keep snapshots
outside the repository.
