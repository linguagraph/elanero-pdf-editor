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

## 2. Design

### 2.1 Decision: split `form_fields`, keep the other two

- **Split `form_fields` now** (decision D1). It is a page walk by construction, verified in the code; no
  measurement is needed to know it holds the lock across every page, and the fix follows the #1003 rule.
  - `engine/base.py`: `Page.form_fields() -> list[FormFieldInfo]`, the widgets of this page, read only,
    the same contract as `Document.form_fields()` (`base.py:444-449`), which stays and is defined as the
    concatenation of every page's list, in page order.
  - `engine/mupdf/forms.py`: the per-page body of `form_fields(fz)` becomes `page_form_fields(page)`,
    and `form_fields(fz)` calls it for each page, so the two cannot drift. `MuPDFPage.form_fields` calls
    it for its own page.
  - `mcp/list_tools.py`: `list_form_fields` uses `_walk` over every page
    (`lambda: list(range(entry.session.page_count))`) with `page(index).form_fields()` as the fetch. It
    gets the per-page window, the cancel check, the version check and the page-and-offset cursor for free.
    Rows, the budget and the output do not change; fields come in the same order (page order, then
    widget order).
  - The input schema stays `cursor_only` (`catalogue.py:310`). A cursor issued before the upgrade is for
    another walk shape; it is refused as `INVALID_ARGS` or resumes at a page boundary, and cursors are
    per server session anyway, so no migration is needed.
- **Keep the page fetch in one window** (decision D2), as the owner already answered for Q1. A page's
  annotations come from one PyMuPDF page object, and a resumable read would break rule 6. The
  measurement (2.2) decides whether a per-page count cap is needed.
