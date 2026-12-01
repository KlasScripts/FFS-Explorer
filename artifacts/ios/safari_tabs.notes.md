# Safari Tabs (iOS): read this first

One row per open tab, from `SafariTabs.db` (and the older `BrowserState.db`).
The Safari overview is in the Safari Web History notes.

## What could catch you out

| ⚠️ Watch out for | What it means for you |
|---|---|
| **An open tab can hold a URL deleted from History** | Deleting a page from History does not close its tab. In a controlled test the deleted URL stayed as an open tab, and the tab's back list kept the earlier search 3 times. |
| **Private tabs are listed while they are open** | Browsing mode is Private when the tab sits in the group titled "Private". Checked on the Simulator (a private tab opened on screen) and on Josh iOS 17 (the documented ESPN private tab). |
| **No visit time** | The tab rows carry no reliable time of visit. See below. |
| **BrowserState.db rows are closed tabs** | Closing a tab (iOS 27.2 test) removed it from `SafariTabs.db` and wrote it to `BrowserState.db`, with the closing time. Tab State says so; Closed Time is that time. |
| **Pinned tabs** | A pinned tab sits in the group titled `pinned` (Normal browsing). |

## Why there is no "Last Visit Time" column

Each tab row stores a value named `LastVisitTime` inside `local_attributes`.
iLEAPP shows it as "Last Visit Time". In a controlled test (gtlab Simulator,
iOS 27.2, 2026-11-30, every action logged) it was **not** the last visit:

| Tab | What happened | Stored `LastVisitTime` |
|---|---|---|
| Control URL tab | Search at 18:35:50, control URL at 18:36:17, returned to at 18:38:37 | 16:20:25: 2 hours earlier, unchanged by any of those |
| Private tab | Opened with + at about 18:43:01, URL visited at 18:43:12 | 18:43:01.175: the tab's creation |
| Google tab | Not used during the run | Changed between two captures (16:17:03 to 16:20:25) |

A second run (2026-12-01) watched one tab through 7 navigations:

| Navigation | Effect on `LastVisitTime` |
|---|---|
| 4 new pages right after the tab was created, 1 new page later (all fetched from the server) | none |
| 2 pages already visited in that tab (served from Safari's cache) | set to the moment of navigation |
| Safari brought to the foreground | none |
| A new tab created | the new tab and the previous current tab both set to that moment |

`DateLastViewed` held the same value in every row. Two runs on one iOS
version: enough to show the name cannot be read as a visit time, not enough to
say exactly what sets it.

## Closed tabs (BrowserState.db)

Closing the Google tab at 06:09:06.23 (iOS 27.2 test) removed its
`SafariTabs.db` row (no `date_closed`, nothing under the `recentlyClosed`
folder) and wrote it to `BrowserState.db` `tabs`, the only row there, with
`last_viewed_time` 1796105346.342: 06:09:06.342 UTC in **Unix seconds**,
0.1 s after the tap. On Josh Hickman iOS 17 the one `BrowserState.db` row (a
Twitter image) holds **Cocoa seconds** (2024-07-07 15:47:53, two seconds
before the NHL visit in History) and is not among that phone's open tabs.
The report tells the two units apart by size and says which it used.

Untested: the BrowserState private flag on a closed private tab, the
`privatePinned` group, and closing on other iOS versions.
