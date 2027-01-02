# New blank PDF: create an empty document and edit it (issue #1122)

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1122](https://github.com/linguagraph/elanero-pdf-editor/issues/1122). A user wants to start a
new, empty PDF in Elanero, choose its page size, add pages, put text, images and shapes on them, and save
it as a new file. Today they must take an existing PDF, delete its content and save a copy.

**Where this note lives.** Desktop features outside Phase W and Phase M keep their design notes in
`docs/design/`, named `<issue>-<short-name>.md` (`772-organize-replace-pages.md`,
`827-organize-left.md` and seven more). This note follows that convention (`1122-new-blank-pdf.md`)
rather than `issue-1122.md`, which is the `docs/mcp/design/` style. It is not a PLAN.md item, so
implementation branches are `fix-1122-<slice-name>` and nothing is ticked in `PLAN.md` or
`docs/mcp/plan.md`.

The MCP side is issue #1123 (design `docs/mcp/design/issue-1123.md`). It is **blocked by slices 1 and 2
of this note** (§3), which it reuses.

Verified on `origin/main` at 778932db (2027-01-02). Production line counts exclude tests and generated
files, as AGENTS.md says.

## 1. Verified status

### 1.1 What exists

| Piece | Evidence |
| --- | --- |
| Engine: make an empty document | `Engine.new_document()` in `src/pdfeditor/engine/base.py:673`; MuPDF `src/pdfeditor/engine/mupdf/__init__.py:66-67` (`pymupdf.open()`) |
| Engine: insert a blank page of a given size | `Document.insert_blank_page(at, width, height)`, `engine/base.py:614`, under `capabilities.page_ops` (`:604`, `:120`); MuPDF `engine/mupdf/document.py:1292-1294` -> `engine/mupdf/pages.py:167-169` (`new_page`) |
| Engine: a document with no pages cannot be saved | `engine/mupdf/document.py:1434` ("the document has no pages, so it can't be saved") |
| Services already build documents from `new_document()` | `services/assembly.py:171`, `:249`, `:391`; `services/compare.py:323`; `services/signing/request.py:76`; `selftest.py:352-354` (new document, blank page, image stamp, OCR) |
| Engine tests for blank pages | `tests/engine/test_page_ops.py`, `tests/engine/test_page_marks.py`, `tests/actions/test_pages.py` use `insert_blank_page` |
| Action `pages.insert_blank` | `src/pdfeditor/actions/pages.py:56-58` (`InsertBlankPage(at, like_page=None)`), `:180-188`: it reads `session.document.page(ref_index).rect`, so the size is always copied from a page, and on a document with no page it fails with an index error instead of a clear refusal |
| Organize: Insert Pages > Blank page | `src/pdfeditor/ui/organize.py:255-264` (`InsertBlankPage(at, like_page=min(at, view.page_count - 1))`); dialog `ui/dialogs/pages.py:151` (`InsertPagesDialog`) |
| Open an in-memory document as an unsaved tab | `MainWindow.add_document`, `src/pdfeditor/ui/main_window.py:893-898`: new `DocumentSession`, `name_hint`, `undo_stack.mark_dirty()` (used for combined and extracted files) |
| Save on a document without a file goes to Save As | `main_window.py:1085-1089` (`save_target() is None` -> `save_as`) |
| Add text, images and shapes, undoable | `src/pdfeditor/actions/content.py:210` (`content.add_text`), `:226` (`content.add_image`), `:243` (`content.add_shape`), all `requires=("content_edit",)`; guide `docs/guide/editing.md` ("Add new text", "Add images", "Add shapes") |
| Refusal type for actions | `src/pdfeditor/actions/base.py:42` (`ActionError`), `:52` (`Refused`) |
| Shortcut settings | `main_window.py:432-434`: **Ctrl+N** (`StandardKey.New`) is **New Window**; `:576`: Ctrl+Shift+N is Go to Page; `docs/guide/keyboard-shortcuts.md:83` and `docs/guide/getting-started.md:44-45` document Ctrl+N as New Window |
| Start page has an "Open File…" button | `src/pdfeditor/ui/start_page.py:418` |
| Regenerated files that carry the action's fields | `src/pdfeditor/data/mcp/tools.json:3096` (`like_page` in `pages_insert_blank`), by `scripts/make_mcp_tools.py`; `web/app/src/webmcp/tools.generated.ts:2574`, by `scripts/make_web_mcp_tools.py` |

### 1.2 What is missing

- No "New Document" command anywhere (menu, ribbon, start page, shortcut).
- No page-size model: there is no A4/Letter table in `src/pdfeditor/model/` (searched for `595.`,
  `841.`, `"A4"`, `Letter`).
- `InsertBlankPage` cannot take a size.

### 1.3 Corrections to the issue body

- The issue says the action change regenerates `web/app/src/rpc/generated.ts`. It does not:
  `scripts/make_web_types.py` reads `pdfeditor.webapi.dto` and the engine call table, not the action
  dataclasses, and `generated.ts` has no `insert_blank` or `like_page`. The web calls
  `pages.insert_blank` with `{ at }` only (`web/app/src/organizer/OrganizerPanel.tsx:281`), which stays
  valid. `make_web_types.py --check` still runs and must pass unchanged.
- The files the change does regenerate are `tools.json` and `web/app/src/webmcp/tools.generated.ts`.

### 1.4 Not verified here

- Whether `content.add_text`, `content.add_image` and `content.add_shape` work on a page MuPDF has just
  created (no content stream, no resources). No test does this today (searched `tests/` for a new
  document followed by an add-text call). **To confirm** by the first test of slice 1; if one fails, the
  fix goes in `engine/mupdf/` with a contract test in `tests/engine/`, inside slice 1.

## 2. Design

### 2.1 Model: `pdfeditor.model.page_size` (pure)

A frozen `PageSize(width: float, height: float, name: str)` in points, with:

- presets `A3`, `A4`, `A5`, `LETTER`, `LEGAL` (portrait): A4 595.28 x 841.89, Letter 612 x 792, Legal
  612 x 1008, A3 841.89 x 1190.55, A5 419.53 x 595.28;
- `landscape()` (swaps the sides, keeps the name), `is_landscape`;
- `from_units(width, height, unit)` for `mm`, `in`, `pt`;
- `check()` that raises `ValueError` outside 3 to 14,400 pt per side (the PDF page-size limit without a
  UserUnit).

A new module, not `model/pages.py`, which holds labels and stamps. No Qt, no engine, no I/O (rule 3).

### 2.2 Service: `pdfeditor.services.blank` (headless)

```python
def create_blank(engine: Engine, size: PageSize, pages: int = 1) -> Document
```

Checks `engine.capabilities.page_ops` (rule 2) and raises `NotSupported` (a `ValueError` subclass in the
module) when it is off; checks `1 <= pages <= MAX_NEW_PAGES` (100) and `size.check()`; then
`engine.new_document()` and `insert_blank_page` once per page, through the `engine/base.py` Protocols
only. At least one page, because an empty document cannot be saved (`document.py:1434`). It takes no lock
itself: the document is new and not yet shared; callers that share it (the MCP core) hold the lock as for
every engine call.

The service ships to the web package automatically (`scripts/web_package.py` ships every module not in
`EXCLUDED`); no web code uses it in this issue.

### 2.3 Commands (rule 5)

- **Creating the document is not a mutation of an existing document**, so it is not on an undo stack.
  The new session starts with an empty undo stack and is marked dirty, exactly like a combined document
  (`main_window.py:893-898`). Closing the tab asks to save.
- **Every change after creation is a Command**: pages, text, images and shapes go through the existing
  actions, which use `snapshot` (`SnapshotCommand`).
- `InsertBlankPage` gains `width: float | None = None` and `height: float | None = None` (points). Both or
  neither; when given they win over `like_page`. Out-of-range sizes refuse (`Refused`, "The page size must
  be between 3 and 14,400 points."). On a document with no pages and no size the action refuses ("Choose
  a page size: this document has no page to copy it from.") instead of raising an index error. Still one
  `snapshot`, so undo and redo are unchanged.

### 2.4 Saving (rule 7)

No new save path. A new document has no file, so **Save** opens Save As (`main_window.py:1085-1089`),
which writes through the existing temp-file, verify-by-reopen, atomic-replace path. Nothing is written
when the document is created. Autosave and recovery treat it like a combined document.

### 2.5 UI

- **File > New Document…** (and a **New Document…** button on the start page next to Open File…) opens
  `NewDocumentDialog`: page size (A4, Letter, Legal, A3, A5, Custom with width and height in mm, in or
  pt), orientation (portrait, landscape), number of pages (1 to 100). The default size is the one last
  used; the first time it is Letter when `QLocale.system().measurementSystem()` is the US system, A4
  otherwise. Stored in the UI settings (`prefs/new_page_size`, `prefs/new_page_landscape`).
- The result opens through `add_document` as an unsaved tab named "Untitled.pdf" ("Untitled 2.pdf" for
  the next one in the window), with the default tool.
- The action is enabled only when `engine.capabilities.page_ops` is on; the content tools keep their
  `content_edit` requirement.
- **Shortcut**: **Ctrl+N** becomes New Document (the common convention); **New Window** keeps its menu item
  with no default shortcut. Both stay changeable on the Shortcuts page.
- **Organize > Insert Pages > Blank page** gains a size choice: "Same as page N" (default, today's
  behaviour), the presets, and Custom, with orientation. It passes `width` and `height` only when the
  user picks something other than "Same as page".
- A user reaches every text, image, shape and page tool with no other change, because the new tab is an
  ordinary session.

### 2.6 Web

Out of scope. The action change is additive and the web keeps calling it with `{ at }`. A web "New
document" is a follow-up issue, opened when slice 3 merges.

### 2.7 Rejected alternatives

- **A `Document.new_blank(size)` engine method.** `new_document()` and `insert_blank_page` already do it;
  a new Protocol method would need every backend to implement it.
- **A zero-page document with an "Add page" prompt.** It cannot be saved and every page tool would need a
  no-page case.
- **Making creation an undoable Command.** There is nothing to go back to; closing the tab is the undo.
- **Templates (lined, grid) or a first text box.** Not asked for; blank pages only.

## 3. Slice plan

Each slice is one PR on `fix-1122-<name>` from an up-to-date `origin/main`, at most 600 production lines.
The slice numbers are fixed: #1123 depends on slices 1 and 2 by number.

| # | Slice | Files | Estimate |
| --- | --- | --- | --- |
| 1 | **Model and service.** `PageSize` with presets and checks; `create_blank`; the content-on-blank-page tests of §1.4 first, with any engine fix they need. | new `src/pdfeditor/model/page_size.py`, new `src/pdfeditor/services/blank.py`; `engine/mupdf/` only if §1.4 fails | 130 (up to 250 with an engine fix) |
| 2 | **Action size option.** `InsertBlankPage.width`/`height`, the two refusals; regenerate `tools.json` and `tools.generated.ts`. | `src/pdfeditor/actions/pages.py`; generated `src/pdfeditor/data/mcp/tools.json`, `web/app/src/webmcp/tools.generated.ts` | 50 |
| 3 | **New Document.** Dialog, File menu item, start page button, Ctrl+N change, default-size setting; guide. | new `src/pdfeditor/ui/dialogs/new_document.py`, `ui/main_window.py`, `ui/start_page.py`, `ui/settings.py`, docs | 420 |
| 4 | **Organize blank-page size.** Size and orientation in `InsertPagesDialog`, passed to the action; guide. | `ui/dialogs/pages.py`, `ui/organize.py`, docs | 180 |

Order: 1, then 2, then 3 and 4 in either order. Largest slice: 3, about 420 lines.

## 4. Tests and where they run

Before each PR: `ruff check`, `ruff format --check`, `lint-imports`, `mypy`, `pytest`, as AGENTS.md says.

| Slice | Test | Where |
| --- | --- | --- |
| 1 | `PageSize`: presets in points, `landscape()`, mm and inch conversion, limits (2.9 and 14,401 pt refused) | `tests/unit/test_page_size.py`; desktop pytest and Pyodide |
| 1 | Engine contract: `new_document` + `insert_blank_page(0, w, h)` + save + reopen keeps the size; a document with no pages refuses to save | `tests/engine/test_page_ops.py` (Protocol level) |
| 1 | `create_blank`: page count and size; `page_ops` off raises with a fake engine; 0 and 101 pages refused | `tests/services/test_blank.py`; desktop pytest and Pyodide |
| 1 | **Round trip**: `create_blank(Letter, 2)` -> `content.add_text`, `content.add_image`, `content.add_shape` on page 0 of a session -> save to a file -> reopen in Elanero (text found, two pages, 612 x 792) -> opens in **pikepdf** and renders in **pypdfium2** with content pixels in the shape's rect | `tests/services/test_blank.py`; pikepdf and pypdfium2 through `tests.hostcheck.record` with `@host_check` (as `tests/unit/test_webapi_save.py` does), no module-level import, so no Pyodide skip-budget entry |
| 2 | `InsertBlankPage(at, width=595.28, height=841.89)` inserts an A4 page into a Letter document; undo and redo; only one of width and height refused; out-of-range refused; no size on an empty document refused with the message, not an `IndexError` | `tests/actions/test_pages.py`; desktop pytest and Pyodide |
| 2 | Drift: `make_mcp_tools.py --check`, `make_web_mcp_tools.py --check`, `make_web_types.py --check` (unchanged) | CI `checks` |
| 3 | Dialog: Letter landscape, 3 pages -> an unsaved tab "Untitled.pdf" with three 792 x 612 pages; Save opens Save As (patched file dialog) and writes the file; Ctrl+N triggers New Document; the last size is remembered; the action is disabled when `page_ops` is off | `tests/ui/test_new_document.py`, `gui` marker, `QT_QPA_PLATFORM=offscreen` |
| 4 | Insert Pages with "A4 landscape" into a Letter document gives an 841.89 x 595.28 page; "Same as page" keeps today's behaviour | `tests/ui/` Organize tests, `gui` marker, offscreen |

No Vitest or Playwright test is affected: the web UI does not change and the web keeps calling the
action with `{ at }`.

## 5. Docs

- `docs/guide/getting-started.md`: new section "Create a new PDF" after "Open a PDF"; the New Window
  sentence (`:44-45`) loses its Ctrl+N (slice 3).
- `docs/guide/keyboard-shortcuts.md`: Ctrl+N is New Document; New Window has no default shortcut (slice 3).
- `docs/guide/editing.md`: one line that the text, image and shape tools work on new blank pages
  (slice 3).
- `docs/guide/pages.md`, "Insert, delete, duplicate and rotate": the blank-page size choice (slice 4).

## 6. Risks

- **Content tools on a bare page** may assume a content stream or resources. Slice 1 tests this first and
  fixes it in the engine if needed (raising slice 1 to about 250 lines).
- **Ctrl+N changes meaning.** Users used to New Window lose the shortcut. The guide says so, and the
  Shortcuts page can restore it.
- **The action change alters the MCP and web tool schemas.** It is additive (optional fields), and the
  drift checks catch a missed regeneration.
- **Locale default may guess wrong.** The choice is remembered after the first use.

## 7. Questions for the owner

1. **Should creating a document be an undoable Command?** Recommended: no (§2.3).
2. **Ctrl+N for New Document, New Window without a default shortcut?** Recommended: yes (§2.5).
3. **Default page size?** Recommended: from the system's measurement system the first time, then the last
   one used.
4. **Web version too?** Recommended: a follow-up issue, opened when slice 3 merges.
5. **Templates or a first text box?** Recommended: no.

## Owner decisions

The owner delegated these decisions to the design agent. Each is recorded with its reason.

- **D1. Note location `docs/design/1122-new-blank-pdf.md`.** The existing convention for desktop
  features outside Phase W and M.
- **D2. No new engine method.** `new_document` and `insert_blank_page` cover it (§1.1).
- **D3. Pure `PageSize` in its own model module, service `create_blank` with at least one page and at
  most 100.** A page-less document cannot be saved; 100 bounds the memory an agent call (#1123) can ask
  for.
- **D4. Creation is not a Command; every later change is.** Matches combined and extracted documents.
- **D5. `InsertBlankPage` gets optional `width` and `height`, both or neither, with clear refusals.** The
  additive form keeps the web and existing MCP calls valid.
- **D6. Ctrl+N becomes New Document.** The convention users expect; New Window stays in the menu and can
  be given a shortcut again.
- **D7. Default size from the measurement system, then remembered.** Letter for the US system, A4 for
  everyone else, with no country list to maintain.
- **D8. Web out of scope; follow-up issue.** Keeps this issue desktop-only and small.
- **D9. Slice numbers are fixed** so #1123 can depend on slices 1 and 2.
