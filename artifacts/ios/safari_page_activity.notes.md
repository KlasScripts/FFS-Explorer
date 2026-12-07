# Safari — Page Activity (Biome)

This report reads Safari's records in the Biome `App.Activity` stream (`mobile/Library/Biome/streams/restricted/App.Activity/local/`, and its `tombstone/` folder). A Safari record's protobuf field 14 holds `v1.0/NSUserActivityTypeBrowsingWeb/t='<title>'&url='<URL>'`, percent-encoded. Each record's URL is then compared with the visits in the acquired Safari `History.db`.

| Column | Source and interpretation |
|---|---|
| Record Time | The SEGB record timestamp (UTC). |
| Title, URL, Host | Field 14, percent-decoded once. Host is taken from the URL. |
| History Match | Whether `History.db` has a visit to the exact URL, and the gap to the nearest visit. "Visit +5.1 s" means the record is 5.1 s after a visit. "URL not in History.db" means no visit to that URL in the acquired live database (deleted rows are in Safari — Deleted & Changed Visits). The 60 s window for "Visit" is this report's choice. |
| Nearest Visit, Seconds After Visit | The nearest `history_visits.visit_time` for the URL and the signed gap. |
| Profile, Page Identifier | Field 8, split at the first dot, as stored (`DefaultProfile.<hex>`). The same page got the same identifier in tested data. It is not a SHA-256 of the URL, title or payload (checked). |
| Source (as stored) | Field 16 (`spotlight` in tested data). Meaning not established. |
| Record State, Segment | The SEGB entry state, and whether the segment is in `local/` or `local/tombstone/`. What a tombstone segment means for these records is not established. |

## Evidence

**Data-proven, one image.** On the iOS 18.0 (22A3354) CTF25 Magnet image, App.Activity held 6 Safari records. iLEAPP's `biomeAppActivity` (local copy, run on the same two segment files) gave the same 6 records with the same times, titles and URLs. Against that image's `History.db` (read with its WAL from copies):

- 4 records followed a visit to the same URL by 4.1, 5.1, 5.1 and 5.6 seconds.
- 1 record (a Google search, 2024-11-13 01:17:18 UTC) has no visit to its URL in the live `History.db`, whose first visit is 01:18:04.
- 1 record (2024-11-14 18:03:34 UTC) repeats a URL whose only visit was 2024-11-13 01:18:04.

What action produces a record is not established by this. The records sit next to History visits in time, and the report does not say the page was viewed.

**Not testable on the Simulator.** The iOS 27.2 Simulator has no `App.Activity` stream: its Biome folder holds `App.WebUsage` and `ProactiveHarvesting.Safari.PageView`, and nothing writes `App.Activity` there. A controlled test needs a physical iPhone (see I-41, #190, and F-180, #191, in ffs-notes).

**Not in other images.** Josh Hickman's iOS 17.3 image has no `App.Activity` stream.

## Related: DuetExpertCenter `WebsiteTitlesAndSubtitlesCache` (F-180)

The App Prediction daemon (`duetexpertd`) writes `WebsiteTitlesAndSubtitlesCache` from Safari's activity events. This was read from the code, not tested on a device:

- iOS 17.3 (21D50, `AppPredictionInternal` from Apple's firmware): `-[ATXWebSuggestionsGenerator webpageHistory]` asks `_ATXDuetHelper` for activity events from now − 2,419,200 s (28 days) to now, bundle filter `com.apple.mobilesafari`. That helper queries CoreDuet's `appActivityStream` (knowledgeC `/app/activity`) for events marked eligible for prediction. `webpageTitlesAndSubtitlesGivenWebpageHistory:` stores each event's `webpageURL` with its `actionTitle` and `actionSubtitle`.
- The refresh that writes both `WebsiteSuggestionsVerticalModelCache` and `WebsiteTitlesAndSubtitlesCache` runs only when `websitePredictionsForAllContexts` finds the suggestions cache empty. The callers that ask for website suggestions are the Good Morning and Wind Down heuristics (`ATXHeuristicGoodMorning`, `ATXHeuristicWindDown`, macOS build) and a debug overwrite.
- macOS 27 reads the Biome `App.Activity` stream instead and filters on `com.apple.Safari`.

The file is therefore a copy derived from earlier Safari activity, written at a time set by Siri Suggestions, not when the pages were seen. In both images that have it (Josh iOS 17.3, CTF25 iOS 18.0) it is an empty archived dictionary, identical byte for byte. No report is made for it until a populated copy is seen.
