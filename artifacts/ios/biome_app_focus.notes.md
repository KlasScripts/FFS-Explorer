# App Focus — Biome

The report reads direct local segments of `App.InFocus` below the public or
restricted Biome streams directory. It uses FFS Explorer's shared SEGB reader
and existing schema. Remote streams and tombstone directories are outside the
report. Deleted entries inside local segments retain their record timestamp,
state and source offset.

[iLEAPP's Biome In Focus artifact at commit bcf0e2d](https://github.com/abrignoni/iLEAPP/blob/bcf0e2dde31ef6fa93267cae960e5d284aa56627/scripts/artifacts/biomeInfocus.py#L118-L121)
uses field 3 for action, field 4 for the Cocoa start time and field 6 for the
bundle ID. It describes the 0/1 background/foreground mapping as an interpretation ([line 13](https://github.com/abrignoni/iLEAPP/blob/bcf0e2dde31ef6fa93267cae960e5d284aa56627/scripts/artifacts/biomeInfocus.py#L13)).
FFS retains the numeric action and exposes unmapped fields 2, 9 and 10 in the full
column view. The timeline uses the payload start time. The SEGB header time is
also shown for comparison.

[The Biome stream research](https://blog.digital-forensics.it/2026/07/84-streams-later-part-2-inside-apple.html)
quotes the system description mentioning a transition reason. That description
alone does not identify the stored field, its value mapping, or whether it
distinguishes an icon tap from an app switch or an incoming link. FFS leaves
those values as stored. A foreground event supports when an app came to the
front. The Unified Log can supply additional context for the opening mechanism.

## Tests

| Source | Written foreground | Written background | Deleted entries |
|---|---:|---:|---:|
| Josh Hickman iOS 17 | 384 | 383 | 4,176 |
| Magnet CTF25 iOS 18 | 153 | 152 | 353 |

These are record counts. Deleted records contribute header timestamps and
offsets only. The reports keep source provenance for each observation.

On the iOS 27.2 simulator, programmatically opened Settings and a Safari
control URL. The restricted local App.InFocus directory contained no
segments after the controls. These actions could not validate the mapping of
a transition reason, compare opening mechanisms, or supply matching Biome
and Unified Log rows for a controlled timeline. The physical-device archives
demonstrate how FFS reads existing data. They lack the ground truth needed
to label an opening method.

The FFS artifact runner and the local iLEAPP Biome In Focus extractor were
run on the same segments from both archives. iLEAPP's reporting wrapper was
bypassed and its Cocoa timestamp conversion was supplied in the comparison
harness. Matched by segment and offset, both produced 4,943 and 658 rows
respectively. State, bundle and action matched, and both timestamps agreed
within 11 microseconds after rounding. Agreement validates decoding of the
compared fields. It does not independently verify what initiated a focus change.

## Manual Home Screen Photos control

On 2026-12-08 the tester swiped left and opened Photos on the iOS 27.2
simulator. At 21:52:20.584 and 21:52:20.605 (simulator log clock),
SpringBoard allowed a tap on `com.apple.mobileslideshow`. It handled the
tap at 21:52:20.606 and logged an explicit launch from the Home Screen icon
(`SBIconLocationRoot`) at 21:52:20.705. This is a positive Home Screen
control, following the earlier unsuccessful automated tap. The restricted
`App.InFocus/local` directory still contained no SEGB segments, and no
alternate local focus segment was found under the checked Biome roots.
The observed Unified Log records establish the opening route in this
control. The test yielded no Biome payload to compare and does not
establish what a physical iPhone would write.

## Manual app-switcher Safari control

On 2026-12-08 at 21:55:30.610 (simulator log clock), SpringBoard's
AppSwitcher category logged `TapAppLayout` naming Safari
(`com.apple.mobilesafari`). RunningBoard reported the existing Safari
process as active and visible at 21:55:30.686. At 21:55:31.249 the
SpringBoard transition completed from `app-switcher` to `application`
with Safari as the destination. The tap and the completed transition are
more specific than the adjacent generic orientation message. This was a
return to a running app. There were still no App.InFocus SEGB segments in
the checked simulator Biome roots. The two switcher markers were observed
in the system log and are candidates for report coverage. This control
did not verify their retention by the shared selection or their display
in the report.

## Post-reboot Photos control

After the tester rebooted the simulator on 2026-12-08, the checked
App.InFocus streams still contained no segments. The tester then tapped the
Photos Home Screen icon again. SpringBoard logged the tap allowances at
21:59:17.050 and 21:59:17.116 and the explicit icon launch at 21:59:17.132
(simulator log clock). The local App.InFocus directory and its tombstone
folder remained empty at the follow-up check. The restart did not yield a
focus record for the earlier actions or for this new confirmed icon tap.
