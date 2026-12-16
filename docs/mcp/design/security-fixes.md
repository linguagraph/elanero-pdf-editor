# MCP security fixes: #1003 to #1006, and the B2 web budget

**Status: approved by the owner (recommended answers accepted); implementation per the slice plan.**

Stage issue: [#884](https://github.com/linguagraph/elanero-pdf-editor/issues/884) (M6). Items #1003 to
#1006 are findings of the M6.1 security review (`docs/mcp/security-review.md`, merged in #1007). B2 is
the web port of the per-call result budget that [m6-followups.md](m6-followups.md) 3.5 approved as
"yes, web port later". Plan: [../plan.md](../plan.md) (M6.1 line 162).

Each section gives the verified status on `origin/main` (55d9a4a2, 2026-12-16), the design, the slice
plan, the tests and where they run, and the risks. The decisions this note makes, and the questions for
the owner, are collected in sections 6 and 7.

Production line counts exclude tests, fixtures and generated files, as AGENTS.md says. Every slice is
one PR, far under the 400-line cap.

## 1. #1003: a whole-document walk holds the engine lock

### 1.1 Verified status

- **`_walk` holds the lock for the whole walk.** `mcp/list_tools.py:51` takes `entry.session.lock`
  once, and the `while` loop at `:52-59` runs inside it until `LIST_LIMIT` rows are found or the page
  list ends. A page with no rows adds nothing, so `list_annotations` or `list_redaction_marks` on a
  10,000-page document with few annotations reads every page (`engine_page(index).annotations()`,
  `:90`, `:109`) in one lock window. There is no cancel check.
- **`get_text` holds the lock for up to 20 pages.** `mcp/read_tools.py:201` takes the lock, and the loop
  at `:202-210` builds up to `TEXT_PAGE_LIMIT = 20` page indexes (`:31`) inside it. Each page is a text
  extraction with character boxes (`services/text.py:174-175`). No cancel check. The issue cites
  `:201-220` as "the search walk"; on main those lines are `get_text`.
- **`search` already takes the lock per page.** `read_tools.py:232-237` opens one lock window per page
  and checks the undo version inside it (design 908-1 and 908-2). It has no cancel check either.
- **`get_page_info` holds the lock for up to 200 pages** (`read_tools.py:169-185`, `PAGE_INFO_LIMIT`
  at `:30`): a `page()` load and a `page_label()` each. Not cited in the issue, same shape.
- **Why it matters.** `ENGINE_LOCK` is one process-wide `RLock` (`core/engine_lock.py:18`). In live
  mode (M4.3) the window's session is adopted by the MCP table (`mcp/handles.py:103-117`), so a long
  walk freezes the window's rendering and editing until it ends.
- **The cancel token is there.** Every handler gets `ctx.token` (`mcp/core.py:103`), a
  `CancelToken` whose `check()` raises `Cancelled` (`core/jobs.py:21-34`), which `map_exception` turns
  into `CANCELLED` (`mcp/errors.py:145-146`). The read tools never call it.
- **Not page walks.** `_flat` (`list_tools.py:64-71`, for attachments and form fields) and
  `get_outline` (`read_tools.py:327-328`) make one engine call that returns a whole list. They cannot
  be split per page without new engine methods, and they are out of this issue's scope.

### 1.2 Design

1. **One lock window per page, as search does.** `_walk`, `get_text` and `get_page_info` read the undo
   version once, before the page list (as `search` at `read_tools.py:227`). The loop then takes the lock
   for one page at a time. Inside each window the version is checked first, and a change raises
   `STALE_CURSOR` with no partial rows (the search rule, 908-2). The budget (`_Budget.take`) and row
   shaping run outside the lock. The cursor is issued with the version the walk started with
   (`_next(..., version)`), so a resumed call is checked against the same version.
2. **A cancel check between pages.** `ctx.token.check()` runs before each page's lock window, in
   `_walk`, `get_text`, `get_page_info` and `search`. A cancel raises `CANCELLED` (decision D2).
3. **Nothing else changes.** Not the row caps, the budget, the cursor format, or the results of a
   walk that no edit and no cancel interrupts.
4. **What stays in one window.** One page's fetch (a page with 100,000 annotations is still one call),
   and the `_flat` and `get_outline` engine calls. Question Q1.

### 1.3 Slice 1003-1 (one PR, about 45 production lines)

- `mcp/list_tools.py`: `_walk` per-page windows, version check, cancel check (about 20 lines).
- `mcp/read_tools.py`: the same in `get_text` and `get_page_info`, and the cancel check in `search`
  (about 25 lines). A small shared helper, `_page_window(ctx, entry, version)`, a context manager that
  checks the token, takes the lock and checks the version, keeps the four loops alike.

### 1.4 Tests and where they run

All in `tests/mcp/test_lock.py`, next to `test_a_long_search_gives_the_engine_lock_back_between_pages`
(`:135`). The file is `desktop_only` (`:20`), because `pdfeditor.mcp` does not ship to the web.
Desktop pytest: Windows on PRs, Linux nightly.

| Test | Fails on main because |
|---|---|
| `list_annotations` over a multi-page document: a second thread, started from a fetch hook on page 1, acquires `ENGINE_LOCK` before page 2 is read. Same for `get_text` and `get_page_info`. | the lock is held across pages, so the thread waits until the walk ends |
| A cancel set from the fetch hook after page 1 gives `CANCELLED`, and page 2 is never fetched. Same for `get_text`, `get_page_info` and `search`. | no token check, so the call returns rows |
| A command executed between page 1 and page 2 (from the hook, on another thread) gives `STALE_CURSOR` and no rows. Same for `get_text`. | the walk holds the lock, so the edit cannot run in the middle; with windows and no check it would mix versions |
| A cursor from an uninterrupted `list_annotations` walk resumes and returns every row once, in order (the existing walk tests in `test_read_lists.py` still pass). | regression guard, passes on main |

### 1.5 Risks

- **More lock traffic.** One acquire per page instead of one per call. An uncontended `RLock` acquire is
  microseconds; a 10,000-page walk adds milliseconds. The M6.4 budgets run nightly.
- **More `STALE_CURSOR` in live mode.** A user editing while an agent lists will now get the edit in
  between and the agent a `STALE_CURSOR`. That is the intended trade (search has done it since 908).

## 2. #1004: the text index cache is bounded by page count, not size

### 2.1 Verified status

- `TextIndexCache.__init__(self, session, max_pages=300)` (`services/text.py:160`). The eviction loop
  counts entries only (`:179-180`).
- **Cost per character, measured.** A `PageTextIndex` holds one `IndexedChar` (a frozen dataclass with
  a `Rect`) per character, plus `text` and `line_rects` (`:34-54`). With `tracemalloc` on 100,000
  `IndexedChar`s on this machine: about 277 bytes per character. A dense 5,000-character page is
  about 1.4 MB, so 300 such pages are about 420 MB. A hostile page with 1,000,000 characters is about
  280 MB by itself.
- **Who uses it.** The desktop view (`ui/view/document_view.py:166`), each MCP handle
  (`mcp/handles.py:98`, `:113`), the self-test (`selftest.py:56`) and the web text calls, which build a
  fresh cache per call (`webapi/text.py:70`, `:122`). `services/text.py` ships to the web.
- **Up to 8 MCP handles** (`max_docs = 8`, `mcp/__init__.py:35`), each with its own cache.

### 2.2 Design

1. **Bound by characters.** A new keyword, `max_chars: int = MAX_CACHED_CHARS`, next to `max_pages`.
   The cache keeps a running total of `len(index)` over its entries. After an insert it drops
   least-recently-used entries while the total is over `max_chars` or the count is over `max_pages`.
   Characters, not measured bytes: `len(index)` is exact and free, and the bytes per character are
   close to constant (decision D3).
2. **`MAX_CACHED_CHARS = 1_000_000`**, about 280 MB at the measured cost. An ordinary page has 2,000 to
   4,000 characters, so this still holds about 300 ordinary pages: the desktop's behaviour does not
   change for ordinary documents.
3. **The newest entry is always kept**, even when it alone is over the budget, so `get` returns what it
   built and a second `get` of the same page in one call does not rebuild it. Everything older is
   dropped first.
4. **MCP handles pass a smaller budget**, `MCP_TEXT_CACHE_CHARS = 250_000` per handle (about 70 MB,
   about 560 MB for 8 handles), from `mcp/handles.py` (decision D4, question Q2).
5. **A replaced entry is subtracted.** A page whose revision changed replaces its old entry, and the
   total is adjusted, so the count never drifts. `clear()` resets the total.

### 2.3 Slice 1004-1 (one PR, about 30 production lines)

- `services/text.py`: `MAX_CACHED_CHARS`, `max_chars`, the running total and the eviction (about 25).
- `mcp/handles.py`: `MCP_TEXT_CACHE_CHARS` passed at `:98` and `:113` (about 5).

### 2.4 Tests and where they run

In `tests/services/test_text_search.py` (not `desktop_only`, no pikepdf or pypdfium2 import), so they run
in desktop pytest and in web-pytest under Pyodide.

- With `max_chars` set to 2.5 pages' worth on a multi-page fixture, reading pages 0 to 4 leaves at most
  2 entries, and the total stays under the budget. Fails on main: no `max_chars` keyword.
- A page longer than the budget alone is kept as the only entry, and a second `get` returns the same
  object (no rebuild).
- After an edit that bumps one page's revision, re-reading it replaces the entry and the total equals the
  sum of the entries' lengths.
- `max_pages` still applies when pages are short (the existing behaviour).

One desktop-only test in `tests/mcp/test_handles.py` checks that a handle's cache has
`max_chars == MCP_TEXT_CACHE_CHARS`.

### 2.5 Risks

- **One huge page is still built.** The cache bounds what is kept, not what one extraction costs. A page
  with 10 million characters is extracted in full by `PageTextIndex`. That needs an engine-side cap on
  characters per page, with its own refusal; question Q3.
- **Cache misses on dense documents.** A search over a document of dense pages now re-extracts more
  often. That costs time, not correctness. The cold-cache benchmark (`tests/benchmarks/test_benchmarks.py:59`)
  is unaffected.

## 3. #1005: no decompression cap on images read from a path

### 3.1 Verified status

- **The desktop platform has no image caps.** `PlatformCapabilities.max_image_bytes` and
  `max_image_pixels` default to `None` (`model/platform.py:29-30`); only the web sets them
  (`webapi/platform.py:33-34`, 50 MiB and 25 MP from `webapi/limits.py:62-63`).
- **The MCP image paths.** Three action tools read an image from a path: `annotations_create`
  (`image_path`, `mcp/catalogue.py:609`), `marks_watermark` (`spec.image_path`, `:739`) and
  `pages_insert_image` (`data_path`, `:768-772`). `merge_files` also takes image files as sources
  (`services/assembly.py:173-177`).
- **The byte cap exists; the pixel cap does not.** `decode_action_args` reads each path with
  `max_bytes=MAX_PATH_BYTES`, 64 MiB (`mcp/decode.py:26`, `:50`). Nothing checks the declared pixels.
  A small PNG can declare tens of thousands of pixels each way.
- **Platform caps would not reach two of the three paths.** `check_image` (`actions/images.py:15-39`),
  which reads the platform caps, is called only for image stamps (`actions/comment_tools.py:408`) and
  content edits (`actions/content.py:232`, `:284`). `marks.watermark` (`actions/marks.py:91-105`) and
  `pages.insert_image` (`actions/pages.py:252-256`) never call it. The web checks its watermark picture
  in the job layer (`webapi/jobs.py:187-203`), not in the action.
- **What does stop a bomb today.** Pillow's own check in `probe_image` (`services/image_input.py:33-38`)
  raises above twice `Image.MAX_IMAGE_PIXELS`, about 179 MP. Only the stamp path calls it. Below that, or
  on the other paths, MuPDF decodes the whole image (`engine/mupdf/pages.py:192-196`, `convert_to_pdf`):
  179 MP at 4 bytes a pixel is about 716 MB in one call, under the engine lock.
- **The platform flags are process-wide.** `platform.current()` (`model/platform.py:38-40`) is one value
  for the process. In live mode the MCP server runs in the window's process, so a desktop cap would also
  refuse images that a user adds by hand.
- **Merge image sources** are capped only at `MAX_FILE_BYTES`, 512 MiB (`mcp/service_tools.py:255`,
  `mcp/handles.py:30`), and read whole (`assembly.py:174`).

### 3.2 Design

1. **Enforce in the MCP layer, not in the desktop platform flags** (decision D5). The issue suggests
   setting the desktop `PlatformCapabilities`. That would not close the issue (watermark and insert-image
   never read the flags) and would change the desktop app for users who add their own large scans. The
   threat is a file chosen by a model, so the check sits where the MCP reads the file.
2. **A table of image path fields.** `mcp/decode.py` gets `IMAGE_PATH_FIELDS = {("annotations.create",
   "image"), ("marks.watermark", "spec.image"), ("pages.insert_image", "data")}`. After a path in that
   table is read (`:50`), `_check_image_pixels(blob)` probes the header with `probe_image` and refuses
   when `width * height > MAX_PATH_IMAGE_PIXELS`, or when Pillow's own bomb check fires. Nothing is
   decoded: `probe_image` reads the header only (`image_input.py:3-6`). An unreadable header is left to
   the action, which already refuses it, so the error text does not change for that case.
3. **The limits** (decision D6): `MAX_PATH_IMAGE_PIXELS = 40_000_000`, the same as `MAX_EXPORT_PIXELS`
   (`mcp/service_tools.py:44`), so any page image the MCP exports can be added back. About 160 MB
   decoded. The byte cap stays `MAX_PATH_BYTES`, 64 MiB.
4. **The refusal: `FILE_TOO_LARGE`, reason `image_pixels`** (decision D7). No new code: `ALL_CODES`, the
   generated tool docs and the guide's error table do not change. It is not retryable.
5. **Merge image sources get the same checks.** In `merge_files`, before any work: an image source
   (`assembly.is_image`) is held to `MAX_PATH_BYTES` instead of `MAX_FILE_BYTES`, and its header is
   probed from the file. A new `probe_image_file(path)` in `services/image_input.py` opens the path with
   Pillow (header only, no full read). The same refusal applies. The merge's `_source_check`
   (`service_tools.py:433-443`) probes the image again when merge reads it (`check(source, None)`), so a
   file swapped after the first check is caught; that needs the bytes, so `assembly.merge` passes the
   `picture` it already read (`assembly.py:174-176`) through a new optional argument of the check. This
   keeps the probe on the bytes that are inserted.
6. **The desktop app does not change.** No `PlatformCapabilities` value changes, so the window, the
   desktop dialogs and the web build behave as before.

### 3.3 Slice 1005-1 (one PR, about 75 production lines)

- `services/image_input.py`: `probe_image_file` (about 12 lines).
- `mcp/decode.py`: `IMAGE_PATH_FIELDS`, `MAX_PATH_IMAGE_PIXELS`, `_check_image_pixels` and its call
  (about 30 lines).
- `mcp/service_tools.py`: the image-source byte and pixel checks in `merge_files` and `_source_check`
  (about 20 lines).
- `services/assembly.py`: pass the image bytes to the check (about 8 lines). `SourceCheck`'s type gains an
  optional `bytes` argument (`assembly.py:41`); the other callers, the desktop Combine job
  (`ui/combine_controller.py:89`) and the web merge job (`webapi/jobs.py:742`), pass no check and are
  unaffected.
- `docs/guide/mcp.md`: one line, "an image file over 40 million pixels is refused".
- After slice 1006-1 merges, because both change `merge_files` (decision D11).

### 3.4 Tests and where they run

- **Header-only bomb fixtures, built in the test.** A PNG whose IHDR declares 8,000 by 6,000 pixels (48 MP)
  and whose IDAT holds a few bytes. The check refuses on the header, so the file never has to decode, and
  the test needs no large file. A second one at 6,000 by 6,000 (36 MP), under the cap, with a valid IDAT
  built from one compressed row repeated (a few kilobytes).
- `tests/mcp/test_action_tools.py` (desktop pytest, `desktop_only`): for each of `annotations_create`,
  `marks_watermark` and `pages_insert_image`, the 48 MP file gives `FILE_TOO_LARGE` with reason
  `image_pixels`, the undo version is unchanged, and a spy engine shows no image call. Fails on main: the
  call reaches the engine.
- `tests/mcp/test_assembly_tools.py` (`desktop_only`): `merge_files` with a 48 MP image source is refused
  before any engine open and writes no file; an image source over 64 MiB is refused with `FILE_TOO_LARGE`.
  Fails on main.
- The 36 MP image is accepted by `pages_insert_image`, then the edit is saved, reopened, and the file
  opens in pikepdf and renders in pypdfium2 (round-trip rule), with those two checks recorded by
  `tests.hostcheck.record` under a `@host_check`, not imported at module level. `desktop_only` because it
  goes through `pdfeditor.mcp`.
- `tests/services/test_image_input.py` (desktop and Pyodide): `probe_image_file` on a path gives the same
  probe as `probe_image` on its bytes, and raises `ImageTooManyPixels` past Pillow's limit.

### 3.5 Risks

- **A real large scan is refused by the agent.** A 600 dpi A3 scan is about 70 MP. The user can still add
  it in the app. The message says why.
- **Header lies.** A header that declares few pixels but a stream that decodes to more is not caught by a
  header probe. MuPDF decodes to the declared size and fails on extra data, so the declared size is the
  bound that matters.
- **The web's `pages.insert_image` path.** The web job layer checks the watermark picture
  (`webapi/jobs.py:187-203`) but this note did not verify a pixel check for the web's insert-image job.
  That is outside the MCP scope; it is listed as question Q4.

## 4. #1006: merge_files checks each source but not the total

### 4.1 Verified status

- `merge_files` checks each source against `MAX_FILE_BYTES`, 512 MiB (`mcp/service_tools.py:253-257`,
  `mcp/handles.py:30`). Up to `MAX_MERGE_SOURCES = 100` sources (`mcp/catalogue.py:95`, `:494`). Nothing
  sums them: 100 sources may total 50 GiB.
- The merged document is built in memory under `ENGINE_LOCK` (`service_tools.py:263-276`), copied to
  bytes by `out.to_bytes()` (`:274`), and reopened to verify (`_write_verified`, `:278`). The output is
  held about three times at its peak.
- **The 1 GiB budget** is `ServerConfig.max_total_bytes = 1 << 30` (`mcp/__init__.py:36`), the total
  of the open handles, checked by `HandleTable._victims` (`mcp/handles.py:155-174`). It is reachable
  from a handler as `ctx.core.config.max_total_bytes` (`mcp/core.py:155`).
- Source sizes come from `path.stat()` before the open (`service_tools.py:255`). The file can grow
  between the stat and the open; `_source_check` rechecks the path (`:439`) but not the size.

### 4.2 Design

1. **Sum the sizes before any work.** The loop at `:253-257` adds each `st_size` into a total. Past
   `ctx.core.config.max_total_bytes` it raises `FILE_TOO_LARGE` with reason `merge_total`, before the
   replace gate (so the user is never asked about a merge that will be refused) and before any engine
   call.
2. **The budget is the server's open budget**, not a new constant, so `--mcp` configuration and tests
   move both together. It does not subtract the open handles' sizes (decision D8, question Q5): a merge
   opens no handle and frees its sources as it goes.
3. **A size recheck at the open.** `_source_check` keeps a running total of `path.stat().st_size` as
   each source is opened by merge, and refuses the same way past the budget. This closes the window
   between the first stat and the open at the cost of one `stat` per source.
4. **No other change**: the per-source cap, the order and the output stay the same.

### 4.3 Slice 1006-1 (one PR, about 20 production lines)

- `mcp/service_tools.py`: the total in `merge_files` and the running recheck in `_source_check`.
- `docs/guide/mcp.md`: one line, "merge_files refuses sources that total more than 1 GiB".

### 4.4 Tests and where they run

In `tests/mcp/test_assembly_tools.py` (`desktop_only`), desktop pytest.

- With `ServerConfig(max_total_bytes=...)` set just under the sum of two fixtures, `merge_files` gives
  `FILE_TOO_LARGE` with reason `merge_total`, no output file exists, and a spy engine shows no open.
  Fails on main: the merge runs.
- With the budget just over the sum, the merge succeeds (existing round-trip test stays green).
- A source that grows after the first stat (the test appends bytes from the check hook of the first
  source) is refused at its open.
- An existing output file plus an over-budget merge refuses without asking the user (no
  `NeedConfirmation`).

### 4.5 Risks

- **Sizes are not memory.** A small PDF can expand when merged (shared resources copied per page). The
  sum bounds the common case, ten large files, which the issue reports. The output size is not checked
  separately; question Q5 notes it.

## 5. B2: the per-call result budget on the web

### 5.1 Verified status

- **The desktop budget.** `RESULT_CHAR_BUDGET = 50_000` and `_Budget` (`mcp/read_tools.py:34`,
  `:129-151`), used by `_walk` and `_flat` (`list_tools.py:50-54`, `:69`), `get_page_info` (`:186`),
  `search` (`:231`, `:247`) and `get_outline` (`:343`). Merged as slice B1.
- **The web handlers are hand-written, not generated.** `web/app/src/webmcp/readTools.ts` (287 lines)
  holds the handlers. Only the schemas and descriptions are generated, into `tools.generated.ts`, by
  `scripts/make_web_mcp_tools.py` from `tools.json`. The task brief said the handlers are generated;
  they are not.
- **The web rows are windowed by count only.** `windowOf` (`readTools.ts:44-57`) slices `limit` items
  from the cursor's `i`. Every list tool uses it with `LIST_LIMIT = 200` (`:19`) or `PAGE_LIMIT = 200`
  (`:16`). `get_text` already has its 50,000-character limit (`:18`, `:104-119`).
- **The web descriptions already promise the budget.** The generator keeps "fewer when entries are long"
  (`tools.generated.ts:1397`, `:1431`), but the handlers never return fewer. It strips the 1,024-character
  cut note for the web (`make_web_mcp_tools.py:161`), and the web handlers do not cut strings.
- **The web RPCs are shared with the app.** The handlers call `session.pages`, `session.outline`,
  `comments.list`, `redaction.list`, `content.objects` and `attachments.list`, the same RPCs the app's
  panels use. Those replies are bounded by entry count (`webapi/actions.py:242`, `:281`), not by string
  length. A `comments.list` row is a whole thread, a comment and all its replies (`:313-327`).
- **No SharedArrayBuffer, engine in workers.** The handlers run on the main thread and only await RPCs
  (`readTools.ts:1-4`), which is what makes a TypeScript budget possible without engine work on the main
  thread.

### 5.2 Design

1. **The budget lives in the TypeScript handler** (decision D9). The rows the agent receives are shaped
   in `readTools.ts` (for example `getPageInfo` builds `{index, number, label, ...}` at `:77-88`), so
   only there can the cost of the row as sent be measured. An engine-side budget in `pdfeditor.webapi`
   would need new MCP-only parameters on RPCs the panels share, a regenerated `rpc/generated.ts`, and
   would still measure a different shape from the one sent.
2. **`RESULT_CHAR_BUDGET = 50_000`**, the desktop number. A row costs `JSON.stringify(row).length`, the
   row as returned. The first row of a call is always taken; a row that does not fit ends the call and
   the cursor resumes at it. Same rule as `_Budget`.
3. **One helper.** `windowOf` gains the budget: it takes rows from `i` while the count is under `limit`
   and the next row fits. The handlers that map items to rows after windowing (`getPageInfo`,
   `getOutline`, `search`) map first, lazily, so the budget sees the shaped row. The cursor format
   (`cursor.ts`) does not change: every web list already resumes at an item index `i`.
4. **No new signal.** `nextCursor` only, as desktop (m6-followups B3).
5. **Counting differs slightly from desktop.** JavaScript's `length` counts UTF-16 code units, Python's
   `len` counts code points, so a character outside the Basic Multilingual Plane costs 2 on the web and
   1 on desktop. Both escape control characters as `\u00XX`. The web budget is therefore never looser.
6. **Long single rows are not bounded by B2.** The first-row rule returns a huge row whole. On desktop
   every string is already cut at 1,024 characters (`_document_row`), so a row is bounded. On the web it
   is not. That is slice B2b, question Q6.

### 5.3 Slices

- **B2a (one PR, about 50 production lines of TypeScript).** `readTools.ts`: `RESULT_CHAR_BUDGET`, the
  budget in `windowOf`, and the lazy mapping in three handlers. Nothing generated changes, and no Python
  changes. After B1 (merged).
- **B2b (one PR, about 60 production lines, only if Q6 is answered yes).** `readTools.ts`: cut every
  document string to 1,024 characters and name it in `truncated` (the desktop `_document_row` rule), and
  cap a thread row's replies so the row fits the budget, with `replies_truncated: true`.
  `make_web_mcp_tools.py` stops stripping the cut note (`:161`), and `tools.generated.ts` is regenerated
  (generated, not counted).

### 5.4 Tests and where they run

Vitest only, in `web/app/src/webmcp/readTools.test.ts`, with its fake RPC (`:17-33`). B2 changes no
Python, so there is no Pyodide host check and the web-pytest run is not affected. No browser spec and no
engine code is touched, so the web-e2e gate in AGENTS.md step 7 does not apply.

- `list_annotations` over 300 fake threads with 2,000-character contents: the first call returns fewer
  than 200 rows and a `nextCursor`, each call's rows serialise to at most 50,000 characters (except a
  one-row call), and following the cursors returns all 300 once, in order. Fails on main: 200 rows.
