# Issue #1026: cap the characters one page may produce

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1026](https://github.com/linguagraph/elanero-pdf-editor/issues/1026), part of #884 (M6). It is
the follow-up that [security-fixes.md](security-fixes.md) section 2.5 and question Q3 asked for (owner
answer: yes, with its own design). #1004 bounds what the text index cache keeps; this note bounds what
one page's extraction may build.

Verified on `origin/main` at 1bb99bd1 (2026-12-25). Production line counts exclude tests, fixtures and
generated files, as AGENTS.md says.

## 1. Verified status

### 1.1 Where a page's text is produced

- **One engine method.** `PdfPage.text_page(with_chars=True)` (`engine/base.py:217`) is the only
  Protocol call that returns a page's text. The MuPDF backend (`engine/mupdf/page.py:152-200`) calls
  `self.fz.get_text("rawdict" | "dict", flags=...)` (`:153-154`) and converts every block, line, span
  and, with `with_chars`, every character into `model.text` dataclasses (`:157-193`). Nothing counts
  characters; the whole page is built.
- **Two more raw extractions in the backend.** `engine/mupdf/scan.py:106` (`info`, the scan check) and
  `:131` (`_invisible_lines`, the OCR text plan) call `fz.get_text("dict", ...)` on document pages.
  `engine/mupdf/content.py:718` extracts a scratch page the engine typesets itself (trusted, a few
  characters), and `page.py:420` (`_cell_text`) extracts one table cell with a clip.
- **Callers of `text_page`** above the engine: the text index (`services/text.py:183`), redaction
  verification (`services/redaction.py:137`), compare (`services/compare.py:272-273`), the exports
  (`services/export/text.py:33`, `layout.py:545`, `structure.py:238`, `fonts.py:150`), OCR
  (`services/ocr.py:144`), accessibility (`services/accessibility.py:202`), content editing
  (`engine/mupdf/content.py:195`), auto-tagging (`engine/mupdf/autotag.py:82`), the web text layer
  (`webapi/text.py:43`) and the self-test.
- **Callers of the index cache** (`TextIndexCache.get`, `services/text.py:174-197`): the desktop view and
  its select and annotate tools (`ui/view/document_view.py:166`, `ui/tools/select.py:82,190,253,284`,
  `ui/tools/annotate.py:126,164,175`), search (`services/search.py:64-97`, used by the search panel
  `ui/panels/search.py:141`), find-sensitive for redaction (`services/redaction.py:43-62`, used by
  `ui/protect_controller.py:202`), the MCP `get_text` and `search` tools (`mcp/read_tools.py:219`,
  `:253`, one cache per handle, `mcp/handles.py:101`, `:116`), and the web `extract` and `search` calls
  (`webapi/text.py:70`, `:122`).

### 1.2 What one page costs, measured

On this machine (PyMuPDF 2.2, Python 3.11), one 2,000 by 2,000 pt page with 200,000 characters
(500 lines of 400), scripts in the scratchpad, not committed:

| Step | Time | Python memory per character |
|---|---|---|
| `get_textpage` + `extractText()` (the count this note uses) | 0.04 s | about 1 byte (the string) |
| `get_text("rawdict")` alone | 0.52 s | 468 bytes |
| `MuPDFPage.text_page(with_chars=True)` | 1.55 s | 333 kept, 654 at the peak |
| `PageTextIndex` on top | 0.28 s | 64 more |

So a page costs about 8 microseconds and 650 to 720 bytes per character at the peak, all of it under
`ENGINE_LOCK` (the index is built inside `with self.session.lock`, `services/text.py:182-183`). A hostile
page with 2,000,000 characters (a few kilobytes of Flate-compressed `Tj` operators) holds the lock for
about 16 s and peaks near 1.4 GB, in the desktop window, an MCP handle or a Pyodide worker alike. The
#1004 cache bound does not help: it evicts after the build.

### 1.3 What is already bounded

- The MCP `get_text` returns at most 50,000 characters per call (`mcp/read_tools.py:33`, `:215-224`),
  but it slices `entry.text_cache.get(...).text` after the whole page is built (`:219`).
- The web text calls cap pages per slice and time (`webapi/text.py:4-9`), not characters in a page.
- Nothing in `engine/` or `services/` refuses a page for its text size. `grep -rn "too much text\|
  TextTooLarge\|MAX_PAGE_TEXT" src/` finds nothing.

## 2. Design

### 2.1 The engine refuses, with a typed error

1. **`engine/base.py`** gains `MAX_PAGE_TEXT_CHARS = 250_000` and
   `class TextTooLarge(EngineError)` with `page_index`, `chars` (the count) and `limit`, and a message
   "page N has too much text (X characters; the limit is Y)". The `text_page` docstring states the
   contract: it raises `TextTooLarge` when the page's plain text is longer than the limit. The Protocol
   signature does not change.
2. **The count comes before the expensive build.** A new helper in the MuPDF backend,
   `engine/mupdf/textlimit.py: checked_textpage(fz, flags, page_index) -> pymupdf.TextPage`, builds
   MuPDF's structured text once (`fz.get_textpage(flags=...)`), counts `len(tp.extractText())`, and
   raises `TextTooLarge` past the limit. Under the limit, the caller passes the same text page on
   (`fz.get_text(mode, flags=..., textpage=tp)`), so MuPDF does not lay out the page twice. The count is
   characters of the page's plain text with line breaks included, which is within a few percent of
   `len(PageTextIndex)` (it also counts one separator per line), so the cache budget and this limit
   measure the same thing.
3. **Every document-page extraction in the backend goes through it**: `MuPDFPage.text_page` (both
   modes) and the two calls in `scan.py`. The scratch page in `content.py:718` and the clipped cell in
   `page.py:420` stay as they are: the first is the engine's own typesetting, the second reads inside
   one cell after `find_tables` already ran on the page.
4. **The limit is read at call time** (`base.MAX_PAGE_TEXT_CHARS`, not imported by value), so tests
   lower it with `monkeypatch` instead of building a 250,000-character fixture.

Why refuse, not truncate (decision D1): a silent cut makes a careless caller lose text without knowing.
For find-sensitive and redaction verification that is a privacy leak: a mark the search never found, or
a leak the check never saw. An exception makes the default loud; the callers that must keep working
(the view, search) handle it on purpose, below. A prefix of the page in reading order would also be an
arbitrary, layout-dependent cut that no user could reason about.

### 2.2 The services: who handles the refusal, and how

1. **The index cache withholds the page.** `TextIndexCache.get` catches `TextTooLarge` and caches an
   empty `PageTextIndex` for that revision with `withheld` set to the error
   (`PageTextIndex.withheld_for(page_index, error)`, a classmethod; `withheld` is `None` for every normal
   index). It counts 0 characters toward `max_chars`. The page is not re-extracted on every mouse move:
   the empty index is cached like any other, and replaced when the page's revision changes. So the view
   and its tools see a page with no selectable text, and never get an exception on the GUI thread.
2. **Search reports what it skipped.** `search_document` gains a keyword `skipped: list[int] | None`,
   to which it appends each page whose index is withheld. Its return type does not change, so the
   self-test and other callers are unaffected.
3. **Find-sensitive reports it too.** `find_sensitive` takes the same `skipped` keyword and passes it to
   each `search_document` (deduplicated). Its result is used to place redaction marks, so a skipped page
   must reach the user (2.3).
4. **Redaction verification does not crash and does not pass.** `verify` catches `TextTooLarge` for a
   page and adds "page N: text couldn't be checked (too much text)" to `report.unverified`, the list
   that already holds "images couldn't be inspected" (`services/redaction.py:150`). The existing UI and
   MCP paths already show `unverified`.
5. **Everything else lets it propagate** (decision D2): compare, the exports, OCR, accessibility,
   auto-tagging and content editing. They run as jobs or commands that already show an `EngineError`'s
   message, so the user reads "page 12 has too much text (3,104,220 characters; the limit is 250,000)".
   Completing an export or a compare without a page's text would produce a wrong result silently.

### 2.3 The surfaces

- **MCP `get_text`.** A withheld page is a block `{"index": i, "text": "", "omitted":
  "page_text_too_large"}`, and the walk goes on to the next page, so one hostile page does not block the
  rest of the document. `search` adds `"skipped_pages": [...]` to its result when it skipped any (absent
  otherwise). Both descriptions in `mcp/catalogue.py` gain one sentence. `TextTooLarge` raised on any
  other MCP path (redaction, content objects) maps to `FILE_TOO_LARGE` with reason `page_text_too_large`
  in `mcp/errors.py:map_exception`: no new code, so `ALL_CODES`, the generated docs and the error table
  stay as they are, and it is not retryable (the security-fixes D7 pattern).
- **Desktop.** The search panel's status line adds "N pages not searched: too much text" when `skipped`
  is not empty. The protect dialog (find-sensitive) shows "Pages 4, 9 were not searched because they
  hold too much text. Check them by hand." next to the hits. No dialog is blocked.
- **Web.** `webapi/text.py:text_layer` builds its index through the same withheld rule (an empty layer,
  with a new `omitted: bool` field in `TextLayerResult`), `search` returns `skipped_pages` in
  `SearchResult`. `TextTooLarge` maps to `REFUSED` in `webapi/errors.py` for any other web path. The web
  search panel and the redaction mark-text flow show the same notice through `t()`, with keys in
  `en.ts`. `rpc/generated.ts` is regenerated by `scripts/make_web_types.py`; the web MCP `search`
  handler (`webmcp/readTools.ts`) passes `skipped_pages` through.
- **Guide.** `docs/guide/reading.md` (search), `docs/guide/security.md` (find-sensitive),
  `docs/guide/mcp.md` and `docs/guide/web.md` each gain one line naming the limit.

### 2.4 What this does not bound

MuPDF's own structured-text page (`fz_stext_page`, built by `get_textpage`) is still built in full
before the count; its C memory is about 60 to 80 bytes a character, roughly a tenth of the Python
build, and the content stream is still interpreted. Bounding that needs a custom MuPDF device that stops
at a count, which PyMuPDF does not expose. This note bounds the Python expansion, which is the part
that costs ten times more and that held the lock for seconds. Question Q3.

## 3. Slice plan

| Slice | Content | Production lines |
|---|---|---|
| 1026-1 engine | `engine/base.py` (`MAX_PAGE_TEXT_CHARS`, `TextTooLarge`, docstring, about 20); `engine/mupdf/textlimit.py` (`checked_textpage`, about 25); `engine/mupdf/page.py` and `scan.py` use it (about 10); `mcp/errors.py` and `webapi/errors.py` mappings (about 8) | about 65 |
| 1026-2 services | `services/text.py` (`withheld`, `withheld_for`, the catch in `get`, about 25); `services/search.py` (`skipped`, about 8); `services/redaction.py` (`find_sensitive` `skipped`, `verify` catch, about 15) | about 50 |
| 1026-3 desktop and MCP surfaces | `mcp/read_tools.py` (`omitted` block, `skipped_pages`, about 20); `mcp/catalogue.py` descriptions (about 4); `ui/panels/search.py` and `ui/protect_controller.py` plus its dialog (about 30); `docs/guide/` lines | about 55 |
| 1026-4 web surfaces | `webapi/dto.py` and `webapi/text.py` (about 20); `web/app/src/search/search.ts`, `SearchPanel.tsx`, the redaction mark-text flow and `webmcp/readTools.ts` (about 45); `i18n/en.ts` keys (about 4); `generated.ts` regenerated (not counted); `docs/guide/web.md` | about 70 |

Four PRs, about 240 production lines in all, each far under the cap. Order: 1, 2, then 3 and 4 in either
order (they touch different files). Slice 1 alone already stops the expensive build; until slice 2 merges,
a hostile page raises out of `TextIndexCache.get`, which is why slice 2 follows directly (decision D4).

## 4. Tests and where they run

Every test lowers the limit with `monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 100)` and uses an
existing text fixture, so no large file is built.

| Test | File | Runs in | Fails on main because |
|---|---|---|---|
| `text_page` on a page with more than 100 characters raises `TextTooLarge` with the page index, the count and the limit, in both modes; a page under the limit returns the same `TextPage` as before (compare with the limit raised) | `tests/engine/test_contract.py` | desktop pytest and Pyodide | no limit |
| A spy on `get_text` shows the rawdict build is never called for an over-limit page | `tests/engine/test_mupdf_text_limit.py` (new) | desktop and Pyodide | the build always runs |
| `scan.info` on an over-limit page raises `TextTooLarge` | `tests/engine/test_mupdf_scan.py` | desktop (`desktop_only` already) | no limit |
| `TextIndexCache.get` on an over-limit page returns an empty index with `withheld` set, does not re-extract on a second `get`, counts 0 characters, and re-extracts after the page's revision changes | `tests/services/test_text_search.py` | desktop and Pyodide | the exception escapes (after slice 1) or the page is built in full (on main) |
| `search_document` with `skipped=[]` over a document with one over-limit page finds the hits on the other pages and lists the page in `skipped` | `tests/services/test_text_search.py` | desktop and Pyodide | no `skipped` keyword |
| `find_sensitive` lists the skipped page; `verify` on a page with a mark reports it in `unverified`, not as `ok` with no leaks | `tests/engine/test_redaction.py` | desktop and Pyodide | no keyword; on main the full page is read |
| Compare and text export over a document with an over-limit page fail with `TextTooLarge` naming the page | `tests/services/test_compare.py`, `tests/services/test_export.py` | desktop | no limit |
| MCP `get_text` over three pages with the middle one over the limit returns three blocks, the middle one with `omitted`, and the cursor walk ends; `search` returns `skipped_pages` | `tests/mcp/test_read_tools.py` | desktop (`desktop_only`) | no limit |
| `map_exception(TextTooLarge(...))` is `FILE_TOO_LARGE`, reason `page_text_too_large`, not retryable | `tests/mcp/test_errors.py` | desktop | an `EngineError` falls through to `INTERNAL` |
| Search panel status line and protect dialog notice (`gui` marker) | `tests/ui/test_text_search_print.py`, `tests/ui/test_protect_ui.py` | desktop, offscreen | no notice |
| `text_layer` returns `omitted: true` and no chars; `search` returns `skipped_pages` | `tests/unit/test_webapi_text.py` | desktop and Pyodide | no field |
| The search panel and the mark-text flow show the notice for a reply with `skipped_pages`; the web MCP `search` passes it through | Vitest, next to `search.ts`, `markText.ts`, `readTools.ts` | Vitest | no field |

No editing feature changes, so the round-trip rule does not apply. Slice 4 touches no browser spec and
no engine worker code (`web/app/src/engine/`), so the AGENTS.md web-e2e gate does not apply; the PR
names Playwright as not run. `make_web_types.py --check`, `npm run typecheck`, `lint`, `format:check`
run with slice 4.

## 5. Risks

- **A real dense page is refused.** 250,000 characters is about 60 times a dense A4 page (3,000 to 4,000)
  and 8 times a 6-point A3 table. A CAD drawing or a map with very many labels can come close. The user
  can still view, render, annotate and redact by area on that page; only text selection, search and the
  text-based features on that page are refused, with a message naming the limit. Question Q1.
- **Behaviour change for features that worked slowly.** Compare or export of a document with such a page
  used to succeed after a long wait and now fails. That is the intended trade (decision D2); the message
  names the page, so the user can delete or rasterize it.
- **The count is a little above the index length** (line breaks), so a page just under the limit by
  `PageTextIndex` can be refused by a few percent. Harmless at this scale.
- **C memory is not bounded** (2.4). The gate still builds MuPDF's own text page.
- **`extractText` and `rawdict` must see the same text.** Both read the same `TextPage` built with the
  same flags, so they cannot diverge; the contract test compares a page under the limit before and after.

## Owner decisions

Decided here, for the owner's review, with the reason.

- **D1. Refuse with a typed `TextTooLarge`, not truncate.** Reason: a silent cut loses text where
  completeness matters (find-sensitive, redaction verification, compare, export); an exception is loud by
  default, and the two callers that must keep working handle it on purpose.
- **D2. The cache withholds the page; search and find-sensitive report it; verify marks it unverified;
  everything else fails with the message.** Reason: the view must never raise on the GUI thread, a search
  over the rest of the document is still useful if the skip is shown, and a compare or export with a
  missing page would be wrong without saying so.
- **D3. 250,000 characters per page, one constant for desktop, MCP and web.** Reason: measured, it bounds
  one page to about 180 MB at the peak and about 2 s under the engine lock; it is the MCP handle's cache
  budget (`MCP_TEXT_CACHE_CHARS`), so a page that passes always fits one handle's cache; it is far above
  any ordinary page. One constant keeps the three builds alike, and the Pyodide heap is the tightest of
  the three.
- **D4. Slices 1 and 2 merge back to back.** Reason: after slice 1 alone, the view would raise for an
  over-limit page. Both are small; slice 2's PR is opened right after slice 1 merges.
- **D5. MCP `get_text` marks the page `omitted` and goes on; other MCP paths get `FILE_TOO_LARGE` with
  reason `page_text_too_large`.** Reason: one hostile page must not stop a walk through the rest, and no
  new error code means no change to the generated docs or the error table.
- **D6. The scratch-page and table-cell extractions are not gated.** Reason: the first is the engine's own
  typesetting of a two-character sample, the second is clipped to one cell after the page was already
  analysed.

## Questions for the owner

- **Q1. 250,000 characters per page (recommended), or 500,000?** Recommended: 250,000. It is 60 times a
  dense page and keeps the lock under about 2 s; 500,000 doubles both the memory and the lock time to let
  through pages that are almost certainly generated, not read by people.
- **Q2. Refuse (recommended) or truncate to the first 250,000 characters?** Recommended: refuse. A
  truncated page looks complete to every caller that does not check a flag, and find-sensitive is one of
  those callers.
- **Q3. Open a separate issue for bounding MuPDF's own structured-text page (a counting device)?**
  Recommended: no, not now. It needs MuPDF device work that PyMuPDF does not expose, the C side is about a
  tenth of the cost this note removes, and the #1005 byte caps already bound the input. Revisit if a
  measurement shows the C build is still a problem.
- **Q4. Should the desktop show a per-page marker in the view for a withheld page (for example a small
  badge), beyond the search and protect notices?** Recommended: no. The notices appear where text is
  expected; a view badge is UI work for a hostile-file case.