- **Keep `get_outline` and `embedded_files` in one window each** (decision D3). Their cost is per item,
  not per page; the outline's C tree is loaded whole by MuPDF, and a split would break rule 6. The
  measurement decides whether they need a count cap or a per-version cache (2.3).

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
2. **Hostile documents: no single engine call over 1 s.** For the three hostile documents, a `window max`
   over 1 s means that call gets an engine-side count cap with a typed refusal, the `OutlineTooDeep` and
   `TextTooLarge` (#1026) pattern, in a follow-up issue with its own design. Under 1 s it is accepted and
   recorded.
3. **Repeated whole-list reads: total lock time under 10 times one call.** For `get_outline` and
   `list_attachments`, if `sum of windows` over the full cursor walk is more than 10 times one call's
   window, slice 1025-2 (a per-version cache of the list on the handle) is opened. Otherwise it is not.
4. **Total time is recorded, not gated.** A long walk with short windows is the intended state.

The rule's outcome, the numbers and the follow-up issues it opens are recorded in `docs/mcp/perf.md` and
in a comment on #1025, which `Closes #1025` with the PR that records the second run.

## 3. Slice plan

| Slice | Content | Production lines |
|---|---|---|
| 1025-0 measurement script | `scripts/mcp_lock_windows.py` (corpus builder, timing proxy, probe thread, report; about 220 lines of dev script, not production code); no `docs/mcp/perf.md` change yet | 0 (about 220 script lines) |
| 1025-1 form fields per page | `engine/base.py`: `Page.form_fields` and the `Document.form_fields` contract line (about 8); `engine/mupdf/forms.py`: `page_form_fields` split out (about 10); `engine/mupdf/page.py`: `MuPDFPage.form_fields` (about 4); `mcp/list_tools.py`: `list_form_fields` through `_walk` (about 10) | about 32 |
| 1025-r results | `docs/mcp/perf.md`: both runs and the rule's outcome (docs only) | 0 |
| 1025-2 (conditional, rule 3) | `mcp/handles.py`: `Entry.list_cache`, keyed by tool, valid for one undo version (about 10); `mcp/list_tools.py` and `read_tools.py`: `list_attachments` and `get_outline` read through it (about 15) | about 25 |

Production lines: about 32, or about 57 with 1025-2. Order: 1025-0, then the baseline run, then 1025-1,
then the second run and 1025-r, then 1025-2 only if rule 3 calls for it. 1025-0 and 1025-1 touch
different files and can be implemented in parallel, but 1025-1 merges after the baseline run.

## 4. Tests and where they run

| Test | File | Runs in | Fails on main because |
|---|---|---|---|
| For every fixture with form fields, the concatenation of `page(i).form_fields()` over the pages equals `document.form_fields()`, in order | `tests/engine/test_form_fields_contract.py` | desktop pytest and Pyodide | no `Page.form_fields` |
| `list_form_fields` over a multi-page form: a second thread, started from the lock proxy's release hook after page 1, takes `ENGINE_LOCK` before page 2 is read | `tests/mcp/test_lock.py` | desktop (`desktop_only`) | one window for the whole document |
| A cancel after page 1 gives `CANCELLED` and page 2 is never read; an edit between page 1 and page 2 gives `STALE_CURSOR` and no rows (added to the existing parametrised walk tests at `:246` and `:266`) | `tests/mcp/test_lock.py` | desktop | no per-page window |
| A cursor walk of `list_form_fields` returns every field once, in the same order as before, with a 150-field fixture and the budget lowered so it spans several calls | `tests/mcp/test_read_lists.py` | desktop | regression guard for the new cursor shape |
| 1025-2 only: two `get_outline` calls at one version make one `outline()` engine call (spy); an edit between them makes a second; a cursor from before the edit is `STALE_CURSOR` | `tests/mcp/test_read_tools.py` | desktop | every call reads the outline |
| The script runs on a reduced corpus (`--quick`: 50 pages, 1,000 outline entries) and prints every field | run by hand in the 1025-0 PR, not in CI | desktop | n/a |

`pdfeditor.mcp` does not ship to the web, so only the engine contract test runs under Pyodide. No web or
browser code changes; Vitest and Playwright are not affected. No editing feature changes, so the
round-trip rule does not apply.

## 5. Risks

- **More lock acquires for forms.** One per page instead of one per call: microseconds each; a
  10,000-page document adds milliseconds (the #1003 trade).
- **More `STALE_CURSOR` for `list_form_fields` in live mode.** A user editing while an agent lists gets
  the edit in between and the agent a stale cursor, as every page walk since #1003.
- **The measurement depends on the machine.** The thresholds are for the owner's reference machine; a
  slower machine shows longer windows. The script prints the machine, and the rule is applied once, on
  that machine.
- **The timing proxy sees only `session.lock`.** Engine code that takes `ENGINE_LOCK` directly is caught by
  the probe thread's `max wait`, which is why both are recorded.
- **Building `hostile_outline` and `hostile_attachments` takes time** (minutes, through PyMuPDF). The
  script caches the corpus in the temporary folder for the three runs of one invocation only.

## Owner decisions

Decided here, for the owner's review, with the reason.

- **D1. Split `form_fields` into a per-page engine read now, before measuring.** Reason: the code shows it
  loads every page in one window (`forms.py:44-61`), the exact shape #1003 fixed; it needs no number to
  decide, and the measurement then confirms it.
- **D2. Keep the page fetch in one window.** Reason: the owner's Q1 answer; a split would keep a PyMuPDF
  page across windows (rule 6). A count cap is the remedy if the measurement asks for one.
- **D3. Keep `get_outline` and `embedded_files` in one window each.** Reason: they are per item, not per
  page; MuPDF loads the outline tree whole in C; a Python split would hold PyMuPDF objects across windows.
- **D4. The measurement is a dev script, run by hand twice, with results in `docs/mcp/perf.md`; not a CI
  budget.** Reason: the corpus takes minutes to build and the numbers are machine-specific; `perf.md`
  already holds the MCP's measured numbers and their machine.
- **D5. The thresholds: 100 ms per window on ordinary documents, 1 s per engine call on hostile ones,
  10 times one call for a repeated whole-list walk.** Reason: 100 ms is where a stall in the window
  becomes visible; 1 s on a hostile file is the line past which a typed refusal is cheaper than the
  stall; the 10 times rule catches the N-squared cursor cost only where it matters.
- **D6. The per-version list cache (1025-2) only if rule 3 fails.** Reason: it adds state to the handle;
  without a measured need it is not worth it.

## Questions for the owner

- **Q1. Split `form_fields` per page now (recommended), or wait for the measurement?** Recommended: now.
  The code already shows a whole-document walk under one window, the fix is about 32 lines, and the
  baseline run still shows the before and after.
- **Q2. 100 ms per window on ordinary documents (recommended), or a looser 250 ms?** Recommended: 100 ms.
  The per-page walks already meet it by design, so it only flags real outliers.
- **Q3. Should the measurement become a nightly budget later?** Recommended: not now. Record two runs
  first; if a follow-up adds a count cap, a small budget test for that cap is better than a corpus-wide
  nightly run.
- **Q4. Which real large file for `--file`?** Recommended: one the owner already uses for testing, of at
  least 2,000 pages, run on the reference machine; the result records only its page count and size.