- The same walk for `get_page_info` (2,000-character labels), `get_outline`, `list_redaction_marks`,
  `list_page_objects`, `list_attachments` and `search`.
- One row larger than the budget: each call returns exactly that one row and the walk ends.
- 500 short rows still return 200, 200 and 100.
- 1,024 control characters cost their escaped size (6 characters each).
- B2b: a 5,000-character comment comes back as 1,024 characters with `truncated: ["contents"]`; a thread
  with 2,000 replies comes back within the budget with `replies_truncated: true`; and
  `make_web_mcp_tools.py --check` passes after the regeneration.

`npm run typecheck`, `npm run lint` and `npm run format:check` in `web/app` run with each slice.

### 5.5 Risks

- **A web agent that stops after one call** sees fewer rows for long-string documents. The descriptions
  already say so.
- **The app RPC still carries the whole list** to the main thread on every call; the budget bounds what
  reaches the agent, not what the worker sends. The RPC replies are already capped by entry count.

## 6. Decisions

Decisions the owner would otherwise make, with the reason, for review.

- **D1 (#1003).** Per-page lock windows with a version check that raises `STALE_CURSOR`, the rule
  `search` already uses, applied to `_walk`, `get_text` and `get_page_info`. Reason: one rule for every
  page walk, and no result ever mixes two versions. `get_page_info` is included although the issue does
  not cite it, because it has the same shape.
- **D2 (#1003).** A cancel between pages raises `CANCELLED` with no partial rows. Reason: a cancelled
  MCP request's answer is discarded by the client anyway, and a partial page of rows with a cursor would
  add a second result shape.
- **D3 (#1004).** Bound the cache by characters (`len(index)`), not by measured bytes, at 1,000,000
  characters, keeping the 300-page bound as well. Reason: exact and free to count, about 277 bytes per
  character measured, and ordinary documents keep about 300 pages cached as today.
- **D4 (#1004).** MCP handles use a smaller budget, 250,000 characters each. Reason: up to 8 handles are
  open at once; 8 times 280 MB is too much for one process, and a cache miss only costs time.
- **D5 (#1005).** Do not set the desktop `PlatformCapabilities` caps, as the issue suggests; check pixels
  where the MCP reads an image path, and in `merge_files`. Reason: the platform caps are read only by
  `check_image`, which the watermark and insert-image actions never call, so they would leave two of the
  three paths open; and the flags are process-wide, so in live mode they would refuse images that the
  user adds by hand.
- **D6 (#1005).** 40,000,000 pixels, the MCP's own export cap, with the existing 64 MiB byte cap; merge
  image sources get the 64 MiB cap too. Reason: any page image the MCP writes can be added back, and the
  decode stays near 160 MB.
- **D7 (#1005).** `FILE_TOO_LARGE` with reason `image_pixels`. Reason: no new code, so the generated docs
  and the error table stay as they are, and the code already means "this input is too big".
- **D8 (#1006).** The merge total is checked against `ServerConfig.max_total_bytes` (1 GiB), without
  subtracting the open handles; reason `merge_total`; rechecked at each open. Reason: that is the budget
  the issue names, it moves with the server's configuration, and a merge holds no handle.
- **D9 (B2).** The web budget is in `readTools.ts`, tested with Vitest only. Reason: only the handler sees
  the row as sent, and the shared app RPCs stay unchanged.
- **D10 (B2).** B2a ports the budget only; the per-string cut and the reply cap are a separate slice,
  B2b, gated on Q6. Reason: B2 as approved is the budget; the cut changes the web's result contract
  (it adds `truncated` and restores the cut note), which the owner should approve on its own.
- **D11 (order).** 1003-1, 1004-1, 1006-1, 1005-1, B2a, then B2b. Reason: 1003 freezes the window in live
  mode, the most visible; 1006 before 1005 because both edit `merge_files`, and 1006 is smaller; B2 last
  because it affects only the web agent. Slices 1003-1, 1004-1 and B2a touch different files and can be
  worked in parallel worktrees.

## 7. Questions for the owner

- **Q1 (#1003). Accept that one page's fetch, and the `_flat` and `get_outline` engine calls, stay in one
  lock window?** Recommended: yes. Splitting inside a page or inside `form_fields()` needs new engine
  methods; a page with 100,000 annotations is far rarer than a 10,000-page document. A follow-up issue
  records it.
- **Q2 (#1004). A budget per document (recommended), or one shared budget across all MCP handles?**
  Recommended: per document, 250,000 characters for MCP handles. A shared budget needs a process-wide
  object with its own lock across caches; the per-document cap already bounds 8 handles at about 560 MB.
- **Q3 (#1004). Cap the characters one page extraction may produce (an engine-side refusal) in a
  follow-up?** Recommended: yes, as a separate issue with its own design. It changes what the engine
  returns for a hostile page, which affects the desktop view and search, not just the cache.
- **Q4 (#1005). Check the web's `pages.insert_image` job for a pixel cap in a separate issue?**
  Recommended: yes, a small verification issue. It is outside the MCP findings and this note did not
  verify it.
- **Q5 (#1006). Should the merge total subtract the open documents, or should the output size be checked
  too?** Recommended: no to both for now. The sum of the sources is the bound the issue asks for; a
  memory budget across handles and jobs is a larger design.
- **Q6 (B2). Cut web document strings at 1,024 characters and cap thread replies (slice B2b)?**
  Recommended: yes. Without it, the budget's first-row rule lets one long comment or one long thread
  through whole, so the web's result size is not bounded; with it, the web and desktop agents see the
  same rows.
- **Q7 (#1005). 40 MP (recommended), or the web's 25 MP for both?** Recommended: 40 MP. It matches the
  MCP's own export cap, so exported page images can be added back; 25 MP would refuse an A2 page at
  300 dpi (about 35 MP) that the MCP itself exported.

## Owner decisions

The owner accepted the recommended answers, with these changes:

- Q1 (#1003): Yes. Keep one lock window per page (page fetch, the _flat engine call, and the get_outline call each in one window). Log a follow-up issue for the rest.
- Q2 (#1004): Yes. One budget per document, 250,000 characters per MCP handle.
- Q3 (#1004): Yes. Engine-side cap on characters one page may produce comes as a follow-up issue with its own design.
- Q4 (#1005): Yes. Check whether the web's pages.insert_image job has a pixel cap, as a separate issue.
- Q5 (#1006): No to both. Do not subtract open documents from the merge total; do not check the output size yet.
- Q6 (B2): Yes. Cut web document strings at 1,024 characters and cap thread replies (slice B2b).
- Q7 (#1005): 40,000,000 pixels, not 25 million.

Decisions D1 to D11 in this note stand as written, approved with the answers above.
