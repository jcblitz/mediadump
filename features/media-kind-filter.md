# Feature: Media-kind filter (Everything / Images / Videos)

> **Status:** Draft for review. Confirm the choices under [Decisions to confirm](#decisions-to-confirm) before implementation; the requirements and test cases below assume the proposed defaults.

**Summary:** Add a media-kind filter to the gallery header so the user can view everything, only images, or only videos. The filter combines with the existing filename search and sort, is remembered across reloads like sort and tile size, and only affects the gallery listing — not scanning, thumbnails, or streaming.

## Definitions

| Term | Meaning |
| --- | --- |
| Item | One indexed media file (image or video) in the library. |
| `kind` | Classification stored in the index: `image` for `.jpg .jpeg .png .gif .webp .heic .heif`; `video` for `.mov .mp4 .m4v`. |
| Filter options | `Everything` (value `all`), `Images only` (value `image`), `Videos only` (value `video`). |
| Gallery | The browser UI (`static/index.html`, `static/app.js`). |
| Server | `server.py` and `library.py`. |
| Viewer | The full-screen lightbox (`#lightbox`). |
| `<q>` | The trimmed text in the search box. |
| `<root>` | The library folder path (`state.root`, or `this folder` when not yet known). |
| `<total>` | Number of all indexed items of every kind (`data.total`, i.e. `Library.count()`). |
| `<shown>` | Number of items currently displayed in the grid (`state.items.length`). |

## Requirements (EARS)

EARS templates used: ubiquitous, event-driven, state-driven, unwanted behaviour, and complex. No optional-feature (`Where …`) requirement applies because the filter is always present.

### Ubiquitous

- **REQ-01 (Ubiquitous):** The gallery header shall provide a media-kind filter with exactly three options: `Everything`, `Images only`, and `Videos only`.
- **REQ-02 (Ubiquitous):** The server shall accept an optional `kind` query parameter on `GET /api/items` with values `all` (default when absent), `image`, and `video`.
- **REQ-03 (Ubiquitous):** The server shall report the `total` field of every `GET /api/items` response as `<total>`, regardless of `q` and `kind`.

### Event-driven

- **REQ-04 (Event-driven):** When the gallery loads, the gallery shall initialize the filter from `qiv.kind` in browser storage, using `all` (`Everything`) when no value is stored.
- **REQ-05 (Event-driven):** When the user selects a filter option, the gallery shall save the selected value under `qiv.kind` in browser storage.
- **REQ-06 (Event-driven):** When the user selects a filter option, the gallery shall request `GET /api/items` with `kind` set to the selected value together with the current `q` and `sort`, scroll the page to the top, and redraw the grid from the response.
- **REQ-07 (Event-driven):** When `GET /api/items` receives `kind=image` or `kind=video`, the server shall return only the items whose `kind` matches the requested value.
- **REQ-08 (Event-driven):** When `GET /api/items` receives `kind=all` or no `kind`, the server shall return items of all kinds.

### State-driven

- **REQ-09 (State-driven):** While the `Everything` filter is active, the gallery shall display items of all kinds.
- **REQ-10 (State-driven):** While a filter other than `Everything` is active, the gallery shall display only items of the selected kind.
- **REQ-11 (State-driven):** While a search term and a media-kind filter are both active, the gallery shall display only items that match both.
- **REQ-12 (State-driven):** While a media-kind filter is active, the gallery shall apply the selected sort order to the filtered items.
- **REQ-13 (State-driven):** While the `Everything` filter is active and the search box is empty, the count indicator shall display `<total> items`.
- **REQ-14 (State-driven):** While a filter other than `Everything` is active or the search box is non-empty, the count indicator shall display `<shown> of <total>`.
- **REQ-15 (State-driven):** While any media-kind filter is active, Rescan and Rebuild thumbnails shall still process every item in the library.

### Unwanted behaviour

- **REQ-16 (Unwanted behaviour):** If `GET /api/items` receives a `kind` value other than `all`, `image`, or `video`, then the server shall treat it as `all` and return every item with status 200.
- **REQ-17 (Unwanted behaviour):** If the stored `qiv.kind` value is not one of `all`, `image`, or `video`, then the gallery shall use `all` and show `Everything` as selected.
- **REQ-18 (Unwanted behaviour):** If a search term is present and the active filter and search match no items, then the gallery shall display `No images match “<q>”.` for `Images only`, `No videos match “<q>”.` for `Videos only`, and the existing `No filenames match “<q>”.` for `Everything`.
- **REQ-19 (Unwanted behaviour):** If a search term is absent, no scan is in progress, and the active filter matches no items, then the gallery shall display `No images found in <root>.` for `Images only`, `No videos found in <root>.` for `Videos only`, and the existing `No photos or videos found in <root>.` for `Everything`.
- **REQ-20 (Unwanted behaviour):** If the user changes the filter while a previous `GET /api/items` request is still in flight, then the gallery shall discard the stale response and display only the results for the latest selection.

### Complex

- **REQ-21 (Complex):** While a media-kind filter is active, when the user opens an item and moves to the next or previous item in the viewer, the viewer shall move only among the items currently displayed in the grid, wrap at both ends, and show the position as `n / m` within the displayed set.
- **REQ-22 (Complex):** While a media-kind filter is active, when a rescan completes, the gallery shall reload the grid with the same filter still applied.

## Behaviour details

### API contract

`GET /api/items?q=<text>&sort=<newest|oldest|name>&kind=<all|image|video>`

- `kind` is optional; omitted or `all` returns every item.
- `kind=image` / `kind=video` adds a `kind = ?` condition to the `WHERE` clause, combined with the existing filename `LIKE` condition using `AND`. The selected sort (`SORTS`) applies to the filtered set.
- Any other `kind` value (case-sensitive) is treated as `all`, matching the existing lenient fallback for `sort`.
- Response shape and `total` are unchanged; `total` stays the whole-library count. `/api/status`, `/api/rescan`, `/api/thumbs/rebuild`, `/api/thumb/*`, `/api/preview/*`, and `/api/media/*` are unchanged.

### Header control

- Add a `<select id="filter">` next to the Sort control in the header row, styled like Sort, with `aria-label="Show"` and options in this order:
  - `<option value="all">Everything</option>`
  - `<option value="image">Images only</option>`
  - `<option value="video">Videos only</option>`
- Default selection: `all`.
- Persist `state.kind` under localStorage key `qiv.kind` using the existing `store` helper and validate it like `qiv.sort` (`all`, `image`, `video`; otherwise `all`).
- On `change`: update `state.kind` (fallback `all`), save to the store, and call `loadItems({ resetScroll: true })`.
- `loadItems` adds `kind: state.kind` to the `/api/items` query string. Reusing `loadItems` keeps request abort/sequence guards (REQ-20) and the existing lightbox reconciliation intact.

### Count indicator

- `state.q || state.kind !== "all"` → `${shown} of ${total}`; otherwise `${total} items`.
- `state.total` remains the whole-library count.

### Empty state

When the grid is empty, `updateEmpty()` selects the message in this order:

| # | Condition | Message |
| --- | --- | --- |
| 1 | Search box non-empty, `Everything` | `No filenames match “<q>”.` (existing) |
| 2 | Search box non-empty, `Images only` | `No images match “<q>”.` |
| 3 | Search box non-empty, `Videos only` | `No videos match “<q>”.` |
| 4 | Scan in progress (search empty) | `Scanning your library…` (existing) |
| 5 | `Images only`, search empty | `No images found in <root>.` |
| 6 | `Videos only`, search empty | `No videos found in <root>.` |
| 7 | `Everything`, search empty | `No photos or videos found in <root>.` (existing) |

`<root>` uses `this folder` when `state.root` is not yet known (existing behaviour).

### Viewer and jobs

- The viewer already derives its navigation list, `n / m` position, and neighbor preloading from `state.items`; once `state.items` holds the filtered results, no viewer changes are expected.
- Rescan and Rebuild thumbnails already operate on the full library (`Library.scan` and `Library.all_items`); no job changes are expected. After a rescan, `pollStatus` reloads via `loadItems()`, which picks up `state.kind`.

## Decisions to confirm

| # | Decision | Proposed default | Alternative |
| --- | --- | --- | --- |
| D1 | Filter control style | Native `<select id="filter">`, matching the existing Sort select | Three segmented buttons (`Everything` / `Images` / `Videos`) — one-click, but more CSS/JS |
| D2 | Remember filter across reloads | Yes, localStorage key `qiv.kind` (matches sort and tile size) | Always start on `Everything` |
| D3 | Count text when filtered | `X of Y`, where Y is the whole library (matches search today) | Kind-aware text such as `12 images` or `3 of 12 images` |
| D4 | API parameter | `GET /api/items?kind=all\|image\|video`; unknown values fall back to `all` | Different name/shape (e.g. `type=images\|videos`) or reject invalid values with 400 |
| D5 | Automated UI coverage | Manual checklist below + one server test for the control markup (repo has no browser/JS test runner) | Add Playwright or Node test tooling |
| D6 | Empty-state wording | Table above (`No videos found in …`, `No videos match “…”`) | One generic filtered-empty message |

If any default changes, update the affected requirements and test cases before implementation.

## Out of scope

- Filtering by date, folder, extension, size, or duration.
- Counts shown inside the filter options (e.g. `Images (20)`).
- Storing the filter in the URL or sharing/bookmarking a filtered view.
- Changing how files are classified as image or video during scanning.
- Changes to scan, thumbnail, preview, or streaming behaviour.
- Multi-select filtering or combining kinds other than `Everything`.
- Live Photo pairing; Live Photos remain whatever `kind` their extension gives them (`.heic` is `image`).

## Acceptance tests

All existing tests must continue to pass unchanged:

```bash
python3 -m unittest discover -s tests -v
```

### Automated — library (`tests/test_library.py`, `LibraryTest`)

**T1 `test_query_kind_filter`** — REQ-02, REQ-07, REQ-08

- Given: `a.jpg`, `b.png`, `d.gif`, `e.webp` (images) and `c.mp4`, `f.mov` (videos) are scanned.
- `lib.query(kind="image")` returns exactly `{a.jpg, b.png, d.gif, e.webp}`; every item has `kind == "image"`.
- `lib.query(kind="video")` returns exactly `{c.mp4, f.mov}`; every item has `kind == "video"`.
- `lib.query(kind="all")` and `lib.query()` each return all 6 items.

**T2 `test_query_kind_invalid_falls_back_to_all`** — REQ-16

- Given: `a.jpg` and `c.mp4` are scanned.
- For each of `kind` in `""`, `"bogus"`, `"IMAGE"`, `"Video"`, `"images"`, `"video "`: `lib.query(kind=kind)` returns both items.

**T3 `test_query_kind_combines_with_search_and_sort`** — REQ-07, REQ-11, REQ-12

- Given: `cat-old.jpg` (mtime 1700000100), `cat-new.jpg` (mtime 1700000200), `dog.jpg` (mtime 1700000050), and `cat-clip.mp4` are scanned; set image mtimes explicitly with `os.utime` as in `test_query_sorting`.
- `query(q="cat", kind="image", sort="oldest")` → `["cat-old.jpg", "cat-new.jpg"]`.
- `query(q="cat", kind="image", sort="newest")` → `["cat-new.jpg", "cat-old.jpg"]`.
- `query(q="cat", kind="image", sort="name")` → `["cat-new.jpg", "cat-old.jpg"]` (`dog.jpg` and the video are excluded).
- `query(q="cat", kind="video")` → `["cat-clip.mp4"]`.
- `query(q="dog", kind="video")` → `[]`.
- `query(q="cat", sort="name")` → `["cat-clip.mp4", "cat-new.jpg", "cat-old.jpg"]` (unfiltered search unchanged).

### Automated — server (`tests/test_server.py`, `ServerTest`)

The existing `ServerTest` fixture has 3 images (`one.jpg`, `two.png`, `sub/three.jpg`), 1 video (`clip.mp4`), and `total == 4`. The `self.items(**params)` helper calls `GET /api/items`.

**T4 `test_items_kind_filter`** — REQ-02, REQ-03, REQ-07, REQ-08, REQ-09, REQ-10

- `GET /api/items?kind=image` → 200; sorted names `["one.jpg", "three.jpg", "two.png"]`; every item `kind == "image"`; `total == 4`.
- `GET /api/items?kind=video` → 200; names `["clip.mp4"]`; item `kind == "video"`; `total == 4`.
- `GET /api/items?kind=all` → all 4 names; `total == 4`.
- `GET /api/items` (no `kind`) → all 4 names; `total == 4`.
- `GET /api/status` → `item_count == 4`.

**T5 `test_items_kind_filter_combines_with_search_and_sort`** — REQ-03, REQ-11, REQ-12

- `GET /api/items?kind=image&q=three` → names `["three.jpg"]`, `total == 4`.
- `GET /api/items?kind=video&q=three` → `items == []`, `total == 4`.
- `GET /api/items?kind=video&q=clip` → names `["clip.mp4"]`, `total == 4`.
- `GET /api/items?kind=image&sort=name` → `["one.jpg", "three.jpg", "two.png"]`.
- `GET /api/items?kind=image&sort=newest` → 3 items, all `kind == "image"`, `taken_at` non-increasing.
- `GET /api/items?kind=image&sort=oldest` → same 3 names, `taken_at` non-decreasing.

**T6 `test_items_kind_invalid_falls_back_to_all`** — REQ-16

- For each `kind` in `["bogus", "IMAGE", "Video", "photos", "video,image", "0"]`: `GET /api/items?kind=<kind>` → 200, all 4 items, `total == 4`.
- Raw `GET /api/items?kind=` → 200, all 4 items, `total == 4`.

**T7 `test_items_kind_empty_result_keeps_total`** — REQ-03, REQ-07, REQ-08

- Given: remove `clip.mp4` and call `self.rescan()` (library is now 3 images, 0 videos).
- `GET /api/items?kind=video` → `items == []`, `total == 3`.
- `GET /api/items?kind=video&q=clip` → `items == []`, `total == 3`.
- `GET /api/items?kind=image` → sorted names `["one.jpg", "three.jpg", "two.png"]`, `total == 3`.

**T8 `test_kind_filter_reflects_rescan`** — REQ-15, REQ-22 (server side)

- Given: create `second.mov` in the library root with `make_video`; call `self.rescan()`.
- `GET /api/items?kind=video` → sorted names `["clip.mp4", "second.mov"]`, all `kind == "video"`, `total == 5`.
- `GET /api/items?kind=image` → original 3 images only (no `second.mov`), `total == 5`.
- `GET /api/status` → `item_count == 5`.

**T9 `test_static_filter_control`** — REQ-01

- `GET /` → 200 HTML contains a `<select>` with `id="filter"` and `aria-label="Show"`, with options in order:
  - `value="all"` → `Everything`
  - `value="image"` → `Images only`
  - `value="video"` → `Videos only`
- Assert the elements semantically (parse or order-independent checks), not exact attribute ordering.

### Manual — browser UI

**Fixture for M1–M6, M8–M10:** run `python3 server.py --root <folder>` with a folder containing 3 images (e.g. `IMG_0001.jpg`, `IMG_0002.jpg`, `IMG_0003.jpg`) and 2 videos (`clip.mp4`, `holiday.mov`) with distinct capture dates; start with fresh storage (or clear `qiv.kind`), empty search, sort Newest first. Counts below assume 5 items total, 3 images, 2 videos.

**M1 Control is present and defaults to Everything** — REQ-01, REQ-04, REQ-09, REQ-13

- Header shows the filter control next to Sort with options `Everything`, `Images only`, `Videos only`; `Everything` is selected.
- Grid shows all 5 tiles; count reads `5 items`.
- Control has accessible name `Show` and is reachable and changeable by keyboard.

**M2 Images only shows only images** — REQ-05, REQ-06, REQ-10, REQ-14

- Select `Images only`.
- Network request is `GET /api/items` with `kind=image` plus the current `q` and `sort`.
- Grid shows only the 3 image tiles (no video play badges or `Video: …` accessibility labels); the page scrolls to the top.
- Count reads `3 of 5`.

**M3 Videos only shows only videos, and Everything restores all** — REQ-05, REQ-06, REQ-09, REQ-10, REQ-13, REQ-14

- Select `Videos only` → only the 2 video tiles, each with a play badge/duration; count `2 of 5`.
- Select `Everything` → all 5 tiles; count `5 items`.

**M4 Selection persists across reload** — REQ-04, REQ-05

- Select `Videos only`, then reload the page.
- After load: filter shows `Videos only`; only videos are shown; count `2 of 5`; the initial `/api/items` request includes `kind=video`.
- `localStorage.getItem("qiv.kind")` is `"video"`.

**M5 Invalid stored value falls back to Everything** — REQ-17

- In DevTools run `localStorage.setItem("qiv.kind", "bogus")` and reload.
- Filter shows `Everything`; all 5 tiles are shown; count `5 items`; the request uses `kind=all`.

**M6 Filter combines with search and sort** — REQ-11, REQ-12, REQ-14, REQ-18

- Select `Images only`; search `clip` → grid empty, message `No images match “clip”.`, count `0 of 5`.
- Search `IMG_0002` → only that image is shown, count `1 of 5`, empty message hidden.
- Clear search; select `Videos only`; search `zzz` → message `No videos match “zzz”.`, count `0 of 5`.
- Select `Everything`; search `zzz` → message `No filenames match “zzz”.` (unchanged), count `0 of 5`.
- Clear search; select `Videos only`; choose Sort `Name (A–Z)` → videos appear A–Z (`clip.mp4` then `holiday.mov`), no images. Switch to `Oldest first` and `Newest first` → the 2 videos reorder by capture date, no images.
- Select `Everything` and Sort `Name (A–Z)` → all 5 items appear in name order (regression check).

**M7 Empty states for filter with no matches** — REQ-14, REQ-19

- Library with 3 images and 0 videos: select `Videos only` → grid empty; message `No videos found in <root>.`; count `0 of 3`.
- Library with 2 videos and 0 images: select `Images only` → grid empty; message `No images found in <root>.`; count `0 of 2`.
- Empty library with `Everything` → existing `No photos or videos found in <root>.` (or `… in this folder.` before the root is known).
- Library with 3 images: select `Images only` → all 3 shown; count `3 of 3`.
- While a scan is in progress and the filtered list is empty (search empty), the message reads `Scanning your library…` until the scan completes (check with a large library or slow filesystem).

**M8 Viewer navigates only within filtered items** — REQ-21

- Select `Videos only`; open the first video tile → viewer opens the video; metadata ends `1 / 2`.
- Press `→` → other video, `2 / 2`; press `→` again → wraps, `1 / 2`; press `←` → wraps back, `2 / 2`. No image ever appears; video controls/autoplay still work.
- Close with `Esc`; select `Images only`; open an image → arrows cycle only through the 3 images (`1 / 3` … `3 / 3`).
- Select `Videos only` and search for one video's name → viewer shows `1 / 1` and prev/next buttons are hidden.

**M9 Rescan and Rebuild preserve the filter and cover the whole library** — REQ-15, REQ-22

- Select `Videos only`; add a new video file to the library folder; click `Rescan`.
- During the scan, status progress appears (existing behaviour). After completion, filter is still `Videos only`; grid shows all 3 videos including the new one; no images; count reads `3 of 6`.
- Select `Images only`; click `Rebuild thumbnails` and confirm → progress totals count every library item (`6 / 6`), not just the 3 filtered images; after completion the filter and grid remain `Images only`.
- Select `Videos only`, remove a video file, click `Rescan` → the removed video disappears and the count updates; if it was the last video, `No videos found in <root>.` appears.

**M10 Rapid filter changes show only the latest selection** — REQ-20

- In DevTools, throttle the network (e.g. Slow 4G); quickly select `Images only`, then `Videos only` before the first response returns.
- Final grid shows only the 2 videos; count `2 of 5`; the earlier response does not overwrite the grid.

## Traceability

| Requirement | Covered by |
| --- | --- |
| REQ-01 | T9, M1 |
| REQ-02 | T1, T4 |
| REQ-03 | T4, T5, T7 |
| REQ-04 | M1, M4 |
| REQ-05 | M2, M3, M4 |
| REQ-06 | M2, M3 |
| REQ-07 | T1, T3, T4, T7 |
| REQ-08 | T1, T4, T7 |
| REQ-09 | T4, M1, M3 |
| REQ-10 | T4, M2, M3 |
| REQ-11 | T3, T5, M6 |
| REQ-12 | T3, T5, M6 |
| REQ-13 | M1, M3 |
| REQ-14 | M2, M3, M6, M7 |
| REQ-15 | T8, M9, existing `test_rebuild_endpoint` |
| REQ-16 | T2, T6 |
| REQ-17 | M5 |
| REQ-18 | M6 |
| REQ-19 | M7 |
| REQ-20 | M10 |
| REQ-21 | M8 |
| REQ-22 | T8 (server side), M9 (UI) |
