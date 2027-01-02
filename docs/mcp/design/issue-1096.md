# Issue #1096: content-check follow-ups from #1054

**Status: slice merged without WEBP (PR #1118, ff62321c on main); WEBP is a follow-up pending owner decision Q2.**

Issue: [#1096](https://github.com/linguagraph/elanero-pdf-editor/issues/1096), part of #1054. It lists
three follow-ups from the Sonnet review of #1095 (merged as 83f82c8a, slice 1 of #1054). The #1054 design
is `docs/merge/design/issue-1054.md`.

Verified on `origin/main` at 0eb6b04a (2027-01-02), PyMuPDF with MuPDF 1.28.7 (the desktop wheel).
Production line counts exclude tests, fixtures and generated files, as AGENTS.md says.

## 1. Verified status

### 1.1 The content check as merged

- `services/assembly.py:34-44`: `SNIFF_BYTES = 1024` and `_IMAGE_MAGIC` (PNG, JPEG, GIF87a, GIF89a, BMP,
  TIFF II and MM, JPEG XR).
- `services/assembly.py:52-60`: `sniff_kind` returns `PDF` when `%PDF-` is **anywhere** in the first
  1 KiB (`:56`), and only then tests the image magic at offset 0 (`:58`).
- `services/assembly.py:84-101`: `kind_mismatch` (name kind against content kind, `None` content included)
  and `check_source_kind`, which raises `SourceKindError`.
- `merge` checks every source with `check_source_kind` before any engine call: image branch
  `assembly.py:256`, PDF branch `:263`. MCP `merge_files` (`mcp/service_tools.py:259`) and the web job
  (`webapi/jobs.py:731`) call the same function. `check_page_image` (`actions/images.py:56`) refuses
  anything `sniff_kind` does not call `IMAGE`.
- `engine/mupdf/pages.py:192-201`: `insert_image_page` opens the bytes with `pymupdf.open(stream=image)`,
  **no file type**, and refuses a result that `is_pdf` or `is_reflowable`.

### 1.2 Item 1: the preview and merge disagree

`describe_source` (`services/assembly.py:163-167`) returns the mismatch error only when
`sniff_kind(head) is not None`; content of no known kind falls through to the image branch (`:168-177`) or
`engine.open` (`:178-183`). `merge` refuses that same content (`kind_mismatch` gives
"neither a PDF nor an image", `:90-91`).

Measured: SVG bytes open through `pymupdf.open(stream=...)` as a one-page document with format `SVG`,
`is_pdf` False and `is_reflowable` False, so the engine guard passes it and the Combine panel shows a
preview of an SVG named `.png` that merge then refuses. A `.pdf` with junk content disagrees only in the
message (`engine.open`'s "not a PDF document" against merge's "named .pdf but holds neither ...").

### 1.3 Item 2: text `%PDF-` inside an image makes it a PDF, twice

Measured with Pillow-made 8 by 8 images:

| Content | `%PDF-` at offset | `sniff_kind` today | `pymupdf.open(stream=...)`, no type | with `filetype="png"` |
|---|---|---|---|---|
| PNG, tEXt "see %PDF-1.7 spec" | 53 | `PDF` | fails ("no objects found") | opens, format Image |
| JPEG, COM "%PDF-1.4 inside" | 24 | `PDF` | fails | opens, format Image |
| TIFF, ImageDescription "%PDF-1.7" | 152 | `PDF` | fails | opens, format TIFF |
| plain PNG, JPEG, GIF, BMP, TIFF | none | `IMAGE` | opens | opens |
| plain WEBP | none | `IMAGE` | **fails at open** | opens lazily, but converting to a PDF page fails ("unknown image file format") |
| a PDF | 0 | `PDF` | opens, `is_pdf` | opens, `is_pdf` (guard refuses) |
| SVG | none | `None` | opens, format SVG | opens, format SVG |

So reordering `sniff_kind` alone is not enough: MuPDF's own content recogniser also takes such an image for
a PDF when no file type is given, and `insert_image_page` would then fail with "not a supported image".
A file type hint of `png` (or `image/png`) selects MuPDF's image handler, which then decodes by content;
the hint `image` does not work. The hint does **not** fix WEBP, which #1054 section 5 flagged as not opening
from a stream: measured on MuPDF 1.28.7 (PyMuPDF 2.3), a WEBP stream with the `png` hint opens lazily but
converting it to a PDF page fails with "unknown image file format", and without the hint it fails at open.
WEBP therefore stays refused, as on main (see 2.2 and Q2).

### 1.4 Item 3: the tests

- The round-trip test the #1054 design asked for (its section 4, row 4) exists in substance but predates
  #1095: `tests/services/test_combine_sources.py:75-93`, `test_merged_file_round_trips` (commit f3ecbc92,
  host checks added in a29ee626), merges a `.png` PNG and a `.pdf` PDF, saves, reopens and records
  `page_count_pikepdf` and `first_page_not_blank_pdfium`. It covers one image format only, so it does not
  guard the magic table or the sniff order, which is what the review was after.
- The engine contract test is `test_engine_refuses_a_pdf_as_an_image`,
  `tests/services/test_combine_sources.py:169-178`, using the module-level `ENGINE`, not the `engine`
  fixture of `tests/engine/conftest.py:9-12` that runs once per registered backend. `insert_image_page`
  contract tests live in `tests/engine/test_page_ops.py:66-82`.

No open PR touches these files (checked with `gh pr list --state open`).

## 2. Design

### 2.1 Item 1: the preview refuses what merge refuses, by the same function

`describe_source` returns `SourceInfo(error=f"this file is {mismatch}")` whenever
`kind_mismatch(path, head)` is not `None`: the condition `and sniff_kind(head) is not None` and the comment
above it (`assembly.py:163-166`) go. `kind_mismatch` is what `check_source_kind` calls in `merge`, so both
paths refuse exactly the same content:

- an image-named file whose content is a PDF or of no known kind (SVG, HTML, XPS, empty, garbage);
- a non-image-named file (`.pdf`) whose content is an image or of no known kind.

The preview's message is the merge's detail, e.g. "this file is named .png but holds neither a PDF nor an
image". "this image can't be read" stays for content with an image signature that the engine then cannot
decode (a truncated PNG), and `engine.open`'s message stays for a PDF signature the engine cannot open.

No engine change for SVG: the service check is the gate, as the #1054 design decided (its section 2.3);
a format-name guard in the engine would have to list MuPDF's format strings (`Image`, `TIFF`, `BMP`, ...).

### 2.2 Item 2: image signatures at offset 0 first, then the PDF search

`sniff_kind` becomes, in this order, over `head[:SNIFF_BYTES]`:

1. `IMAGE` when the head starts with one of the existing signatures, unchanged:
   PNG `\x89PNG\r\n\x1a\n`, JPEG `\xff\xd8\xff`, GIF `GIF87a` / `GIF89a`, BMP `BM`, TIFF `II*\x00` /
   `MM\x00*`, JPEG XR `II\xbc`, or WEBP `RIFF` at 0 with `WEBP` at 8-11;
2. `PDF` when `%PDF-` occurs anywhere in the head (leading junk stays accepted, as readers do);
3. `None` otherwise.

WEBP stays in step 1 as detection, as on main. This change does not make it supported: the engine still
refuses a WEBP merge (1.3), so a WEBP file fails in the engine, as it does on main. Supporting WEBP needs a
separate decode path (for example Pillow) and is a follow-up (Q2).

No signature starts with `%PDF-`, so a file that starts with it is still `PDF`. Anchoring the PDF search at
offset 0 instead was rejected: it breaks the leading-junk case that `sniff_kind` accepts on purpose
(`test_combine_sources.py:122`) and that MuPDF opens.

**And the engine opens the image with a hint.** `insert_image_page` (`engine/mupdf/pages.py:195`) becomes
`pymupdf.open(stream=image, filetype="png")`, with a comment that the hint picks MuPDF's image handler,
which reads the real format from the content, so an image whose metadata holds `%PDF-` is not opened as a
PDF. The `is_pdf` / `is_reflowable` guard stays: a real PDF still opens as a PDF under the hint and is
refused. This is needed in the same slice: without it item 2 only moves the refusal from the sniff to the
engine ("not a supported image") on every path (`merge`, MCP, web job, `pages.insert_image`,
`pages.insert_file`).

### 2.3 Item 3: the tests

- **Round trip over every supported image kind** (replaces `test_merged_file_round_trips`, same file): parametrised
  over `png`, `jpg`, `gif`, `bmp`, `tif` and `png` with a tEXt chunk holding `%PDF-1.7` (six cases; WEBP is
  not in the list, see 1.3). Each case writes an 8 by 8 red Pillow image under the matching suffix, merges it with `fixture_pdf("outline")`
  pages `[0, 2]`, saves, reopens with the engine (3 pages), and records `page_count_pikepdf` (pages=3) and
  `first_page_not_blank_pdfium` (page 0 is the red image).
- **Engine contract** moves to `tests/engine/test_page_ops.py` on the `ops` fixture (every registered
  backend): `insert_image_page` with PDF bytes raises `EngineError` (moved), and with a PNG whose tEXt holds
  `%PDF-1.7`, it inserts one page (new). WEBP is not in this contract: the engine refuses it on the `png`
  hint (1.3). The old test in `tests/services/` is deleted.

## 3. Slice plan

| Slice | Content | Production lines |
|---|---|---|
| 1096-1 | `services/assembly.py`: swap the two checks in `sniff_kind`, drop the condition and stale comment in `describe_source` (about 8); `engine/mupdf/pages.py`: the hint and its comment (about 3); `docs/guide/pages.md`: one sentence, "A file that is neither a PDF nor a supported image is refused too, whatever its name." | about 12 |

One PR, far under the 600-line cap. Branch `fix-1096-content-check`, from `origin/main`. The PR says
`Closes #1096` (all three items). No TypeScript, i18n or web UI change: the web reports the mismatch through
`INVALID_ARGS` as before, so no Vitest, Playwright or web-e2e gate.

## 4. Tests and where they run

| Test | File | Runs in | Fails on main because |
|---|---|---|---|
| `sniff_kind`: a PNG and a JPEG head with `%PDF-` after the signature are `IMAGE`; `b"BM" + b"%PDF-1.7"` is `IMAGE`; leading junk then `%PDF-` stays `PDF`; the existing asserts stay | `tests/services/test_combine_sources.py` (`test_sniff_kind_reads_content_not_name`) | desktop pytest and Pyodide | they are `PDF` |
| `describe_source` on an SVG named `x.png`: error "this file is named .png but holds neither a PDF nor an image", page count 0, no preview | same file | desktop and Pyodide | it previews |
| `describe_source` on `garbage.png` (text): the same mismatch message (existing assert at `:59` updated); on a PNG signature followed by junk: "this image can't be read" | same file | desktop and Pyodide | the message differs |
| Preview and merge agree: for each of SVG named `.png`, text named `.pdf`, empty `.pdf`, `describe_source` has an error and `merge` raises `SourceKindError` | same file | desktop and Pyodide | the SVG previews |
| Round trip over six image cases (2.3), pikepdf page count and pypdfium2 render via `tests.hostcheck.record` | same file | desktop; Pyodide runs the merge and records the host checks, `web_host_verify.py` runs them | the `%PDF-` PNG fails to merge |
| Engine contract: PDF bytes refused; `%PDF-` PNG inserts one page | `tests/engine/test_page_ops.py` | desktop and Pyodide | the PNG case raises |
| `check_page_image` passes a PNG whose tEXt holds `%PDF-` (desktop platform) | `tests/actions/test_pages.py` (next to the `image_unreadable` tests at `:238` and `:794`) | desktop and Pyodide | refused `image_unreadable` |

The implementer runs the AGENTS.md set (`ruff check`, `ruff format --check`, `lint-imports`, `mypy`, the
offscreen full `pytest`) and names the Pyodide run as left to CI's `web-pytest`.

## 5. Risks

- **A PDF with leading junk that starts with an image signature** (most likely `BM`, two bytes) is now
  sniffed as an image and refused under a `.pdf` name. MuPDF opens such a file as a PDF today (measured:
  `b"BM junk\n"` + a PDF). Such files are not known in practice; the refusal names what the file was taken
  for. See D3.
- **The `png` hint and JPEG XR.** Not measured (no JXR writer at hand). The hint only chooses MuPDF's image
  handler, which detects the format from the content; JXR went to that same handler without a hint. The
  implementer checks a JXR sample if one is at hand and otherwise names it as not verified in the PR.
- **The Pyodide MuPDF** may recognise content differently; the engine contract test runs there and would
  show it.
- **WEBP still does not combine** on the desktop or in MCP. The `png` hint does not make it convertible on
  MuPDF 1.28.7 (1.3), so this change does not keep the supported-suffix promise for `.webp`. Closing that gap
  needs a separate decode path, a follow-up (Q2).

## Questions for the owner

- **Q1. Is it right that the Combine preview now shows the merge's wording** ("this file is named .png but
  holds neither a PDF nor an image") instead of "this image can't be read" for a non-image? Recommended:
  yes. One message for one rule; the panel and the merge notice then say the same thing.
- **Q2. Support WEBP, and how?** Recommended: a follow-up outside #1096, with a separate decode path (for
  example Pillow). The earlier recommendation ("fold it into this slice, the same hint fixes it") rested on a
  wrong claim: the `png` hint does not make WEBP convertible on MuPDF 1.28.7 (1.3). #1118 merged without WEBP,
  and its tests exclude it with a comment. Owner decision still open.

