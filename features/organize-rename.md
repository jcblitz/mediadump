# Feature: Organize — rename, move to folders, undo

**Summary:** Curate the library from inside the viewer so its organization lives on disk. Files can be renamed to descriptive names, moved into category folders, renamed in bulk from one base phrase, and every rename/move can be undone. The filesystem is the source of truth: operations are real renames, the index follows in place, and an existing file is never overwritten.

## Decisions

| # | Decision | Choice |
| --- | --- | --- |
| D1 | Categories | Real folders under the library root, managed by the app. No tags or in-file metadata. |
| D2 | Naming | Descriptive names, not dates. Free text is normalized (lowercase words joined by `-`); the extension never changes. |
| D3 | Companion files | Same-base-name files in the same folder (`.MOV`, `.AAE`, …) are listed in a checkbox that is ticked by default; the user can opt out per operation. |
| D4 | Bulk renaming | One base phrase plus zero-padded numbering (`beach-01.jpg`), with a server-computed preview. |
| D5 | Undo | Every operation is journaled per file with a shared batch id in the `ops` table of `--cache/index.db`; Undo walks batches newest-first. |
| D6 | Index identity | Rename/move updates `rel_path`/`name` in place; `id` and `thumb_key` are unchanged, so cached thumbnails stay valid. |
| D7 | API | JSON POSTs; errors carry `{"error": msg}` plus `suggested` (rename conflict) or `conflicts` (move/undo). |

## Behaviour

### Descriptive names

- Normalization: lowercase → NFC → every run of characters that are not Unicode letters/digits becomes `-` → trim leading/trailing `-`. `"White Sandy Beach, Summer!"` → `white-sandy-beach-summer`. Empty result → 400.
- A pasted name ending in the file's own extension has it stripped first (`beach.jpg` → `beach`).
- The extension is kept as-is (including case); the whole filename must be ≤ 255 bytes.
- Conflict (case-insensitive, excluding the unit's own current names) → 409 with `suggested` = next free `base-2`, `base-3`, …. Nothing is renamed.
- Renaming to the current name → 400.

### Companion files

- A companion is any non-hidden regular file in the same folder whose base name matches case-insensitively (indexed or not, so `.AAE` is covered).
- With the checkbox on, the unit is the item plus its companions; each member keeps its own extension. With it off, only the item changes.
- `GET /api/items/<id>/companions` lists companion names for the dialog.

### Bulk naming

- Units are selected items in displayed order; an item already claimed as a companion of an earlier unit is skipped when the checkbox is on.
- Targets are `<base>-<nn>`, width `max(2, digits(unit count))`. If a candidate exists in that folder (existing files minus the batch's own sources, plus planned names), the number is incremented until free.
- `dry_run: true` returns the full `files` plan (companions included) without touching disk.

### Moving

- `folder` is relative to the library root: whitespace and empty segments are dropped; `.`/`..`, hidden segments, `.`-prefixed names, `:` and NUL are rejected; empty means the top level. Nested folders are created.
- Same folder as the source → 400. A name collision in the target folder (including duplicates inside the batch) aborts the whole batch with 409 `conflicts`; nothing moves. No auto-renaming on move.

### Undo

- Undo takes the latest batch with `undone = 0`, moves every file back to its old path (recreating missing parent folders), updates index rows, marks the batch undone. Repeating walks further back.
- Missing current file or an occupied old path → 409, nothing changed. No history → 404.

### Safety and concurrency

- All file moves go through one two-phase primitive: precheck → rename sources to hidden `qiv-tmp-*` names in their own folder → rename temps to targets → roll back on failure. Case-only renames and swaps within a batch are safe. Cross-volume moves are rejected.
- `Library.fs_lock` serializes scan/rebuild jobs with file operations; organize requests return 409 `{"error": "busy"}` while a job is running.
- Status codes: 400 validation, 404 unknown item/missing file/nothing to undo, 409 conflict/busy.

## API

| Route | Body | Success |
| --- | --- | --- |
| `GET /api/items/<id>/companions` | — | `{"files": [...]}` |
| `POST /api/items/<id>/rename` | `{"name", "companions"=true}` | `{"files": [{"from", "to"}]}` |
| `POST /api/items/<id>/move` | `{"folder", "companions"=true}` | `{"files": [...]}` |
| `POST /api/organize/rename` | `{"ids", "base", "companions"=true, "dry_run"=false}` | `{"files": [...]}` (plan when `dry_run`) |
| `POST /api/organize/move` | `{"ids", "folder", "companions"=true}` | `{"files": [...]}` |
| `POST /api/organize/undo` | `{}` | `{"files": [...]}` |

`GET /api/items` gains a `folder` parameter (exact folder match) and returns `folders` (sorted non-empty folders holding items); `q` matches `rel_path` so folder names are searchable. `GET /api/status` gains `undo_count`: files in the newest undoable batch (0 when none).

## UI

- Header: folder select, **Select** toggle, **Undo** button (shown when `undo_count > 0`), selection bar (count, Select all, Clear, Name…, Move…, Done).
- Lightbox: **Rename** (`R`) opens an inline editor with live `Saves as:` preview, companion checkbox, and inline errors; a 409 offers `Use <suggested>`. `Esc` cancels the editor without closing the viewer. **Move…** opens the folder dialog.
- Bulk **Name…** dialog: base input, companion checkbox, debounced dry-run preview, Apply. Bulk **Move…** uses the same folder dialog. Existing folders are offered via a datalist.
- Error toasts for failed operations (e.g. busy); selection and folder filter are pruned/reset when items or folders disappear.

## Acceptance checklist

Automated: `python3 -m unittest discover -s tests -v` — `tests/test_organize.py` (normalize, rename, companions, move, bulk, undo, folder query, busy lock) and `OrganizeServerTest` in `tests/test_server.py` (endpoints, errors, busy scan, static controls).

Manual (temporary library with images, a video, and a same-stem `.jpg` + `.MOV` + `.AAE` set):

1. Viewer → Rename: type `White Sandy Beach, Summer!` → preview `white-sandy-beach-summer.jpg`; companion checkbox lists `.MOV`/`.AAE`; save → files renamed on disk, preview still loads.
2. Rename another item to the same phrase → conflict message with `Use white-sandy-beach-summer-2`.
3. Move to `Travel/2024` → folder created, folder menu lists it, searching `travel` finds the item.
4. Select two items → Name… `beach` → preview `beach-01.jpg`, `beach-02.jpg` → apply; unticking companions leaves them untouched.
5. Undo steps back through each change (count updates, files restored); reload the page — Undo is still available.
6. While a rescan is running, rename/move reports that another operation is in progress and changes nothing.
7. Folder filter, kind filter, and search combine; counts read `shown of total`.
