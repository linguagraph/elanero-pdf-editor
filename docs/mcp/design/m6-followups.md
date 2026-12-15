# M6 follow-ups: deep-outline crash and a per-call size budget

**Status: proposed, for owner approval; no production code in this change.**

Stage issue: [#884](https://github.com/linguagraph/elanero-pdf-editor/issues/884) (M6). Both items
are residual risks that PR #997 (M6.2, adversarial fixtures) recorded and left open. Plan:
[../plan.md](../plan.md). Earlier design: [m1.md](m1.md) 2.7 to 2.9, [m0.md](m0.md) section 4.

Part A is the MuPDF crash on a deeply nested outline. Part B is a size budget for list results.
They are independent and can ship in either order.

## 1. Verified status (origin/main 7351a61b, 2026-12-15)

### 1.1 The crash (part A)

- **Where it happens.** PyMuPDF loads the outline as part of opening a file. `Document.__init__`
  calls `init_doc()` for any file that needs no password (`pymupdf/__init__.py:3055-3059` in the
  installed PyMuPDF). `init_doc()` calls `_loadOutline()` (`:5346-5349`), and that calls
  `mupdf.fz_load_outline` (`:4015-4024`). `Document.authenticate` calls `init_doc()` again after a
  password works (`:4275-4284`). So the outline is loaded inside `pymupdf.open`, before any of our code
  can look at the file.
- **Our open path.** `engine/mupdf/document.py:73-99` (`_open_fz`) calls `pymupdf.open` at `:76` or
  `:82`. `open_document` (`:168-188`) calls `_open_fz`, then `_authenticate` (`:139-155`). The MCP
  server reaches it from `HandleTable.open` (`mcp/handles.py:76-77`), after the path and size checks
  (`:67-73`) and before the page and encryption checks (`:78-84`). The desktop window, the web worker
  (`webapi`) and every service open through the same `open_document`.
- **Measured.** Hand-written PDFs with N nested outline levels (each item the only child of the one
  before), opened with `pymupdf.open` in a child process on Windows 11, PyMuPDF 2.2.0 and 2.1
  (MuPDF 1.28.6 in both):

  | Levels | `pymupdf.open` | Low-level `pdf_open_document` |
  |---|---|---|
  | 10,000 | opens | opens |
  | 10,500 | process dies, exit 127, "Windows fatal exception: stack overflow" in `fz_load_outline` | opens |
  | 12,000, 15,000, 30,000 | process dies the same way | opens |

  The C walk of the outline uses about 195 bytes of stack per level. The threshold moves with the stack
  size: with a 4 MB thread stack, 12,000 levels open. `python.exe`, `dist/Elanero.exe` and
  `dist/Elanero/Elanero.exe` all reserve 2,000,000 bytes (read from their PE headers), and Python
  threads on Windows get that reserve, so the MCP engine worker crashes at the same depth as the main
  thread. Linux threads (8 MB) would go to about 40,000 levels.
- **It cannot be caught.** A stack overflow in C ends the process. No `try` in Python sees it. The
  `--mcp` process dies, so the host loses every open handle, including unsaved edits on other
  documents.
- **The low-level open does not load the outline.** `pymupdf.mupdf.pdf_open_document` reads the
  trailer and cross-reference table only. It opened every file above. A prototype iterative walk over
  `/Outlines`, `/First` and `/Next` with that API stopped at depth 1,001 on the 15,000 and 30,000-level
  files in about 10 ms each, including the open.
- **Writing the fixture with PyMuPDF crashes too.** `Document.set_toc` calls `init_doc()`, so
  `scripts/make_fixtures.py`'s usual `set_toc` route dies at 15,000 levels (exit 127, no file written).
  The fixture has to be written as raw PDF bytes.
- **What exists today.** `OUTLINE_EXTEND_DEPTH = 1000` (`engine/mupdf/document.py:197-198`) bounds a
  different walk: `_outline_entries` (`:405-438`) walks the tree with an explicit stack and calls
  PyMuPDF's `_extend_toc_items` only when the deepest level is at most 1,000 (`:435-437`), because that
  helper is recursive as well. It runs after the open, so it cannot stop this crash.
  `OutlineItem.walk` is iterative (`model/outline.py`).
- **Two more recursive outline paths remain.**
  - `pages._prune_dangling_outline` (`engine/mupdf/pages.py:120-143`) still calls
    `get_toc(simple=False)` (`:122`), which recurses once per level in Python. Deleting pages from a
    document whose outline is about 1,000 levels deep raises `RecursionError` there.
  - `MuDocument.set_outline` (`document.py:465-490`) accepts any depth and calls `set_toc` (`:490`).
    An outline built deeper than the crash threshold, by the desktop bookmark panel or by repeated
    MCP bookmark actions, crashes the next `init_doc()`.
- **The existing fixture.** `adversarial_deep_outline` has 1,200 levels (`scripts/make_fixtures.py:
  815-821`). It is used by `tests/engine/test_mupdf_outline_walk.py:35-49` and
  `tests/mcp/test_adversarial.py:260`. The engine test is not marked `desktop_only`, so the web-pytest
  run under Pyodide opens a 1,200-level outline today and passes.
- **How refusals reach the host.** `map_exception` turns `OpenError` into `OPEN_FAILED` with no reason
  (`mcp/errors.py:124-125`). The web API maps `OpenError` to its own `OPEN_FAILED`
  (`webapi/errors.py:126`).

### 1.2 The size of list results (part B)

- **Per-string cap only.** Every document string in a result is cut at `FIELD_LIMIT = 1024`
  characters (`actions/base.py:23`, applied by `_document_row` in `mcp/read_tools.py:115-122`). No
  limit applies to a whole call. PR #997 recorded this as residual risk, and so do `docs/mcp/plan.md:163`
  and `docs/mcp/design/m0.md:437-439`.
- **Row caps.** `LIST_LIMIT = 200` rows (`mcp/list_tools.py:32`), used by `_walk` (`:35-59`) for
  annotations, redaction marks and page objects, and by `_flat` (`:62-69`) for attachments and form
  fields. `PAGE_INFO_LIMIT = 200` (`read_tools.py:30`, used at `:138`), `OUTLINE_LIMIT = 200` (`:34`,
  `:299`) and `HIT_LIMIT = 200` (`:33`, `:201-207`).
- **Worst cases today, counting the text block.** Each result also has a text block that repeats the
  document strings (`list_tools.py:91`, `read_tools.py:161`, `:315`).

  | Tool | Cut strings per row | Structured content | Text block | Total |
  |---|---|---|---|---|
  | `list_annotations` | name, contents, author | about 615,000 characters | about 205,000 | about 820,000 |
  | `list_form_fields` | name, value | about 410,000 | about 410,000 | about 820,000 |
  | `list_attachments` | name, file name | about 410,000 | about 410,000 | about 820,000 |
  | `list_redaction_marks` | name, overlay text | about 410,000 | about 205,000 | about 615,000 |
  | `get_page_info` | label | about 205,000 | about 205,000 | about 410,000 |
  | `get_outline` | title | about 205,000 | about 205,000 | about 410,000 |
  | `list_page_objects` | text | about 205,000 | about 205,000 | about 410,000 |

  JSON escaping makes this worse: a control character is written as `\u00XX`, six characters, so a
  hostile string of 1,024 control characters takes about 6,100 characters of JSON. A single file can
  produce the `get_page_info` case: one `/PageLabels` rule with a long prefix gives every page a
  1,024-character label. `adversarial_long_fields` already does this, on one page
  (`scripts/make_fixtures.py:881-892`).
- **The one budget that exists.** `get_text` stops at `TEXT_CHAR_LIMIT = 50_000` characters
  (`read_tools.py:32`, `:169-181`). It resumes inside a page with the cursor's `o` offset.
- **The cursors already resume at a row.** `_walk` keeps `(i, o)`, the page index and the row
  offset within it, and resumes in the middle of a page (`list_tools.py:44-57`). `_flat`,
  `get_page_info` and `get_outline` keep `i`, a row index. A budget that stops earlier fits these
  positions as they are. The cursor format does not change.
- **The web agent tools are a separate implementation.** `web/app/src/webmcp/readTools.ts:16-19`
  has its own 200-row caps. `pdfeditor.mcp` does not ship to the web (`scripts/web_package.py:38-42`).

## 2. Part A: refuse a deep outline before MuPDF loads it

### 2.1 Design

1. **Where: the engine layer, in `engine/mupdf/document.py`.** The crash is in the engine. It kills the
   desktop window, the web worker and the `--mcp` process the same way. The MCP file policy
   (`mcp/paths.py`) cannot do the check: it sits above the engine and may not parse PDF objects or
   import PyMuPDF (AGENTS.md rule 1). A check in the engine covers every way a file is opened, the
   MCP server included. The MCP layer only maps the refusal to its error code.
2. **A preflight walk before `pymupdf.open`.** A new function `_outline_depth_ok(source, password)` in
   `engine/mupdf/document.py`:
   - opens the source with `pymupdf.mupdf.pdf_open_document` (a path) or from a memory buffer (bytes).
     That open reads the trailer and cross-reference table and does not load the outline;
   - for an encrypted file, authenticates this low-level document first (see step 4), because the
     outline may sit in compressed object streams that cannot be read without the key;
   - walks `/Root /Outlines /First`, then `/First` and `/Next`, with an explicit stack and a set of
     visited object numbers, so a cycle ends the walk as MuPDF's own loader would. Depth counts
     `/First` nesting only, because MuPDF's loader recurses on children and loops over siblings;
   - stops as soon as the depth passes `OUTLINE_MAX_DEPTH`, and then raises the refusal;
   - drops the low-level document before returning.

   A damaged file that the low-level open cannot read raises the same error that `pymupdf.open`
   raises today, so `_open_fz`'s existing error handling (`:83-91`) applies unchanged.
3. **The limit: `OUTLINE_MAX_DEPTH = 1000`.** Refuse an outline with more than 1,000 nested levels.
   - It leaves about 10 times the measured margin (10,000 levels open with a 2 MB stack). It stays
     safe on stacks 4 times smaller, and on the Pyodide stack, which opens 1,200 levels in web-pytest
     today. Its exact wasm threshold has not been measured.
   - It equals `OUTLINE_EXTEND_DEPTH`. Every file that opens then gets its full bookmark styles, and
     the skip path at `document.py:436` is no longer reached from an opened file. That path is kept as
     a guard.
   - Real outlines are rarely more than 10 levels deep. A file with more than 1,000 levels is
     hostile or broken.
4. **Encrypted files.** `pymupdf.open` does not call `init_doc()` for a file that needs a password.
   `authenticate` does. So the walk has to run before that call:
   - `_authenticate` is generalised to work on the low-level document
     (`pdf_authenticate_password`), and it tries the string or the callback's candidates there;
   - the walk runs on the low-level document once it is unlocked;
   - `pymupdf.open` and `Document.authenticate` are then called with the one password that worked.

   The callback is still asked once per attempt, never twice for the same attempt. A file with an
   empty user password is unlocked by the low-level open itself, as by `pymupdf.open`.
5. **The error.** `engine/base.py` gets `class OutlineTooDeep(OpenError)`, with the message "the file's
   bookmarks are nested more than 1,000 levels deep, so it can't be opened safely". It is an
   `OpenError`, so the desktop open dialog and the web API show it with no change.
6. **The MCP code: `OPEN_FAILED`, reason `outline_too_deep`, not retryable.** `map_exception` checks
   for `OutlineTooDeep` before the plain `OpenError` branch (`mcp/errors.py:124`). No new error code is
   added, so `ALL_CODES` and the generated tool docs do not change. The reason token tells the host
   that a retry or a copy will not help. The message stays the fixed `OPEN_FAILED` text, as m1.md 2.3
   requires.
7. **Deep outlines can't be created either.** `MuDocument.set_outline` refuses a list deeper than
   `OUTLINE_MAX_DEPTH` with `ValueError` before it calls `set_toc`. That becomes `INVALID_ARGS` in MCP
   and an error message in the desktop bookmark panel. The engine never writes an outline that it
   would refuse to reopen, so a saved file always reopens.
8. **`_prune_dangling_outline` stops recursing.** It reads the outline through `_outline_entries`
   instead of `get_toc(simple=False)`. The entries have the same shape (the `test_mupdf_outline_walk`
   parity test checks this). This removes the `RecursionError` on deleting pages from a deep outline.
   The fix is small and touches the same file and the same risk, so it belongs in this slice.

Reload paths (`_reopen` at `document.py:723-726`, `load_state` at `:990-995`) reopen files and snapshots
that this engine wrote. With step 7 those outlines are within the limit, so they need no walk.

### 2.2 Slice A1 (one PR, about 150 production lines)

- `engine/base.py`: `OutlineTooDeep` (about 5 lines).
- `engine/mupdf/document.py`: `OUTLINE_MAX_DEPTH`, `_outline_depth_ok`, the encrypted-file
  reordering in `open_document`, and the depth refusal in `set_outline` (about 110 lines).
- `engine/mupdf/pages.py`: `_prune_dangling_outline` through `_outline_entries` (about 10 lines).
- `mcp/errors.py`: the `outline_too_deep` reason (about 5 lines).
- `scripts/make_fixtures.py` (not production): a small raw-PDF writer and two fixtures,
  `adversarial_too_deep_outline` (15,000 levels, the reported case) and
  `adversarial_limit_outline` (1,001 levels, one past the limit, and small). The existing
  `adversarial_deep_outline` drops from 1,200 to 1,000 levels, so it stays the accepted boundary.
- `docs/guide/` page for opening files: one sentence on the refusal.

### 2.3 Tests and where they run

| Test | File | Runs |
|---|---|---|
| The 15,000-level file is refused with `OutlineTooDeep` and the process lives. Opened in a **child process** (`sys.executable -c ...`), so a regression fails this test instead of killing pytest. The child prints the exception class, and the test asserts exit code 0 and `OutlineTooDeep`. | `tests/engine/test_mupdf_outline_depth.py` | desktop (Windows on PRs, Linux nightly); `desktop_only`, because Pyodide has no subprocess |
| The 1,001-level file is refused, in process. It cannot crash, because it is far under the threshold. | same file | desktop and Pyodide (web-pytest) |
| The 1,000-level `adversarial_deep_outline` opens and walks all 1,000 levels with styles (the updated walk test). | `tests/engine/test_mupdf_outline_walk.py` | desktop and Pyodide |
| A cyclic outline (`/Next` pointing back) is walked once and opens. | `test_mupdf_outline_depth.py`, raw fixture | desktop and Pyodide |
| An encrypted file (user password) with a 1,001-level outline is refused after the right password is given, and the callback is asked exactly once. | same file | desktop and Pyodide |
| `set_outline` with 1,001 levels raises `ValueError`, and the document is unchanged. | same file | desktop and Pyodide |
| Deleting a page from the 1,000-level fixture works (no `RecursionError`): edit, save, reopen, and the file opens in pikepdf and renders in pypdfium2 (round-trip rule). | `tests/engine/test_mupdf_outline_depth.py` with `@host_check` for the pikepdf and pypdfium2 checks | desktop; the host checks are recorded under Pyodide |
| Through the real `--mcp` stdio server: `open_document` on the 15,000-level file gives `OPEN_FAILED` with reason `outline_too_deep`, and a following `open_document` on `text_multipage` succeeds in the same process. | `tests/mcp/test_adversarial.py`, using the stdio child harness (`tests/mcp/stdio_child.py`) so a crash fails the test | desktop, `desktop_only` |

Every new test must fail on main: the subprocess tests with exit 127, the in-process tests because no
refusal is raised.

### 2.4 Risks

- **A second open costs time.** The preflight opens the file a second time. For an intact file this
  reads the cross-reference table only (about 10 ms measured with the walk). A damaged file is
  repaired twice. The M6.4 cold-open budgets run nightly. If they regress, the follow-up is to keep the
  low-level document and walk it again only for files that have `/Outlines`.
- **The wasm stack is not measured.** The limit relies on 1,200 levels passing in web-pytest today.
  The slice's Pyodide run opens the 1,000-level fixture, which is the case that matters.
- **The MuPDF semantics could drift.** If a later MuPDF also follows `/Last` or `/Prev`, or loads
  outlines in another way, the preflight could count differently from the loader. The 15,000-level
  subprocess test catches a crash, whatever the reason.
- **A legitimate file is refused.** Only above 1,000 levels. The message says why. The desktop
  app has no "open without bookmarks" option. Stripping the outline silently would change the file
  without telling the user, and an explicit option is out of scope here (question A2).

### 2.5 Questions for the owner

- **A1. Limit: 1,000 levels, refusing the file (recommended), or a higher limit such as 2,000?**
  Recommended: 1,000. It gives a 10 times margin on Windows and matches `OUTLINE_EXTEND_DEPTH`. The
  1,200-level fixture becomes 1,000. A limit of 2,000 keeps that fixture unchanged, but halves the
  margin, and the wasm margin is unknown.
- **A2. On the desktop, refuse, or offer to open without bookmarks?** Recommended: refuse, as in
  MCP and the web, with the message. Opening without the outline would need either a silent change
  to the document or new UI. That can be a later issue if a real file ever needs it.
- **A3. MCP code: `OPEN_FAILED` with reason `outline_too_deep` (recommended), or a new code?**
  Recommended: reuse `OPEN_FAILED`. A new code changes `ALL_CODES`, the generated tool docs and
  the guide's error table, for a case hosts handle the same way.

## 3. Part B: a per-call size budget for list results

### 3.1 Design

1. **What is counted: the JSON size of each row.** The cost of a row is
   `len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))`. This counts escapes as
   written, so 1,024 control characters cost about 6,100, not 1,024. It counts all fields, the cut
   document strings included. It is deterministic, does not depend on the SDK's serialiser, and costs
   one `json.dumps` per row, which is small next to the engine calls.
2. **The limit: `RESULT_CHAR_BUDGET = 50_000` characters of rows per call.** That matches
   `get_text`'s `TEXT_CHAR_LIMIT`, so every read tool has the same ceiling. With the text block, which
   repeats at most the document strings, a call is then at most about 100,000 characters: about the
   size of a `get_text` call today. For ASCII text that is inside the default limit that Claude Code
   applies to MCP tool output (`MAX_MCP_OUTPUT_TOKENS`, 25,000 tokens). Ordinary rows are 150 to 300 characters, so a call of ordinary
   rows still returns the full 200. Only results with long strings are affected.
3. **The rule.** A call adds rows while the row count is under the existing cap (200) **and** the next
   row fits in what is left of the budget. The first row of a call is always added, whatever its cost,
   so every call makes progress. One row is at most about 3 × 6,100 characters plus its fixed fields.
4. **The signal: `nextCursor`, as today. No error.** A call that stops at the budget returns the rows
   it has and a `nextCursor` at the first row it did not take (the `(i, o)` position in `_walk`, `i`
   elsewhere). Hosts already loop on `nextCursor`, so no host changes. An error would be wrong: the
   host could not make progress, and it is not an error. The tool descriptions change from "Up to 200
   per call" to "Up to 200 per call, fewer when entries are long; nextCursor resumes". This also adds
   the missing "nextCursor resumes" to `get_page_info` (`catalogue.py:183`). `tools.json` and the web
   copy are regenerated.
5. **One helper, every row list.** One function in `mcp/read_tools.py`, for example
   `class _Budget` with `fits(row) -> bool`, used by `_walk` and `_flat` (`list_tools.py`), and by
   `get_page_info`, `get_outline` and `search` (`read_tools.py`). The row count caps stay where they
   are. `search` rows are small (the query is at most 500 characters, `catalogue.py:209`), but they
   use the same helper, so no row list is left without a budget.
6. **Nothing else changes.** Not the cursor format, the signing, or the stale checks. A cursor issued
   before the change is from an earlier process and is already invalid (per-process key,
   `cursor.py:22`).

### 3.2 Slice B1 (one PR, about 80 production lines)

- `mcp/read_tools.py`: `RESULT_CHAR_BUDGET`, the helper, and its use in `get_page_info`,
  `get_outline` and `search` (about 45 lines).
- `mcp/list_tools.py`: the helper in `_walk` and `_flat` (about 20 lines).
- `mcp/catalogue.py`: the description wording for the 8 tools (about 15 lines). Regenerate
  `src/pdfeditor/data/mcp/tools.json` and `web/app/src/webmcp/tools.generated.ts`
  (`scripts/make_mcp_tools.py`, `scripts/make_web_mcp_tools.py`; generated, not counted).
- `scripts/make_fixtures.py` (not production): `adversarial_wide_rows`, 300 text annotations, each with
  a 2,000-character name, contents and author, and a 2,000-character page-label prefix on 300 pages.
  That is one file for both the annotation case and the page-label case.
- `docs/guide/` agent-access page: one line that long entries come back in smaller pages.

### 3.3 Tests and where they run

All in `tests/mcp/test_read_lists.py` and `tests/mcp/test_adversarial.py`, through the SDK client
harness. They are `desktop_only`, because `pdfeditor.mcp` does not ship to the web. They run on
Windows on PRs and on Linux nightly.

- For `list_annotations` and `get_page_info` on `adversarial_wide_rows`: each call's rows add up to at
  most `RESULT_CHAR_BUDGET` JSON characters, except a call with one row. The first call returns fewer
  than 200 rows and a `nextCursor`. Following the cursors returns all 300 rows, once each, in order.
- The same walk for `get_outline`, `list_attachments`, `list_form_fields`, `list_redaction_marks` and
  `list_page_objects`, with a budget monkeypatched to a small value on existing fixtures. This is the
  pattern of `test_read_lists.py:341`, so no new fixture per tool is needed.
- With the budget monkeypatched below one row's cost, each call returns exactly one row, and the walk
  still ends. This checks the progress rule.
- `adversarial_many_annotations` (500 short notes) still returns 200, 200 and 100 rows: ordinary
  documents are not affected.
- A 1,024-control-character string is counted at its escaped size, so the call holds fewer rows than
  the same length of plain letters.
- The existing `make_mcp_tools.py --check` and `make_web_mcp_tools.py --check` drift checks cover the
  new descriptions.

The first and fourth tests fail on main: today the first call returns 200 rows of about 615,000
characters.

### 3.4 Risks

- **Hosts that stop after one page.** A host that reads only the first call sees fewer rows for
  long-string documents than before. The descriptions say so, and `nextCursor` is already the contract.
- **Hidden quadratic cost.** One `json.dumps` per row is linear. It is measured against the M6.4
  `get_text` budget row on `perf_mixed_1000` only if a list tool joins the budgets later.
- **The web agent tools stay unbudgeted** until slice B2 (question B2).

### 3.5 Questions for the owner

- **B1. Limit: 50,000 characters of rows per call, the same as `get_text` (recommended), or a
  smaller one such as 25,000?** Recommended: 50,000. It is one number across the read tools. It keeps
  ordinary results unchanged, and it bounds a call at about 100,000 characters including the text
  block, down from about 820,000.
- **B2. Port the budget to the web agent tools (`webmcp/readTools.ts`) in a second slice?**
  Recommended: yes, as slice B2 (about 60 lines of TypeScript, Vitest), after B1 merges, so both
  surfaces behave the same. It is not needed to close #884, which is about the desktop server.
- **B3. Signal: `nextCursor` only (recommended), or also a `limited: true` flag?** Recommended:
  `nextCursor` only. It already means "more rows". A flag adds schema with no action for the host
  that differs from following the cursor.

## 4. Order and tracking

- A1 and B1 are independent. Recommended order: A1 first, because it is a process crash and B1 is
  output size.
- Neither ticks an M6 task by itself. A1 closes the deep-outline residual risk in M6.2, and B1 closes
  the per-call budget residual risk. When both are merged, the M6.2 line in `docs/mcp/plan.md:163`
  loses its "partial" note, and M6.2's tick in #884 stands. The M6.1 security review (resource
  exhaustion) cites both.
- Each slice gets a Sonnet review before merging, under the usual procedure.
