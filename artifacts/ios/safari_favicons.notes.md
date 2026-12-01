# Safari Favicons (iOS): read this first

Pages Safari looked up a site icon for, from `Favicons.db` in Safari's
container. The Safari overview is in the Safari Web History notes.

## Two tables, two different times

| Source | What a row means | Time column | What the time means |
|---|---|---|---|
| `page_url` | A page and the icon it uses | **Icon Saved** | When the site's icon was saved. Every page using that icon shows the same time (see *Pages Sharing Icon*). **Not this page's visit.** Not on the Timeline. |
| `rejected_resources` | A page whose icon lookup failed (no icon, or an error page) | **Icon Rejected** | Within 5 s after the page visit in all three checks made. On the Timeline, with that caution. |

Checks of *Icon Rejected*: gtlab Simulator control URL (visit 18:36:15.9,
rejected 18:36:16), Josh iOS 17 AirTag page (History visit 17:41:16,
rejected 17:41:21), Josh digitalcorpora.org (cached 00:38:37, rejected
00:38:38).

## What could catch you out

| ⚠️ Watch out for | What it means for you |
|---|---|
| **A page here may be gone from History** | Deleting a page from History did not remove it here (Simulator). A URL here and not in History may have been deleted from History, or never stored there. This report cannot tell which. |
| **iLEAPP misses the rejected pages** | iLEAPP's Safari favicons report reads `icon_info` and `page_url` only. `rejected_resources` held rows on every image checked (iOS 16.5: 9, iOS 17: 2, iOS 18: 2, Simulator: 1). |
| **Search Term comes from the address** | It is the `q=` value of a Google search URL. It does not say how the query was entered. |
| **Google Token Time is approximate** | Decoded from the URL's `ei`/`sei` token: when Google served the page. 0.1 s before the visit on the Simulator; 13 s to 83 min earlier on a real iOS 16.5 phone. Not a time Safari stored; not on the Timeline. |

## Checked on

The same table layout on iOS 16.5, 17, 18 and 27.2. Report rows matched the
database exactly on all four (iOS 16.5: 93 + 9; iOS 17: 3 + 2; iOS 18: 25 + 2;
Simulator: 4 + 1, Cellebrite and GrayKey layouts alike).
