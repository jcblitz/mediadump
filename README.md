# quick-imageview

A local photo and video viewer for a folder of media downloaded from your phone. A small Python server (standard library only) indexes the folder and serves a browser-based gallery with a zoomable thumbnail grid, filename search, and a full-screen viewer.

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
| `--cache PATH` | `~/.cache/quick-imageview` | Where the index and thumbnails are stored |
| `--no-open` | off | Don't open the browser automatically |

The server only listens on `127.0.0.1`, so it is not reachable from other machines.

## Using it

- **Zoom slider** (header): makes tiles larger (fewer per screen) or smaller (more per screen). The setting is remembered.
- **Search**: filters by filename as you type.
- **Sort**: newest first, oldest first, or name A–Z.
- **Rescan**: looks for added, changed, or removed files. A scan also runs automatically on startup; unchanged files are skipped, so later starts are fast.
- **Rebuild thumbnails**: clears the thumbnail cache and regenerates every thumbnail with a progress bar.
- **Open an item**: click a tile. `←` / `→` move between items, `Esc` (or clicking the backdrop) closes, and videos have normal playback controls. Thumbnails load as you scroll; the grid renders only what is near the viewport, so large libraries stay responsive.

## How it works

- `--cache/index.db` is a SQLite index of the library (path, capture date, size, duration, thumbnail key).
- Thumbnails (640 px JPEG) are generated on first view with `sips` for images and `ffmpeg` (a frame from the video) for videos, then cached in `--cache/thumbs`. HEIC/HEIF originals are shown in the viewer via a cached 2560 px JPEG preview.
- Each thumbnail's cache key includes the file's path, size, and modification time, so an edited file automatically gets a new thumbnail.
- Capture date for sorting is taken from embedded metadata when present, otherwise from a date in the filename (e.g. `IMG_20240704_123456.jpg`), otherwise the file's modification time.

## Supported files

- Images: `.jpg .jpeg .png .gif .webp .heic .heif`
- Videos: `.mov .mp4 .m4v`

Hidden files and folders (names starting with `.`) are ignored.

## Limitations

- Videos are streamed as-is (no transcoding). HEVC/H.265 `.mov` files play in Safari; other browsers may not decode them.
- No Live Photo pairing, RAW files, date/folder filters, metadata search, editing, or albums.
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
