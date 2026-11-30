# Safari evidence sources

- `History.db` links visits to URLs through `history_item`. The live and recovered reports preserve that stored value and the row IDs available from SQLite. A recovered history item can contain a URL independently of a recoverable visit. A missing row leaves both the action and its cause unestablished.
- Search URLs currently recognize Google `/search` on `google.com` and `google.co.uk`. Safari's `RecentWebSearches` preferences are a separate source. A search can appear in one source alone.
- Tabs report the source database and mode indicator. BrowserState uses its flag. SafariTabs uses a recognized root group in the stored ancestry. A tab records session state and has different coverage from visit history.
- Josh Hickman's iOS 17 extraction yielded one history visit, one recent search (`digitalcorpora`), four tab rows across two sources (including the documented ESPN private tab), nine bookmarks, and zero rows for search URLs, downloads or recovery. Report counts refer to the captured stores.
- A generated SQLite WAL test checks a known deleted visit and its original URL item by ID. A controlled Safari UI deletion is a separate validation step.

Sources include [iLEAPP recent Safari searches](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/safariRecentWebSearches.py), [iLEAPP Safari tabs](https://github.com/abrignoni/iLEAPP/blob/main/scripts/artifacts/safariTabs.py), [Digital Forensics' independent iOS 15 image comparison](https://blog.digital-forensics.it/2023/10/ios-15-image-forensics-analysis-and.html), and [Apple's Private Browsing guide](https://support.apple.com/guide/personal-safety/keep-your-browsing-history-private-ips375e6d608/1.0/web/1.0).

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

On Android 14 Magnet, nine Chrome favicon URLs and one decoded tab navigation
held an `ei` token. The tab navigation had no native navigation time, and
matching live history visits were up to about 2.9 days later than the decoded
time. On Android 15 Cellebrite, five decoded tab navigation rows contained an
`ei` token, two with no native navigation time. Both 16-byte and 17-byte token
payloads appeared across the real samples. These Chrome tab counts cover only
formats the current report reads. It skips files named `flatbufferv1_tab*` in
the two CTF extractions.

Show the decoded value as a separate Google URL time alongside the raw URL
and any native time. [Published `ei` decoding experiment](https://cheeky4n6monkey.blogspot.com/2014/10/google-eid.html)
and [timestamp reuse experiment](https://dfrws.org/wp-content/uploads/2024/07/Was-the-clock-correct-Exploring-timestamp-interp_2024_Forensic-Science-Inte.pdf).