## Owner decisions

Decided by the design agent (Opus), each with its reason, for the owner's review.

- **D1. Item 1 uses `kind_mismatch` unconditionally in `describe_source`.** Reason: it is the function
  `check_source_kind` uses in `merge`, so the two cannot drift again; a second rule for "unknown content"
  in the preview is what caused the disagreement.
- **D2. Item 2 orders the checks (signature at 0, then the PDF search) rather than anchoring the PDF check.**
  Reason: anchoring would refuse PDFs with leading junk, which readers and MuPDF accept and the existing
  test pins; the signatures are all at offset 0 anyway.
- **D3. Keep the two-byte BMP signature `BM`.** Reason: Pillow and MuPDF recognise BMP by the same two
  bytes; a stricter check would refuse BMPs that both read, to protect only a PDF-with-junk case not seen
  in practice.
- **D4. Add the `png` file type hint in `insert_image_page` in the same slice.** Reason: measured, MuPDF
  without a hint opens an image with `%PDF-` in its first bytes as a broken PDF, so the sniff change alone
  would turn a clear refusal into an engine error on every path; `image` is not a usable hint, `png` and
  `image/png` are, and the `is_pdf` guard still refuses a real PDF.
- **D5. No engine guard against SVG or other non-image documents.** Reason: the service check refuses them
  on every path, and a format-name list in the engine would be brittle across MuPDF versions (#1054 2.3).
- **D6. Replace the existing round-trip test with a parametrised one instead of adding a duplicate.**
  Reason: the old test already is the matching-name case for PNG; widening it to every signature guards
  the magic table and the sniff order, which a second PNG-only test would not.
- **D7. Move the engine contract test to `tests/engine/test_page_ops.py` on the `ops` fixture.** Reason:
  the #1054 design placed it there, and only that fixture runs it for every registered backend.
- **D8. One PR that closes #1096.** Reason: about 12 production lines, all three items touch the same
  function and test file.

## Not verified

- JPEG XR under the `png` hint (no sample at hand).
- The Pyodide MuPDF's behaviour for the table in 1.3; the desktop wheel was measured.
