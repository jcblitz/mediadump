# quick-imageview

A local photo and video viewer for a folder of media downloaded from your phone. A small Python server (standard library only) indexes the folder and serves a browser-based gallery with a zoomable thumbnail grid, filename and folder search, and a full-screen viewer where items can be renamed, moved into category folders, and renamed in bulk.

## Requirements

- macOS (uses the built-in `sips` tool for HEIC and image thumbnails)
- Python 3
- `ffmpeg` and `ffprobe` on your `PATH` (e.g. `brew install ffmpeg`)

## Run it

```bash
python3 server.py --root ~/Pictures/Phone
```

The browser opens at <http://127.0.0.1:8765>. Subfolders are included automatically.

| Option | Default | Meaning |
| --- | --- | --- |
| `--root PATH` | (required) | Folder to scan, recursively |
| `--port N` | `8765` | Port on 127.0.0.1 |
| `--cache PATH` | `<root>/.quick-imageview` | Where the index and thumbnails are stored (a hidden folder inside the library folder, so the cache travels with it) |
| `--no-open` | off | Don't open the browser automatically |

The server only listens on `127.0.0.1`, so it is not reachable from other machines.

## Using it

- **Zoom slider** (header): makes tiles larger (fewer per screen) or smaller (more per screen). The setting is remembered.
- **Search**: filters by filename and folder path as you type.
- **Folder**: narrows the gallery to one folder (folders holding items are listed), so category folders can be browsed directly.
- **Sort**: newest first, oldest first, or name A–Z.
- **Rescan**: looks for added, changed, or removed files. A scan also runs automatically on startup; unchanged files are skipped, so later starts are fast.
- **Rebuild thumbnails**: clears the thumbnail cache and regenerates every thumbnail with a progress bar.
- **Open an item**: click a tile. `←` / `→` move between items, `Esc` (or clicking the backdrop) closes, and videos have normal playback controls. Thumbnails load as you scroll; the grid renders only what is near the viewport, so large libraries stay responsive.
- **Rename**: in the viewer click **Rename** (or press `R`), type a descriptive name such as `White Sandy Beach, Summer!`, and check the preview (`white-sandy-beach-summer.jpg`) before saving. Names are normalized to lowercase words joined by hyphens; the extension never changes. `Enter` saves, `Esc` cancels. If the name is taken, a free numbered name is offered. Files sharing the base name (a Live Photo's `.MOV`, an `.AAE` edit sidecar, …) are listed in a ticked checkbox so they can be renamed along with it.
- **Move**: **Move…** in the viewer or for a selection moves files into a folder inside the library (`Travel/2024`); new folders are created as needed. Existing files are never overwritten.
- **Name selected**: click **Select**, tick items, then **Name…** to rename them from one base phrase. They are numbered `beach-01.jpg`, `beach-02.jpg`, … with a before→after preview; existing names are skipped.
- **Undo**: every rename and move is journaled and grouped, and the **Undo** button in the header steps back through them (until the cache directory is cleared).

## How it works

- `--cache/index.db` is a SQLite index of the library (path, capture date, size, duration, thumbnail key).
- Thumbnails (640 px JPEG) are generated on first view with `sips` for images and `ffmpeg` (a frame from the video) for videos, then cached in `--cache/thumbs`. HEIC/HEIF originals are shown in the viewer via a cached 2560 px JPEG preview.
- Each thumbnail's cache key includes the file's path, size, and modification time, so an edited file automatically gets a new thumbnail.
- Capture date for sorting is taken from embedded metadata when present, otherwise from a date in the filename (e.g. `IMG_20240704_123456.jpg`), otherwise the file's modification time.
- Renames and moves are real file operations on disk. The index row is updated in place, keeping the item's `id` and thumbnail key, so thumbnails are not regenerated. Each operation is recorded in the `ops` table of `--cache/index.db`, which powers **Undo** (taken from the newest batch first). Organize operations are rejected while a scan or thumbnail rebuild is running.

## Supported files

- Images: `.jpg .jpeg .png .gif .webp .heic .heif`
- Videos: `.mov .mp4 .m4v`

Hidden files and folders (names starting with `.`) are ignored.

## Limitations

- Videos are streamed as-is (no transcoding). HEVC/H.265 `.mov` files play in Safari; other browsers may not decode them.
- Companion files are recognized only by sharing a base name in the same folder (no Live Photo pairing by metadata).
- Files renamed or moved outside the app show up on the next scan as a removed item plus a new one; undo history then refers to files that changed.
- No tags, ratings, captions, embedded-metadata editing, RAW files, or albums; extensions and capture dates are never changed.
- No deletion, and files cannot be moved outside the library folder or across volumes.
- The folder is not watched in real time — use **Rescan** after adding files (or restart the app).

## Development

```bash
python3 -m unittest discover -s tests -v
```

Tests generate small media fixtures with `ffmpeg`/`sips` in temporary directories.

| File | Purpose |
| --- | --- |
| `server.py` | CLI, HTTP server, API routes, Range streaming, background jobs |
| `library.py` | SQLite index, scan/reconcile, metadata probing, search/sort |
| `thumbs.py` | Thumbnail and preview generation/cache |
| `static/` | Browser UI (HTML/CSS/JS, no build step) |
| `tests/` | Unit and HTTP integration tests |
