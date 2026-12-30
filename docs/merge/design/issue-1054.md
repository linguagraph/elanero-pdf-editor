# Issue #1054: a merge source whose name and content disagree

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1054](https://github.com/linguagraph/elanero-pdf-editor/issues/1054), part of #884, a follow-up
to #1027 found in the review of #1053 (slice 1027-2). The merge chooses its image or PDF branch from the
source's file name, so a PNG named `x.pdf` skips the image pixel probe.

Verified on `origin/main` at c56f98c6 (2026-12-30), PyMuPDF 2.3 (MuPDF 1.28.7). Production line counts
exclude tests, fixtures and generated files, as AGENTS.md says.

## 1. Verified status

### 1.1 The branch is chosen by name

- `services/assembly.py:26-31`: `IMAGE_SUFFIXES` and `is_image(path)`, which reads only the suffix.
- `services/assembly.py:175-179`: `merge` reads an image-named source whole and calls
  `insert_image_page`; every other source goes to `engine.open` (`:182`). `describe_source`
  (`:89-97`, the desktop Combine preview) chooses the same way.
- Every caller decides by name too: MCP `merge_files` probes pixels only when `assembly.is_image(path)`
  (`mcp/service_tools.py:259-263`); the web job probes only image-named sources
  (`webapi/jobs.py:726-727`); the desktop Combine model marks a row as an image by name
  (`ui/combine/model.py:141`); `pages.insert_file` checks and inserts by `args.name`
  (`actions/pages.py:236-243`).

### 1.2 An image named .pdf is refused today, with no decode (the issue's case)

Measured with a header-only PNG whose IHDR declares 8,000 by 6,000 pixels (48 MP), saved as `x.pdf`:

- `pymupdf.open(path, filetype="pdf")` opens it as a one-page non-PDF document (`is_pdf` False,
  format `Image`) in 3 ms and about 0.5 MB, so MuPDF sniffs content and the `filetype` is only a hint.
- `engine.open` then refuses it: `_open_fz` raises `OpenError("not a PDF document")` when
  `not fz.is_pdf` (`engine/mupdf/document.py:95-97`). `assembly.merge` on that source raised the same
  error, resident memory up by 0.1 MB. Loading page 0 of the image document did not decode pixels either.

So the case the issue names is safe today, but only by an engine detail that no contract test pins, and
the user gets "not a PDF document" for a file whose name says it is one.

### 1.3 The other direction is a real gap: a PDF named .png takes the image branch

- `insert_image_page` opens the bytes with `pymupdf.open(stream=image)` and no file type
  (`engine/mupdf/pages.py:192-196`), so MuPDF opens any document it recognises and `convert_to_pdf()`
  copies its pages.
- Measured: a three-page PDF saved as `y.png` merged as three pages; a PDF encrypted with an owner
  password only (AES-256), saved as `z.png`, merged as one page.
- What that skips on the image branch: the PDF source check (`mcp/service_tools.py:452-464`), so MCP's
  encryption refusal (D21 of design 930) is bypassed; the outline depth guard and the page choice of the
  PDF branch; `convert_to_pdf` drops annotations and links. Pixel checks let it through, because an
  unreadable header is "left to the action" (`mcp/decode.py:103-115`) and the desktop
  `check_page_image` returns when the probe is None and no cap applies (`actions/images.py:59-64`).
- The web job is not affected on this side: `_check_merge_image` refuses a header Pillow cannot read
  (`webapi/jobs.py:700-701`). The desktop and MCP are.
- The same gap reaches `pages.insert_file` with a `.png` name and `pages.insert_image` on the desktop:
  both end in `insert_image_page` after `check_page_image` passes an unreadable header.

### 1.4 Existing work

No design note or open PR covers this (`gh pr list --state open` is empty; no `1054` in `docs/`). The
#1027 note (`docs/mcp/design/issue-1027.md`) and PRs #1052 and #1053 are merged and are the base here.

## 2. Design

### 2.1 Content sets the kind; a name that disagrees is refused

1. **`services/assembly.py` gains `SourceKind` (`PDF`, `IMAGE`) and `sniff_kind(head: bytes) ->
   SourceKind | None`**, a pure function over the first 1,024 bytes:
   - `PDF`: `%PDF-` anywhere in those bytes (MuPDF and other readers accept leading junk);
   - `IMAGE`: the magic of the formats in `IMAGE_SUFFIXES` only: PNG `\x89PNG\r\n\x1a\n`, JPEG
     `\xff\xd8\xff`, GIF `GIF87a`/`GIF89a`, BMP `BM`, TIFF `II*\0`/`MM\0*`, WEBP `RIFF....WEBP`, JPEG XR
     `II\xbc`;
   - `None` for anything else (XPS, EPUB, SVG, CBZ, HTML, empty).
2. **`name_kind(path)`** gives the kind the suffix promises (`.pdf` is `PDF`, `IMAGE_SUFFIXES` is
   `IMAGE`). `is_image` stays, for the UI's row labels.
3. **`check_source_kind(index, path, head)` raises `SourceKindError(index)`** (a `ValueError`, with the
   source's place like `SourcePagesError`) when the content kind is `None` or differs from the name kind.
   The message says what was found: "source 2 is named .pdf but holds an image".
4. **`merge` reads each source's head and calls the check before choosing the branch** (`:175`). An image
   source is already read whole there, so its head is the first bytes of `picture`, the same bytes that
   are inserted; a PDF source reads 1,024 bytes. The check runs on the bytes merge uses, so a file
   swapped after an earlier check is caught. `describe_source` does the same and returns
   `SourceInfo(error=...)` instead of raising.

### 2.2 The callers refuse early, on the same rule

- **MCP `merge_files`**: in the pre-loop (`mcp/service_tools.py:257-269`), read the head and call
  `check_source_kind` before the size and pixel checks, so nothing is opened for a mismatch.
  `map_exception` maps `SourceKindError` to `OPEN_FAILED` with reason `content_mismatch` and the
  source's index in `data`.
- **Web job**: `_convert_merge` (`webapi/jobs.py:704-735`) checks each `source.data` against its name and
  refuses with `INVALID_ARGS` at `args.sources[i].data`, the path #1053 already uses, so the Combine
  dialog marks the row with no TypeScript change. `_run_merge` maps a `SourceKindError` the same way.
- **Desktop Combine**: no UI change. The preview shows the error for the row; a merge that hits it ends in
  the existing "Couldn't combine the files: ..." notice (`ui/combine_controller.py:114-118`).
- **Page actions**: `check_page_image` (`actions/images.py:42`) refuses `image_unreadable` on every
  platform when `sniff_kind(data)` is not `IMAGE`. That closes `pages.insert_image` and the image branch of
  `pages.insert_file`. JPEG XR keeps working on the desktop (its magic is known even though Pillow cannot
  read it), so #1027 D2 stands. A `.pdf` name with image content is already refused by `engine.open`.

### 2.3 Defence in depth in the engine

`insert_image_page` (`engine/mupdf/pages.py:192`) raises `EngineError("not a supported image")` when the
opened document `is_pdf` or `is_reflowable`. The service rule is the real gate; this keeps a future caller
that skips it from copying a PDF's pages through the image path. MuPDF reports format `Image` for PNG,
JPEG and GIF but `TIFF` and `BMP` for those, so the guard is on `is_pdf` and `is_reflowable`, not on the
format name.

## 3. Slice plan

| Slice | Content | Production lines |
|---|---|---|
| 1054-1 content check | `services/assembly.py`: `SourceKind`, `sniff_kind`, `name_kind`, `check_source_kind`, `SourceKindError`, the calls in `merge` and `describe_source` (about 60); `engine/mupdf/pages.py`: guard (about 4); `mcp/service_tools.py`: pre-loop check (about 6); `mcp/errors.py`: mapping (about 3); `webapi/jobs.py`: `_convert_merge` check and `_run_merge` mapping (about 12); `actions/images.py`: kind check in `check_page_image` (about 4); `docs/guide/pages.md` (Combine) and `docs/guide/web.md`: one line each | about 90 |

One PR, well under the 600-line cap. Branch `fix-merge-source-kind`. The PR says `Closes #1054`.

## 4. Tests and where they run

Fixtures are built in the test: the header-only 48 MP PNG of #1005 and #1027
(`tests/mcp/test_image_pixels.py`), small PDFs made with the engine, and an owner-password-only PDF.

| Test | File | Runs in | Fails on main because |
|---|---|---|---|
| `sniff_kind` for each magic, leading junk before `%PDF-`, an SVG, an empty file and short input | `tests/services/test_combine_sources.py` | desktop pytest and Pyodide | no function |
| `merge` refuses the header-only 48 MP PNG named `x.pdf` with `SourceKindError(index)`, and a spy on `insert_image_page` and `engine.open` shows neither was called | `tests/services/test_combine_sources.py` | desktop and Pyodide | `engine.open` is called |
| `merge` refuses a three-page PDF named `y.png`, and the owner-password PDF named `z.png`; nothing is inserted | `tests/services/test_combine_sources.py` | desktop and Pyodide | they merge |
| A PDF and a PNG with matching names still merge, then save, reopen, open in pikepdf and render in pypdfium2 (round-trip rule), through `tests.hostcheck.record` under `@host_check` | `tests/services/test_combine_sources.py` | desktop; Pyodide records the host checks | regression guard |
| `describe_source` returns an error for both mismatches | `tests/services/test_combine_sources.py` | desktop and Pyodide | the image one previews a PDF |
| MCP `merge_files` with the 48 MP PNG named `.pdf`, and with the encrypted PDF named `.png`: `OPEN_FAILED`, reason `content_mismatch`, no file written | `tests/mcp/test_image_pixels.py` | desktop (`desktop_only`) | the encrypted PDF merges |
| Web job: both mismatches give `INVALID_ARGS` at `args.sources[i].data` before the job starts | `tests/unit/test_webapi_jobs.py` | desktop and Pyodide | the PNG reaches `engine.open` |
| `pages.insert_file` named `x.png` with PDF bytes, and `pages.insert_image` with PDF bytes: `Refused`, reason `image_unreadable`, page count and undo unchanged, on the desktop platform | `tests/actions/test_pages.py` | desktop and Pyodide | the PDF's pages are inserted |
| Engine contract: `insert_image_page` with PDF bytes raises `EngineError` | `tests/engine/` | desktop and Pyodide | it inserts |

No TypeScript or browser spec changes, so no Vitest and no web-e2e gate; the PR names Playwright as not
run.

## 5. Risks

- **A misnamed but valid file is now refused** (a PDF saved as `.png`, a photo named `.pdf`). It is rare,
  the message says what the file holds, and renaming fixes it. See Q1.
- **A file with junk before its header**: the PDF search covers 1,024 bytes, as common readers do. An
  image with leading junk is not one MuPDF opens either.
- **WEBP**: MuPDF 1.28.7 did not open a Pillow-made WEBP from a stream with no file type in a quick check
  here. That is outside this issue (the sniff accepts WEBP as before); the implementer notes it in the PR
  and a separate issue is opened if it reproduces.
- **Reading the head of a PDF source** costs one 1 KiB read per source.

## Questions for the owner

- **Q1. Refuse a source whose name and content disagree (recommended), or silently use the content's
  branch?** Recommended: refuse. Every UI decides a row's kind by its name (page ranges only for PDFs,
  the preview, the web dialog), so a silent switch would merge something other than what the row shows;
  a refusal keeps one meaning and is simpler to test.
- **Q2. Add the engine guard in `insert_image_page` (recommended)?** Recommended: yes. Four lines, and it
  pins the rule at the layer that actually opens the bytes.
- **Q3. Apply the rule to `pages.insert_image` and `pages.insert_file` too (recommended)?** Recommended:
  yes. They share the image path and the same gap.

## Owner decisions

The owner delegated these to the design agent; each is recorded with its reason, for the owner's review.

- **D1. Refuse mismatches; content is what is checked, the name what is promised.** Reason: the issue
  offers both; refusing keeps the row the user sees and the pages merged the same, and it closes the
  encrypted-PDF bypass found in 1.3 without a second policy for "PDFs that arrived as images".
- **D2. The check lives in `services/assembly.merge`, with early copies in MCP and the web job.**
  Reason: `merge` is the one path every caller ends in and it checks the bytes it uses, so a file swapped
  after an earlier check is still caught; the early copies refuse before any engine work and give each
  surface its existing error shape.
- **D3. Magic bytes, not Pillow, decide the image kind.** Reason: Pillow cannot read JPEG XR, which the
  desktop keeps (#1027 D2), and a magic table costs no parse.
- **D4. Fix the reverse direction (PDF named as an image) in the same slice.** Reason: it is the only
  direction with a real effect on main (1.3), it is the same rule, and the slice stays near 90 lines.
- **D5. No new web reason or TypeScript.** Reason: `INVALID_ARGS` at `args.sources[i].data` and
  `image_unreadable` are already worded by the front end, so the slice needs no Vitest or browser run.

## Not verified

- The MCP `merge_files` bypass with the encrypted PDF named `.png` was traced in code
  (`mcp/service_tools.py:257-269`, `:452-464`, `mcp/decode.py:103-115`) and reproduced at
  `assembly.merge`, not run end to end through the MCP server.
- The Pyodide engine was not run; the MuPDF behaviour above is the desktop wheel's.
