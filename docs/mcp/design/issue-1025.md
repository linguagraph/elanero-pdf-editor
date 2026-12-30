# Issue #1025: the lock windows left in multi-step MCP reads

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1025](https://github.com/linguagraph/elanero-pdf-editor/issues/1025), part of #884 (M6). It is
the follow-up that [security-fixes.md](security-fixes.md) question Q1 recorded (owner answer: keep one
lock window per page, the `_flat` engine call and the `get_outline` call each in one window, and log a
follow-up for the rest). #1003 split the page walks into one window per page. This note decides whether
any of the remaining single-window engine calls needs splitting, and designs the measurement of a
whole-document walk under the lock on a large file. The measurement is not run here.

Verified on `origin/main` at 1bb99bd1 (2026-12-25). Production line counts exclude tests, fixtures,
generated files and dev scripts, as AGENTS.md says.

**Update 2026-12-30 (decisions).** The baseline (2.2) has run on main after #1083 and is posted on
[#1025](https://github.com/linguagraph/elanero-pdf-editor/issues/1025#issuecomment-8091662387). Section
1.5 reads it and finds the causes in the code; D2 and D3 are replaced by D7 to D12 (Owner decisions,
decided by the design agent on the owner's delegation); the slice plan (3) and tests (4) follow them.
Section 1.5 is verified on `origin/main` at 77f4adef (PyMuPDF 2.3, after #1087); the line numbers in 1.1
to 1.4 are from 1bb99bd1 and have drifted by a few lines in `read_tools.py`.

## 1. Verified status

### 1.1 What #1003 changed (merged)

- `_page_window(ctx, entry, version)` (`mcp/read_tools.py:80-90`) checks the cancel token, takes
  `entry.session.lock` and refuses a changed undo version with `STALE_CURSOR`.
- It is used once per page by `_walk` (`mcp/list_tools.py:37-66`, `:56`), `get_page_info`
  (`read_tools.py:184`), `get_text` (`:218`) and `search` (`:252`). `_walk` serves
  `list_annotations`, `list_redaction_marks` and `list_page_objects` (`list_tools.py:84-148`).
- The lock is the process-wide `ENGINE_LOCK` (`core/engine_lock.py:18`, `core/session.py:88`). In live
  mode the window's session is the MCP's, so every window is time the desktop cannot render or edit.

### 1.2 The three single-window calls the issue names

1. **The page fetch.** Inside one page's window, `_walk` calls `fetch(index)`, which is
   `engine_page(index).annotations()` and the row shaping (`list_tools.py:91`, `:110-118`), or
   `content_objects()` (`:135`). `MuPDFPage.annotations` converts every annotation of the page
   (`engine/mupdf/page.py:434-435`). One page with very many annotations is one window. Splitting it needs
   a resumable per-annotation read, which would keep a PyMuPDF page object alive across windows; AGENTS.md
   rule 6 forbids holding PyMuPDF objects outside the lock.
2. **The `_flat` call.** `_flat` (`list_tools.py:69-76`) itself holds no lock; the window is the engine
   call before it: `embedded_files()` for `list_attachments` (`:152-153`) and `form_fields()` for
   `list_form_fields` (`:165-166`).
   - `embedded_files()` (`engine/mupdf/document.py:681-693`) reads the name tree and each file's info
     dictionary; it never reads a file's stream. Its cost grows with the number of attachments only.
   - **`form_fields()` is a whole-document page walk.** `engine/mupdf/forms.py:44-61` runs
     `for page in fz: ... page.widgets()`: it loads every page of the document, in one lock window. On a
     10,000-page document it is the same shape #1003 fixed, hidden in one engine call. This is the call
     that needs splitting.
3. **The `get_outline` call.** `document.outline()` (`read_tools.py:343-344`) walks every outline item
   with an explicit stack (`engine/mupdf/document.py:583-616`), resolving each item's link
   (`getLinkDict`, `resolve_link`) and then `_extend_toc_items` for the flags. Its cost grows with the
   number of outline items. Depth is capped (`OUTLINE_MAX_DEPTH = 1000`, `engine/base.py:55`); the count
   is not. MuPDF loads the whole outline tree in C at once (`fz.outline`), so a Python split would not
   shorten the C part, and a resumable walk would keep PyMuPDF outline objects across windows (rule 6).

### 1.3 Every cursor call repeats the whole call

`list_attachments`, `list_form_fields` and `get_outline` read the whole list on every call, then slice
200 rows (`_flat`, `list_tools.py:72-76`; `get_outline`, `read_tools.py:345-347`). A walk of an outline
with N entries is N / 200 calls, each holding the lock for the whole outline: the total lock time of a
full walk grows with N squared. For forms this goes away once the walk is per page (2.1).

### 1.4 What exists to measure with

- `scripts/mcp_perf.py` measures cold start, `render_page` and `get_text` through the stdio server, and
  `docs/mcp/perf.md` records its results and the machine (M6.4).
- `tests/mcp/test_lock.py` substitutes a counting proxy for `session.lock` (`_Walk`, `:65-84`) and runs a
  hook at each release; the same technique times windows without touching production code.
- `scripts/make_fixtures.py` builds `perf_mixed_1000.pdf` (`:1984`), a 1,000-page mixed document.
- Nothing measures lock windows today.

### 1.5 The baseline, and what causes the long windows

The baseline ran the realistic corpus `FULL` of `scripts/mcp_lock_windows.py`: 2,000 pages (not 10,000;
the label `ordinary_10k` stayed), 2,000 annotations on the hostile page, 20,000 outline entries and 200
attachments. Its numbers that matter here (owner's reference machine, Ryzen 9 9950X):

| Document | Tool | Calls | Window p50 | Window max | Sum of windows |
|---|---|---|---|---|---|
| hostile_page | list_annotations | 11 | 4,087 ms | 5,153 ms | 46,106 ms |
| hostile_page | list_redaction_marks | 1 | (one long window) | 4,912 ms | 4,892 ms |
| hostile_outline | get_outline | 100 | 1,365 ms | 1,604 ms | 134,608 ms |
| hostile_attachments | list_attachments | 1 | 145 ms | 166 ms | 145 ms |
| ordinary_10k | list_form_fields | 1 | 103 ms | 106 ms | 103 ms |
| ordinary_10k | get_text | 100 | 5.9 ms | 411 ms | 44,987 ms |
| ordinary_10k | search | 1 | 6.3 ms | 430 ms | 46,228 ms |

Two calls break rule 2 (1 s on a hostile document): `list_annotations` and `get_outline`.
`list_form_fields` breaks rule 1 (100 ms), as 2.1 predicted. `get_text` and `search` also break rule 1
in their tail, which 2.1 did not predict. I probed each with scratch scripts on the same machine
(PyMuPDF 2.3; not committed, timings rounded):

1. **The annotation window is a quadratic loop in PyMuPDF, not the count.** `MuPDFPage.annotations`
   (`engine/mupdf/page.py:437-438`) iterates `self.fz.annots()`. PyMuPDF's `Page.annots`
   (`.venv/.../pymupdf/__init__.py:11301-11319`) lists the xrefs, then calls `load_annot(xref)` for each,
   and `JM_get_annot_by_xref` (`:20583-20599`) walks the page's annotation list from its head to find
   that xref, with three binding calls per step. For 2,000 annotations that is about 2 million binding
   calls.

   | Annotations on the page | `annotations()` today | `fz.annots()` alone | One pass with `first_annot`/`next` | That pass plus our row conversion |
   |---|---|---|---|---|
   | 500 | 301 ms | 199 ms | 8 ms | 100 ms |
   | 1,000 | 1,025 ms | 813 ms | 23 ms | 213 ms |
   | 2,000 | 3,843 ms | 3,566 ms | 31 ms | 425 ms |

   The one-pass order equals today's order on all three sizes. The row conversion (`_annot_model`,
   `page.py:440-523`) is linear, about 0.2 ms per annotation. The MCP walk makes it worse: `_walk`
   (`mcp/list_tools.py:37-66`) resumes a page in the middle by fetching the whole page again and slicing
   `[offset:]` (`:57`), so 2,000 annotations are converted 11 times (11 calls, 46 s of lock in all).
   `page.widgets()` has the same shape: it calls `load_widget(xref)` for each widget
   (`__init__.py:13980-13995`), and `JM_get_widget_by_xref` walks from the list head (`:20831-20843`).
2. **The outline window is mostly a quadratic helper.** Timing `document.outline()` on flat outlines:

   | Entries | `outline()` | Without PyMuPDF's `_extend_toc_items` |
   |---|---|---|
   | 2,000 | 40 ms | (not timed) |
   | 20,000 | 1,413 ms | 535 ms |
   | 50,000 | 6,560 ms | 1,312 ms |
   | 95,000 | 21,143 ms | 3,052 ms |

   `_extend_toc_items` (called at `engine/mupdf/document.py:615`, for the bold, italic, colour and
   collapse flags) grows with the square of the count; the rest of `_outline_entries` (`:583-616`) is
   linear, about 30 µs per entry. MuPDF's own load (`fz_load_outline`) took 57 ms of a profiled
   1.76 s at 20,000. The open-time walk already caps an outline at `MAX_OUTLINE_VISITS = 100_000`
   (`document.py:196`, used by `_outline_refusal`, `:225-265`), so the worst outline the server accepts
   costs about 21 s in one window today. `get_outline` (`mcp/read_tools.py:361-385`) reads the whole
   outline on every cursor call, so a full walk of 20,000 entries is 100 such windows (rule 3: the sum
   is 98 times one call).
3. **`embedded_files()` is quadratic, and the baseline did not reach it.** The corpus held 200
   attachments, not the 20,000 the corpus table in 2.2 names. `embedded_files()`
   (`document.py:681-693`) calls `embfile_info(name)` per name, which turns the name into an index by a
   linear search and reads the entry by index, itself not constant time (`__init__.py:4588-4590`):

   | Attachments | `embedded_files()` | `embfile_names()` alone |
   |---|---|---|
   | 200 | 174 ms | 0 ms |
   | 800 | 2,423 ms | 2 ms |
   | 3,200 | 38,239 ms | 5 ms |

   Reading by index instead of by name is no better (30.7 s at 3,200). Nothing caps the count, so a
   file with a few thousand attachments holds the lock for minutes in one window, a worse case than
   either call the baseline flagged.
4. **The `get_text` and `search` tail is probably the measurement's garbage collector.** The engine's
   per-page text read on `ordinary_10k.pdf` (600 pages, `PageTextIndex(page.text_page(with_chars=True))`)
   has p50 7 ms, p99 17 ms and max 25 ms, far below the 411 ms window max. The measurement script never
   calls `install_manual_gc()`, which the stdio server calls (`mcp/stdio.py:193`), so automatic gen-2
   collections run inside its windows. With the text cache full (300 pages, `services/text.py:181-186`)
   the process tracks 1.26 million objects, and one full `gc.collect()` takes 118 ms. In the real server
   that collection runs under `ENGINE_LOCK` every second after a call (`mcp/core.py:355-362`,
   `core/engine_lock.py:26-29`): a window of about 120 ms that the timing proxy does not see. This is
   inferred, not yet shown by a run; D11 has the script show it.

None of the long windows needs a count cap to be fixed: each comes from a loop that re-searches a list
from its head, or from re-reading a whole list per cursor call. The one-pass reads stay inside one lock
window and keep no PyMuPDF object after it, so AGENTS.md rule 6 is met. That rule forbids PyMuPDF
objects outside the engine package; the old D2 and D3 reasons read it as forbidding any read in parts,
which a stateless ranged read (D7) does not need.

## 2. Design

### 2.1 Decision: split `form_fields`, keep the other two

- **Split `form_fields` now** (decision D1). It is a page walk by construction, verified in the code; no
  measurement is needed to know it holds the lock across every page, and the fix follows the #1003 rule.
  - `engine/base.py`: `Page.form_fields() -> list[FormFieldInfo]`, the widgets of this page, read only,
    the same contract as `Document.form_fields()` (`base.py:444-449`), which stays and is defined as the
    concatenation of every page's list, in page order.
  - `engine/mupdf/forms.py`: the per-page body of `form_fields(fz)` becomes `page_form_fields(page)`,
    and `form_fields(fz)` calls it for each page, so the two cannot drift. `MuPDFPage.form_fields` calls
    it for its own page. `page_form_fields` walks the page's widget list once (`first_widget`, then
    `next`, or the low-level `pdf_first_widget`/`pdf_next_widget`), not `page.widgets()`, which finds each
    widget again from the list head (1.5, item 1). The order is the same.
  - `mcp/list_tools.py`: `list_form_fields` uses `_walk` over every page
    (`lambda: list(range(entry.session.page_count))`) with `page(index).form_fields()` as the fetch. It
    gets the per-page window, the cancel check, the version check and the page-and-offset cursor for free.
    Rows, the budget and the output do not change; fields come in the same order (page order, then
    widget order).
  - The input schema stays `cursor_only` (`catalogue.py:310`). A cursor issued before the upgrade is for
    another walk shape; it is refused as `INVALID_ARGS` or resumes at a page boundary, and cursors are
    per server session anyway, so no migration is needed.
- ~~Keep the page fetch in one window (D2)~~ and ~~keep `get_outline` and `embedded_files` in one
  window each (D3)~~: replaced after the baseline by 2.4 (D7 to D10).

### 2.2 The measurement

A dev script, `scripts/mcp_lock_windows.py`, run by hand from the repo root, never in CI. Scripts may use
PyMuPDF directly (AGENTS.md rule 1), so it builds its own corpus.

**What it runs.** For each corpus document and each walking tool (`list_annotations`,
`list_redaction_marks`, `list_form_fields`, `list_attachments`, `get_outline`, `get_page_info`,
`get_text`, `search` for a word on every page), it opens the document through the in-process MCP core
(as `tests/mcp/test_lock.py:111-128` does), calls the tool, follows `nextCursor` to the end, and records:

| Field | How |
|---|---|
| calls | number of calls to finish the walk |
| total time | wall time of the whole walk |
| windows | count of outermost lock holds, from a timing proxy put in place of `entry.session.lock` (the `_Walk` technique), which records `perf_counter` at the outermost enter and exit of the re-entrant lock |
| window max, p50, p99 | from those durations, in ms |
| sum of windows | total lock time of the walk |
| max wait | a probe thread acquires `ENGINE_LOCK` every 2 ms and records how long each acquire waited: what the window's renderer sees. This also catches engine-internal holds the proxy cannot see |
| peak memory | peak working set of the process (Windows `GetProcessMemoryInfo`, as `mcp_perf.py` reads RAM through ctypes), `ru_maxrss` elsewhere |

Each walk runs once untimed (warm-up), then three times; the script reports the median of each field and
the max of `window max`.

**The corpus**, built into a temporary folder (the server's only allowed folder), removed at the end:

| Name | Content | Purpose |
|---|---|---|
| `ordinary_10k` | 10,000 Letter pages, each with about 2,000 characters of text and 2 annotations; a text widget on every 10th page (1,000 fields); 100 attachments of 1 KB; an outline of 10,000 entries (one per page, three levels) | the large ordinary document the security review named; well under 200 MB |
| `perf_mixed_1000` | the existing fixture | ties the numbers to `docs/mcp/perf.md` |
| `hostile_page` | 10 pages; page 5 holds 20,000 annotations | the page-fetch window |
| `hostile_outline` | 10 pages; a flat outline of 200,000 entries | the `get_outline` window and the N-squared cursor cost |
| `hostile_attachments` | 10 pages; 20,000 attachments of 16 bytes | the `embedded_files` window |
| `--file PATH` (optional) | a real large file the owner chooses, for example 2,000 or more pages | a reality check; the result names only its page count and size, never its name or path |

Each hostile document stays under the MCP's 512 MiB open cap (`mcp/handles.py:30`), so it is a file the
server accepts today.

**When it runs.** Once on main before slice 1025-1 (the baseline, with `list_form_fields` still one
window), and once after 1025-1 merges. Both runs go into a new section of `docs/mcp/perf.md`, "Lock
windows (#1025)", with the machine lines `mcp_perf.py` already prints.

### 2.3 The decision rule

Applied to the second run (after 1025-1); the reference machine is the owner's (`docs/mcp/perf.md`).

1. **Ordinary documents: every window under 100 ms.** For `ordinary_10k`, `perf_mixed_1000` and the
   real file, `window max` and `max wait` must be under 100 ms for every tool. 100 ms is about six frames
   at 60 Hz, the point where a stall in the window becomes visible. A tool over it gets a follow-up issue
   that names the engine call and the number. Expected: every per-page walk passes; `list_form_fields`
   passes after the split; the baseline shows it far over.
2. **Hostile documents: no window over 1 s at the corpus sizes, and linear growth past them** (restated
   by D12). For the hostile documents at the `FULL` sizes, `window max` must be under 1 s. In addition,
   a `--scale 2` run doubles each hostile count, and each window may grow at most 2.5 times: a window that
   grows faster is a quadratic loop, which is fixed in the engine (as 2.4 does), not capped. A count cap
   with a typed refusal (the `OutlineTooDeep` and `TextTooLarge` pattern) is the remedy only when a
   linear read is still over 1 s at the corpus size, in a follow-up issue with its own design.
3. **Repeated whole-list reads: at most one whole-list read per document version.** A tool whose cursor
   walk reads a whole list (`get_outline`, `list_attachments`) reads it once per undo version and slices
   the rest from a cache (D10). The baseline already fails the old test (sum over 10 times one call):
   `get_outline` on 20,000 entries is 98 times, so the cache is no longer conditional.
4. **Total time is recorded, not gated.** A long walk with short windows is the intended state.

The rule's outcome, the numbers and the follow-up issues it opens are recorded in `docs/mcp/perf.md` and
in a comment on #1025, which `Closes #1025` with the PR that records the second run.

### 2.4 The fixes the baseline calls for

**Annotations: one pass, and a ranged read (D7).**

- `engine/base.py`: `Page.annotations(*, start: int = 0, limit: int | None = None,
  types: frozenset[AnnotationType] | None = None) -> list[AnnotationModel]`. With the defaults it is
  today's call, so the 21 callers in `src/` do not change. `types` keeps only those types, and `start`
  and `limit` count into the kept list. The contract: `annotations(start=s, limit=n, types=t)` equals
  `[a for a in annotations() if t is None or a.type in t][s:s + n]`, with the same names.
- `engine/mupdf/page.py`: `MuPDFPage.annotations` walks the page's annotation list once, from
  `first_annot` by `next` (or the low-level `pdf_first_annot`/`pdf_next_annot`), skipping popups as
  `Page.annots` does (`__init__.py:11309`; widgets and links are not in this list). It reads the type of
  each annotation to apply `types`, skips `start` kept annotations without converting them, and converts
  at most `limit`. Nothing is kept after the call: a later call walks from the head again. A skip step
  is a pointer step, about 15 µs (31 ms for 2,000 in 1.5), so a window on a 20,000-annotation page is
  about 0.3 s of skipping plus at most 201 conversions (about 40 ms).
- `mcp/list_tools.py`: `_walk`'s fetch becomes `fetch(index, offset, count)`, which returns at most
  `count` rows from `offset`. `_walk` asks for one more row than it can carry, to learn whether the page
  has more, so the cursor's meaning (`i` the page, `o` the row in it) does not change and an existing
  cursor stays valid. `list_annotations` passes `start` and `limit`; `list_redaction_marks` also passes
  `types={REDACT}`, so it no longer converts every annotation of the page; `list_page_objects` and
  `list_form_fields` slice their page's list, as today.

**Outline flags: one linear pass (D8).** `_outline_entries` stops calling PyMuPDF's
`_extend_toc_items`. A new engine helper walks the outline dictionaries with the explicit stack and the
low-level calls `_outline_refusal` already uses (`/First`, `/Next`, depth first, the order
`fz.outline` gives), and reads the flags from each item: `/F` bit 1 italic and bit 2 bold, `/C` the
colour, `/Count` the collapse state, matching what `_extend_toc_items` reports today. Its objects live
in its frame only, as in `_outline_refusal`. When the two walks disagree on the count (a damaged
outline), the flags are left at their defaults, as today when `_extend_toc_items` is skipped. Because
this walk is iterative, the `OUTLINE_EXTEND_DEPTH` skip goes away: deep outlines keep their flags.
`Document.outline()` and its model do not change.

**Attachments: one linear pass (D9).** `embedded_files()` walks the `/EmbeddedFiles` name tree itself
(`/Names` pairs and `/Kids`, with an explicit stack and a visited set, so a looping tree ends), reading
each file specification once: the name key, `/UF` or `/F` for the file name, `/Desc`, and the size from
the embedded stream's `/Params /Size`, else its `/DL`, else its `/Length`. The result must equal
today's list (name, file name, size, description, in name-tree order) on every attachment fixture.
`extract_embedded_file` is unchanged; it reads one file.

**A per-version list cache (D10).** `Entry` (`mcp/handles.py:39-55`) gets `list_cache: dict[str,
tuple[int, list[Any]]]`, keyed by tool name, holding the undo version and the rows the tool built (plain
Python values, never engine objects). `get_outline` and `list_attachments` read through it: a cursor
call at the cached version slices the cache and takes no lock; a call at another version reads again
under the lock and replaces the entry. Their cursors are already stamped with the version
(`read_tools.py:108-118`), so a cursor from before an edit is still `STALE_CURSOR`. The cache is
dropped with the entry on close; one entry per tool bounds it to one outline and one attachment list
per open document.

**The measurement, corrected (D11).** In `scripts/mcp_lock_windows.py`: call `install_manual_gc()` as
the server does, and report `engine_lock.collect()` holds as their own row (`gc` per document), so the
probable GC tail (1.5, item 4) is measured where it happens; raise `FULL["attachments"]` to 2,000 (by
1.5 the quadratic read takes about 17 s per call at 2,000 before D9, 10 calls a walk, so about 11
minutes for the four walks of the baseline-before run; 20,000 would take days); add a `hostile_fields`
document (2,000 text widgets on one page) for the widget loop; add `--scale N` for rule 2's growth
check.

## 3. Slice plan

Each slice is one PR from `origin/main`, far under the 1,800-line cap. 1025-0 is merged (#1083) and the
baseline has run. The old conditional slice "1025-2, the list cache" is now 1025-4 and is not
conditional (rule 3, D10).

| Slice | Content | Production lines |
|---|---|---|
| 1025-0 measurement script | merged in #1083 | 0 |
| 1025-0b measurement corrections | `scripts/mcp_lock_windows.py`: manual GC as the server, a `gc` row for `engine_lock.collect()` holds, 2,000 attachments in `FULL`, a `hostile_fields` document, `--scale N` (D11; about 60 script lines) | 0 |
| 1025-1 form fields per page | as 2.1 (D1): `engine/base.py` `Page.form_fields` and the `Document.form_fields` contract line (about 8); `engine/mupdf/forms.py` `page_form_fields`, walking the widget list once (about 18); `engine/mupdf/page.py` `MuPDFPage.form_fields` (about 4); `mcp/list_tools.py` `list_form_fields` through `_walk` (about 10) | about 40 |
| 1025-2 annotations | as 2.4 (D7): `engine/base.py` the ranged `Page.annotations` signature and contract (about 12); `engine/mupdf/page.py` the one-pass walk with `start`, `limit` and `types` (about 30); `mcp/list_tools.py` `_walk`'s ranged fetch and its four callers (about 30) | about 72 |
| 1025-3 outline flags and attachments | as 2.4 (D8, D9): `engine/mupdf/document.py` the linear flag walk replacing `_extend_toc_items` and `OUTLINE_EXTEND_DEPTH` (about 45); the name-tree walk in `embedded_files` (about 50) | about 95 |
| 1025-4 per-version list cache | as 2.4 (D10): `mcp/handles.py` `Entry.list_cache` (about 8); `mcp/read_tools.py` `get_outline` through it (about 12); `mcp/list_tools.py` `list_attachments` through it (about 10) | about 30 |
| 1025-r results | `docs/mcp/perf.md`: the before and after runs, the `--scale 2` run and the rule's outcome (docs only); the comment on #1025 that closes it | 0 |

Production lines: about 237 in all. Order: 1025-0b first, and its run on main becomes the "before" for
the rows the first baseline lacked (2,000 attachments, `hostile_fields`, `gc`). 1025-1 to 1025-4 touch
different functions and can be implemented in parallel worktrees, but 1025-1 merges first (slice 1, the
decided D1) and each later slice rebases on the one before, because 1025-1 and 1025-2 both change
`_walk`'s callers. 1025-4 after 1025-3, so the one window it keeps is already linear. Then the second run
and 1025-r.

## 4. Tests and where they run

"Pyodide" means the `web-tests / web-pytest` job, which runs `tests/engine` under Pyodide; a test that
imports pikepdf or pypdfium2 at module level uses `tests.hostcheck.record` instead (AGENTS.md).
`pdfeditor.mcp` does not ship to the web, so `tests/mcp` runs on the desktop only.

| Slice | Test | File | Runs in | Fails on main because |
|---|---|---|---|---|
| 1 | For every fixture with form fields, the concatenation of `page(i).form_fields()` over the pages equals `document.form_fields()`, in order | `tests/engine/test_form_fields_contract.py` | desktop pytest and Pyodide | no `Page.form_fields` |
| 1 | `page_form_fields` never calls `pymupdf.Page.load_widget` (spy), on a page with 50 widgets, and returns them in `page.widgets()` order | `tests/engine/test_mupdf_form_fields.py` | desktop and Pyodide | no `page_form_fields` |
| 1 | `list_form_fields` over a multi-page form: a second thread, started from the lock proxy's release hook after page 1, takes `ENGINE_LOCK` before page 2 is read | `tests/mcp/test_lock.py` | desktop (`desktop_only`) | one window for the whole document |
| 1 | A cancel after page 1 gives `CANCELLED` and page 2 is never read; an edit between page 1 and page 2 gives `STALE_CURSOR` and no rows (added to the parametrised walk tests at `:246` and `:266`) | `tests/mcp/test_lock.py` | desktop | no per-page window |
| 1 | A cursor walk of `list_form_fields` returns every field once, in the same order as before, with a 150-field fixture and the budget lowered so it spans several calls | `tests/mcp/test_read_lists.py` | desktop | regression guard for the new cursor shape |
| 2 | On every annotation fixture, `annotations(start=s, limit=n, types=t)` equals the filtered and sliced full read, names included, for `s` in 0, 1, the count and past it, `n` in 0, 1 and `None`, `t` in `None`, `{REDACT}` and `{SQUARE, INK}` | `tests/engine/test_contract.py` (or a new `test_annotations_range_contract.py`) | desktop and Pyodide | no `start`, `limit`, `types` |
| 2 | The one-pass walk gives the same xrefs, in the same order, as `[a.xref for a in fz.annots()]` on fixtures with popups, widgets and links; `pymupdf.Page.load_annot` is never called (spy) | `tests/engine/test_mupdf_annot_walk.py` | desktop and Pyodide | `annotations()` calls `load_annot` per annotation |
| 2 | `list_annotations` on a page with 450 annotations: 3 calls return every annotation once, in order; no call converts more than `LIST_LIMIT + 1` annotations (spy on `_annot_model`); `list_redaction_marks` on a mixed page converts only the REDACT ones | `tests/mcp/test_read_lists.py` | desktop | each call converts the whole page |
| 2 | A cursor issued by the current `_walk` resumes at the same row after the change (page and offset unchanged) | `tests/mcp/test_read_lists.py` | desktop | regression guard |
| 3 | On outline fixtures with bold, italic, coloured, open and collapsed items at several levels, `outline()` gives the same flags as `fz.get_toc(simple=False)`; `pymupdf.Document._extend_toc_items` is never called (spy) | `tests/engine/test_mupdf_outline_walk.py` | desktop and Pyodide | `outline()` calls `_extend_toc_items` |
| 3 | On attachment fixtures (a flat `/Names` tree, a `/Kids` tree, a spec without `/UF`, a stream without `/Params /Size`), `embedded_files()` equals the list built from `embfile_names()` and `embfile_info()`; a `/Kids` loop ends without an error. New fixtures in `scripts/make_fixtures.py` | `tests/engine/test_mupdf_attachments_walk.py` | desktop and Pyodide | the `/Kids` loop and the spy on `embfile_info` (never called) |
| 4 | Two `get_outline` calls at one version make one `outline()` engine call (spy), and the second takes no lock (lock proxy); an edit between them makes a second; a cursor from before the edit is `STALE_CURSOR`. The same for `list_attachments` and `embedded_files()` | `tests/mcp/test_read_tools.py`, `tests/mcp/test_read_lists.py` | desktop | every call reads the whole list |
| 0b, r | The script runs `--quick` and `--quick --scale 2` and prints every field, including the `gc` row | run by hand in the PR, not in CI | desktop | n/a |

Timings are never asserted in tests (they are machine-bound and flaky); the spies pin the shape that makes
a read linear. No web or browser code changes, so Vitest and Playwright are not affected and no web-e2e
run is needed. No editing feature changes, so the round-trip rule does not apply; the desktop panels that
read annotations, bookmarks and attachments keep their existing GUI tests.

## 5. Risks

- **More lock acquires for forms.** One per page instead of one per call: microseconds each; a
  10,000-page document adds milliseconds (the #1003 trade).
- **More `STALE_CURSOR` for `list_form_fields` in live mode.** A user editing while an agent lists gets
  the edit in between and the agent a stale cursor, as every page walk since #1003.
- **The engine changes reach the desktop.** D7 to D9 change reads the annotation panel, the bookmarks
  panel and the attachments panel use. The equality tests compare with PyMuPDF's own reads on fixtures,
  and the change is only faster, but a damaged file could read differently where PyMuPDF had its own
  fallbacks. Mitigation: on any error in the new walks the engine falls back to today's PyMuPDF call for
  that read, logged at debug level.
- **PyMuPDF internals.** `first_annot`, `next` and the low-level `pymupdf.mupdf` calls are public but less
  used than `annots()`; a PyMuPDF upgrade could change them. The spies and equality tests fail on such a
  change, which is when it should be looked at.
- **A ranged read still skips from the head.** On a 20,000-annotation page each window skips up to
  20,000 pointers (about 0.3 s) and a full walk is 100 windows, about 30 s of lock in all, spread in short
  windows. Rule 4 accepts that; a page that large is hostile.
- **The outline at the open cap stays over 1 s once per version.** Without `_extend_toc_items`, 95,000
  entries take about 3 s. With the cache this is one window per document version, at a size the open
  check already allows; Q2 asks the owner to accept it.
- **The cache holds rows in memory.** One outline and one attachment list per open document, as plain
  Python values; 100,000 outline rows are tens of MB at most, and the handle table already bounds open
  documents.
- **The measurement depends on the machine.** The thresholds are for the owner's reference machine; a
  slower machine shows longer windows. The script prints the machine, and the rule is applied once, on
  that machine.
- **The timing proxy sees only `session.lock`.** Engine code that takes `ENGINE_LOCK` directly is caught by
  the probe thread's `max wait`, which is why both are recorded, and the `gc` row (D11) times the one
  known direct holder.
- **Building the hostile documents takes time** (minutes, through PyMuPDF; the baseline-before run of
  2,000 attachments about 11 minutes of walks). The script caches the corpus in the temporary folder for
  the runs of one invocation only.

## Owner decisions

D1 to D6 were proposed in the first version of this note. D2, D3 and D6 are replaced, and D5 is amended,
by D7 to D12, which the design agent (Opus 5.5) decided on 2026-12-30 **on the owner's delegation**, from
the baseline on #1025 and the probes in 1.5. None of them is approved by the owner yet; this PR asks for
that approval.

- **D1. Split `form_fields` into a per-page engine read now** (kept, and it is slice 1). Reason: the code
  shows it loads every page in one window (`forms.py:44-61`), the exact shape #1003 fixed, and the
  baseline confirms it (103 ms on 2,000 pages, over rule 1). The per-page read also walks the widget list
  once, since `page.widgets()` has the same quadratic lookup as annotations (1.5, item 1).
- ~~D2. Keep the page fetch in one window.~~ Replaced by D7.
- ~~D3. Keep `get_outline` and `embedded_files` in one window each.~~ Replaced by D8, D9 and D10.
- **D4. The measurement is a dev script, run by hand, with results in `docs/mcp/perf.md`; not a CI
  budget** (kept). Reason: the corpus takes minutes to build and the numbers are machine-specific.
- **D5. The thresholds** (amended by D12): 100 ms per window on ordinary documents stays.
- ~~D6. The per-version list cache only if rule 3 fails.~~ Replaced by D10: the baseline fails rule 3.
- **D7. Page fetch: fix the quadratic read and read a page's annotations in ranges; no count cap, no
  cache.** Decided by the design agent on the owner's delegation. Reason: the 4.1 s window is PyMuPDF's
  `annots()` looking each annotation up from the list head (3.6 s of the 3.8 s); one pass costs 31 ms
  and our conversion 0.4 s for 2,000. The range then bounds each window to at most 201 conversions
  whatever the page holds, and the cursor already counts rows within a page. A ranged read reloads per
  window and keeps no PyMuPDF object, so rule 6 holds. A count cap would refuse a page the desktop shows
  and hide the loop; a per-version cache of a page's rows would still pay the whole page in one window.
- **D8. Outline: replace `_extend_toc_items` with a linear flag walk in the engine; no count cap.**
  Decided by the design agent on the owner's delegation. Reason: it is two thirds of the 20,000-entry
  window and grows with the square of the count (0.9 s at 20,000, 18 s at 95,000); without it the read is
  about 30 µs per entry, 0.54 s at 20,000, under 1 s. The open check already caps outlines at 100,000
  visits, so no new cap is needed; the desktop's bookmarks panel gains the same speed.
- **D9. Attachments: replace the per-name `embfile_info` loop with one walk of the name tree.** Decided
  by the design agent on the owner's delegation. Reason: the probes show 38 s at 3,200 attachments in one
  window, quadratic, with no cap anywhere; the baseline missed it only because its corpus had 200. It is
  the worst window found, so it is fixed in #1025 rather than in a follow-up.
- **D10. A per-version list cache for `get_outline` and `list_attachments`, now, not conditional.**
  Decided by the design agent on the owner's delegation. Reason: the baseline fails the old rule 3 by far
  (134.6 s of lock for one walk, 98 times one call). The cache makes a full walk one whole-list read per
  version, which is what the ranged read cannot do for an outline (its C tree is loaded whole, and the
  cursor needs the total count). It holds only plain rows, keyed by version, so a stale read is
  impossible.
- **D11. Correct the measurement before the "before" run.** Decided by the design agent on the owner's
  delegation. Reason: the script runs with automatic GC, which the server turns off, and most likely
  measures gen-2 collections inside windows (the 411 ms `get_text` tail against a 25 ms engine read); the
  server's own collection (118 ms with a full text cache) holds `ENGINE_LOCK` where the proxy cannot see
  it. 2,000 attachments and a 2,000-widget page cover the two loops the first corpus missed.
- **D12. The 1 s rule, restated for these cases.** Decided by the design agent on the owner's
  delegation. The rule: on the hostile documents at the `FULL` sizes (2,000 annotations on a page,
  20,000 outline entries, 2,000 attachments, 2,000 widgets on a page) no window is over 1 s; at
  `--scale 2` no window grows more than 2.5 times; and a whole list is read at most once per document
  version. Reason: a fixed 1 s line at one size cannot tell a linear read from a quadratic one, and every
  long window found was quadratic; the growth check catches the next one, and a count cap stays the
  remedy only for a linear read that is still over 1 s at the corpus size.

## Questions for the owner

- **Q1. Approve D7 to D9 as engine changes that also reach the desktop**, rather than MCP-only limits?
  Recommended: yes. The same loops make the desktop's annotation, bookmarks and attachments panels slow
  on such files; the equality tests pin today's results, and the fallback (5) covers damaged files.
- **Q2. Accept one window of about 3 s per document version for an outline at the open cap (95,000 to
  100,000 entries), instead of lowering `MAX_OUTLINE_VISITS`?** Recommended: accept. Lowering the cap
  refuses to open files the desktop opens today; the window happens once per version, and the first
  run after 1025-3 records the number.
- **Q3. Fix the GC window (about 120 ms with a full text cache) in #1025 or in a new issue?**
  Recommended: a new issue, opened by 1025-r if the `gc` row confirms it over 100 ms. It is a text-cache
  memory shape (1.26 million tracked objects), not a multi-step read, and its fix (for example storing
  character boxes in untracked arrays, or `gc.freeze()` after a cache fill) needs its own design.
- **Q4. Approve D12's restated rule**, including the 2.5 times growth limit at `--scale 2`? Recommended:
  yes. 2.5 leaves room for timing noise above 2; a quadratic read shows about 4.
- **Q5. Should the measurement become a nightly budget later?** Recommended: not now. The spies in 4 guard
  the shapes in CI; a corpus-wide nightly run would be slow and machine-bound.
- **Q6. Which real large file for `--file`?** Recommended: one the owner already uses for testing, of at
  least 2,000 pages, run on the reference machine; the result records only its page count and size.
- **Q7. Report the quadratic PyMuPDF loops (`Page.annots`/`widgets` and `embfile_info`, plus
  `_extend_toc_items`) upstream?** Recommended: yes, as an issue with the timings from 1.5 and no
  document content; our fix does not wait for or depend on theirs.
