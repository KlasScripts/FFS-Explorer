# Safari (iOS): read this first

These notes cover all of FFS Explorer's Safari reports: Web History, the
deleted-history reports, Search URLs, Recent Web Searches, Tabs, Bookmarks,
Downloads and Favicons. They say where each report reads from, how it was
checked, and what it cannot tell you.

## What could catch you out

| ⚠️ Watch out for | What it means for you | Read |
|---|---|---|
| **A URL missing from History proves nothing on its own** | The user may have deleted it, it may have been private, or it may never have been visited. Look in the other Safari stores before concluding anything. | [Where a visit leaves traces](#where-a-visit-leaves-traces) |
| **Deleting from History leaves traces elsewhere** | In a controlled test, a URL deleted from History stayed in the WAL, in Favicons and in the open tab. | [Deletion test](#deletion-test-ios-272-simulator) |
| **Private tabs are not in History** | A private tab's URL can still be in `SafariTabs.db` while the tab is open. | [Private browsing test](#private-browsing-test) |
| **Some times are not visit times** | The favicon *Icon Saved* time and the tab *LastVisitTime* value are not when a page was visited. | [Times](#times-what-each-one-means) |
| **A search URL does not say how the search was typed** | The query comes from the address. | [Searches](#searches) |

---

## Where a visit leaves traces

| Store | Report | What it keeps |
|---|---|---|
| `Library/Safari/History.db` | Web History; Search URLs; Deleted Visits; Deleted & Changed History Items | Visits and URLs. Deleted rows can survive in the WAL or free pages. `history_tombstones` records a deletion (see below). |
| `Library/Safari/SafariTabs.db` | Tabs | Open tabs per tab group, with the back list in `local_attributes`. |
| `Library/Safari/BrowserState.db` | Tabs | Closed tabs with their closing time (iOS 27.2 test). |
| `Library/Safari/Bookmarks.db` | Bookmarks | Bookmarks and Reading List. |
| Safari container `Library/Preferences/com.apple.mobilesafari.plist` | Recent Web Searches | `RecentWebSearches`: search text and date. |
| Safari container `Library/Image Cache/Favicons/Favicons.db` | Favicons | Pages Safari looked up an icon for, and pages whose icon lookup failed. |
| Safari container `Library/Safari/Downloads/Downloads.plist` | Downloads | Downloads: URL, fetch and finish times, saved path. |
| Safari container WebKit cache (`Library/Caches/WebKit/NetworkCache`, iOS 27.2: `Library/Caches/com.apple.mobilesafari/WebKit/NetworkCache`) | Cache - Media; Cache - Pages | Cached pages, images and scripts, stored under the site of the page the user was on. |
| Safari container `Library/Caches/com.apple.mobilesafari/Cache.db` | Cache.db Records | Safari's own background fetches, incl. search-suggestion images. |

## Times: what each one means

| Time | Meaning | Checked |
|---|---|---|
| History `visit_time` | When Safari recorded the visit (Cocoa seconds). | Simulator: the search visit 0.8 s before the logged Return; redirect IDs matched. |
| Recent Web Searches date | When the search was made. | Simulator: within 3 ms of the last search visit. Josh iOS 17 matches iLEAPP. |
| Favicons *Icon Rejected* | Safari failed to get this page's icon. | Within 5 s after the page visit in three checks (Simulator control URL; Josh AirTag and digitalcorpora.org). |
| Favicons *Icon Saved* | When the site's icon was saved, shared by every page using it. **Not a visit time.** | Simulator: a search made at 18:35 showed 16:17. |
| Google token time (Search URLs and Favicons) | Decoded from the URL's `ei`/`sei` token: when Google served the page. Approximate. | Simulator: 0.1 s before the visit. Real iOS 16.5: 13 s to 83 min earlier. |
| Tabs `LastVisitTime` (iLEAPP: "Last Visit Time") | **Not a visit time.** | Simulator: equal to the tab's creation, or 2 h stale, and it changed on a tab nobody used. See the Tabs notes. |
| `history_tombstones` end time | When a History item was deleted. | Simulator: 18:41:01.648, 0.4 s before the Delete tap was logged. Its URL field is a 64-byte value, not plain text. Not yet in a report. |
| WebKit cache store time | When Safari stored the response. | Simulator: within 2 ms of the test server's log. Josh: same second as History and Recent Searches. |
| Downloads Date Added / Date Finished | When Safari fetched the file / finished it. | Simulator: fetched 22 s *before* the user confirmed Download; finished 0.6 s after. |
| Bookmarks Date Added | When the bookmark was added. | Simulator: the Add to Bookmarks tap. Built-in bookmarks show Safari's first setup. |
| Tabs Closed Time (BrowserState) | When a tab was closed. | Simulator: 0.1 s after the Close tap. Unix seconds there, Cocoa on iOS 17. |

## Searches

- **Search URLs** reads Google `/search` URLs on `google.com` and
  `google.co.uk` from History. The query is the `q=` value.
- **Recent Web Searches** is a separate list in Safari's preferences.
- **Favicons** has its own Search Term column: a search can be in Favicons and
  not in History (Josh iOS 17: the `digitalcorpora` search).

A search can appear in one source alone. None of them says how the query was
entered (typed, pasted, suggested).

## Deletion test (iOS 27.2 Simulator)

Run `safari-gt-1130`, 2026-11-30. A Google search, then a control URL, then
the control URL deleted from History with a swipe and Delete, all done on
Safari's own screen.

- History: the control visit and item are gone; the search stays.
- The WAL still holds the control URL twice; **Deleted Visits** and
  **Deleted & Changed History Items** recover it with its URL and visit time.
- `history_tombstones` gained a row at the time of the delete.
- Favicons kept the control URL in `rejected_resources`.
- The control URL was still an open tab: deleting history does not close tabs.

## Private browsing test

Same run. A URL opened in a Private tab, left open.

- Not in History.
- In `SafariTabs.db` as a tab in the group titled "Private"; **Tabs** shows it
  as Private.

## Cached pages and media (Cache - Media, Cache - Pages)

Tested 2026-12-01 against a controlled test site whose server logged every
request (gtlab run `safari-cache-gt-1201`, iOS 27.2):

- Every file Safari fetched was in the cache, store time within 2 ms of the
  server log; files never fetched (a lazy image below the first screen, a page
  not visited, a video Safari only probed) were absent.
- **Site** is the site of the page the user was on: an image from another
  server was stored under the page's site.
- Media link to the cached page that names them (Referenced By Pages), or to
  the page whose own cached script/data file names them (Referenced Via Page
  Data: a page built by script). Exact URLs only: a page listing a different
  size of an image is not linked.
- **Cache - Pages** gives the plain page (scripts off): the evidence view.
  **Open replay (scripts on)** (right-click a row) runs the page's own scripts
  against the cached files only. On the test site it reproduced every page
  exactly; on Josh iOS 17 it drew the full Google results page, which shows
  only "not redirected" with scripts off. The replay is a view aid, not the
  evidence: its clock is fixed at the cache time and it uses this computer's
  time zone (both named in its banner); files not cached get an empty answer;
  everything it served or refused is in its exportable log. Nothing is
  fetched from the internet: checked with a hostile page aimed at canary
  listeners (`scripts/replay_seal_check.py`), no connection reached them.

## How these reports were checked

| Source | What it is | Used for |
|---|---|---|
| Josh Hickman iOS 17 (Digital Corpora) | Public test phone with a published scenario | Row-by-row comparison with iLEAPP (below) |
| CTF iOS 16.5 (Cellebrite) and CTF iOS 18 (Magnet) | Public CTF images | Favicons layout and counts; Google tokens |
| gtlab Simulator, iOS 27.2 | Our lab: Safari driven through its own screen, every action logged with UTC time, captured before and after | Deletion, private tab, cache, time meanings |

### Comparison with iLEAPP (Josh iOS 17, 2026-11-30)

| Report | iLEAPP | FFS Explorer | Result |
|---|---|---|---|
| History | 1 visit | the same visit and time | match |
| Recent Web Searches | `digitalcorpora` | the same, same time | match |
| Bookmarks | 14 rows | 9 | match: iLEAPP's extra 5 are folders |
| Tabs | 3 SafariTabs + 1 BrowserState | 4 | match; the ESPN tab is Private in both |
| Downloads, search terms | 0 | 0 | match |
| Favicons | 3 rows (page_url only) | 5 (page_url + rejected_resources) | FFS adds the 2 rejected pages iLEAPP does not read |
| iCloud Tabs | has a report | no report yet | gap |
| Cache.db | 6 rows | 6 rows (Cache.db Records, added 2026-12-01) | match |

### Limits of these checks

- The Simulator is not an iPhone. It ran one iOS version (27.2), with Safari
  open during capture. The Cellebrite and GrayKey zips of the Simulator runs
  were built by the lab, not by those vendors' tools.
- One deletion method was tested (swipe one row). "Clear History" was not.
- Each time meaning above rests on the checks listed; some on one or three.
- Checked 2026-12-01 (Simulator): closing, pinning, a download, adding and
  deleting a bookmark. Not checked: the BrowserState private flag on a closed
  private tab, `privatePinned`, Bookmarks hidden flag, History `origin` = 1
  (iCloud), anything synced from another device.
- Found by these checks and fixed: the Downloads report (FFS Explorer and
  iLEAPP) read key names iOS 27.2 does not write; the Tabs report listed a
  closed tab as if open.

## Cross-check of search URLs and Google URL times

The checks compared exact stored URLs against live visit URLs. A missing match
does not establish deletion. A query can still be present at a different URL or
in another store.

| iOS extraction | Favicon search URLs absent from live history | Tab search URLs absent from live history |
| --- | ---: | ---: |
| Josh iOS 17 | 1 of 1 | 0 of 0 |
| Cellebrite iOS 16.5 | 35 of 52 | 12 of 14 |
| Magnet iOS 18 | 16 of 17 | 1 of 1 |

On iOS 16.5, 16 favicon URLs held 11 distinct Google `ei` tokens. Across 15
exact URL and visit pairings, the decoded time was 13 seconds to 83 minutes
earlier than Safari's recorded visit time.

Sources: [iLEAPP Safari artifacts](https://github.com/abrignoni/iLEAPP/tree/main/scripts/artifacts),
[Digital Forensics' iOS 15 image comparison](https://blog.digital-forensics.it/2023/10/ios-15-image-forensics-analysis-and.html),
[Apple's Private Browsing guide](https://support.apple.com/guide/personal-safety/keep-your-browsing-history-private-ips375e6d608/1.0/web/1.0),
[Google `ei` decoding](https://cheeky4n6monkey.blogspot.com/2014/10/google-eid.html),
[timestamp reuse](https://dfrws.org/wp-content/uploads/2024/07/Was-the-clock-correct-Exploring-timestamp-interp_2024_Forensic-Science-Inte.pdf).
Lab run notes: gtlab `~/.gtlab/ios/safari-gt-1130-run-notes/`,
`~/.gtlab/ios/safari-cache-gt-1201-run-notes/`.
