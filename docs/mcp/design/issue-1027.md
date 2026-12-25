# Issue #1027: a pixel cap for images inserted as pages

**Status: approved by the owner; slice 1027-1 in PR (number pending).**

Issue: [#1027](https://github.com/linguagraph/elanero-pdf-editor/issues/1027), part of #884 (M6). It is
the verification that [security-fixes.md](security-fixes.md) section 3.5 and question Q4 asked for
(owner answer: yes, as a separate issue). #1005 added the pixel cap to the MCP image paths; this note
checks the web build's path to `pages.insert_image` and designs the fix.

Verified on `origin/main` at 1bb99bd1 (2026-12-25). Production line counts exclude tests, fixtures and
generated files, as AGENTS.md says.

## 1. Verified status

### 1.1 The web build has no pixel cap on an inserted image page

- **The action checks nothing.** `pages.insert_image` (`actions/pages.py:252-256`) calls `ensure_idle`
  and `snapshot(... doc.insert_image_page(args.at, args.data))`. `pages.insert_file` sends an image
  (by its name's suffix, `IMAGE_SUFFIXES`) down the same engine call (`actions/pages.py:236-239`), also
  with no check.
- **The engine decodes it in full.** `engine/mupdf/pages.py:192-200` opens the bytes with
  `pymupdf.open(stream=image)` and calls `convert_to_pdf()`, which decodes the whole image. A PNG of a
  few kilobytes can declare 50,000 by 50,000 pixels: about 10 GB decoded, far past the wasm heap.
- **The check that exists is not called.** `check_image` (`actions/images.py:15-39`) reads the platform
  caps (`model/platform.py:27-30`; the web sets PNG and JPEG, 50 MiB and 25 MP,
  `webapi/platform.py:31-34`, `webapi/limits.py:62-63`) and probes the header with Pillow. Only the
  custom stamp (`actions/comment_tools.py:408`) and the content image edits (`actions/content.py:232`,
  `:284`) call it.
- **The web reaches both actions.** `actions.run` (`webapi/actions.py:62-73`) runs any name in the
  action registry with the caller's buffers, in the main engine worker, under the engine lock. The
  web organizer's Insert from file sends `pages.insert_file` with the file's own name
  (`web/app/src/organizer/insertFile.ts:25-30`), and its picker accepts every image suffix
  (`OrganizerPanel.tsx:491`, `ACCEPT` from `combine/sources.ts:5-18`: PNG, JPEG, TIFF, BMP, GIF, WEBP,
  JXR). `pages.insert_image` is not called by the web UI, but any caller of `actions.run` reaches it.
  The web MCP tool list does not expose either (`webmcp/tools.generated.ts` names only
  `pages.insert_blank`).
- **The only web image cap is elsewhere.** The job layer checks a watermark picture's bytes and pixels
  (`webapi/jobs.py:187-203`). Nothing does the same for a page made from an image.
- **What happens today on the web.** A small image that declares too many pixels is decoded in the main
  engine worker: an out-of-memory abort loses the worker and every open document in it, the documents'
  unsaved changes included. The worker cannot be cancelled mid-call (no SharedArrayBuffer, decision 5 of
  `docs/web/plan.md`).

### 1.2 Related gaps found while verifying

- **MCP `pages_insert_file` skips the #1005 check.** `IMAGE_PATH_FIELDS` (`mcp/decode.py:42-48`) lists
  `pages.insert_image` but not `pages.insert_file`. `pages_insert_file` fixes `name` to the file's own
  name (`mcp/decode.py:86-90`, catalogue `:760-766`), so a path ending in `.png` takes the image branch
  of `insert_file` with no pixel check. Its description says "PDF file", but the action takes images.
- **The desktop has no image check on these paths either.** The desktop caps are `None`, and the two
  actions never call `check_image`, so not even Pillow's own bomb check (about 179 MP,
  `services/image_input.py:24-34`) runs. Desktop callers: the organizer's insert from file
  (`ui/organizer/organizer.py:165`), Insert Pages (`ui/organize.py:280`) and Insert Image from Clipboard
  (`ui/organize.py:269`).
- **The web merge job** decodes image sources in a job worker (`webapi/jobs.py:714-742`, through
  `services/assembly.py:173-179`) with only the 1 GiB total byte check (`:704-709`). A job worker is
  discarded when it ends or fails, so an abort there loses no document; the risk is lower.

## 2. Design

### 2.1 One check, in the action, for both actions

1. **`actions/images.py` gains `check_page_image(data: bytes) -> None`**, next to `check_image`, sharing
   its messages and reasons:
   - the byte cap, when the platform sets one (`image_too_large`);
   - the header probe; Pillow's bomb check (`ImageTooManyPixels`) refuses with `image_too_many_pixels`
     on every platform;
   - an unreadable header is refused (`image_unreadable`) only when the platform sets a pixel cap,
     because then the pixels cannot be bounded; on the desktop (no cap) it is left to the engine, which
     already raises "not a supported image", so formats Pillow cannot read but MuPDF can (JPEG XR) keep
     working on the desktop;
   - the pixel cap, when the platform sets one (`image_too_many_pixels`).
   It does not check the format (decision D2): page insertion keeps the formats it takes today.
2. **Both actions call it before `snapshot`**: `pages.insert_image` (`actions/pages.py:252-256`) and the
   image branch of `pages.insert_file` (`:236-239`). Nothing reaches the engine for a refused image, and
   no undo step is made.
3. **The refusal is `Refused(message, reason=...)`**, the `check_image` shape. On the web that is
   `REFUSED` with the reason, which the front end already words (`web/app/src/rpc/errors.ts:82-85`,
   `error.REFUSED.imageTooManyPixels` and its siblings), so no TypeScript changes. On the desktop the
   organizer and the Insert dialogs already show a `Refused` message.
4. **The MCP gap is closed in the same slice**: `("pages.insert_file", "data")` joins
   `IMAGE_PATH_FIELDS`. A PDF's header is not an image Pillow reads, so `check_image_pixels` leaves it
   to the action (the existing rule, `mcp/decode.py:102-110`), and only images get the 40 MP MCP cap.
   The `pages_insert_file` description adds "or an image".

### 2.2 The desktop is covered too, by the bomb check only

The action is shared, so the desktop gets `check_page_image` with its caps (all `None`): only Pillow's
own bomb check applies. That refuses a header past about 179 MP, which decodes to about 716 MB at 4
bytes a pixel under the engine lock, and refuses nothing a camera or an ordinary scanner produces
(decision D3). No `PlatformCapabilities` value changes, so the desktop caps the security-fixes design
kept at `None` (its D5) stay `None`.

### 2.3 The web merge job, as a second small slice

`_convert_merge` (`webapi/jobs.py:682-711`) probes each image source's header before the job starts, with
the web's 50 MiB and 25 MP caps and the same unreadable rule, and refuses with `INVALID_ARGS` and the
source's path (the watermark check's shape, `jobs.py:194-203`). The job worker then never decodes a bomb.
It is a separate slice because it is a separate code path and the risk is lower (1.2).

## 3. Slice plan

| Slice | Content | Production lines |
|---|---|---|
| 1027-1 action check | `actions/images.py`: `check_page_image` (about 25); `actions/pages.py`: two calls (about 4); `mcp/decode.py`: one table entry (1); `mcp/catalogue.py`: description (1); `docs/guide/pages.md` and `docs/guide/web.md`: one line each | about 31 |
| 1027-2 web merge | `webapi/jobs.py`: image-source probe in `_convert_merge` (about 20); `docs/guide/web.md` line | about 20 |

Two PRs, about 51 production lines in all. Order: 1027-1 first (it closes the issue's path); 1027-2 after,
independent of it. The PR of slice 1 says `Part of #1027`, slice 2 `Closes #1027`.

## 4. Tests and where they run

The bomb fixtures are built in the test, header only, as in #1005 (`tests/mcp/test_image_pixels.py`): a
PNG whose IHDR declares 8,000 by 6,000 pixels (48 MP) with a few bytes of IDAT, and one past Pillow's
bomb limit (20,000 by 10,000, 200 MP). Nothing is decoded, so no large file is needed.

| Test | File | Runs in | Fails on main because |
|---|---|---|---|
| With the web platform configured, `pages.insert_image` and `pages.insert_file` (name `x.png`) refuse the 48 MP PNG with `image_too_many_pixels`, the page count and the undo version are unchanged, and a spy shows `insert_image_page` was never called | `tests/actions/test_pages.py` | desktop pytest and Pyodide | the engine is called |
| With the web platform, a 60 MiB image is refused with `image_too_large`, and bytes Pillow cannot read with `image_unreadable` | `tests/actions/test_pages.py` | desktop and Pyodide | no check |
| With the desktop platform, the 200 MP PNG is refused with `image_too_many_pixels`; the 48 MP PNG is not refused by the check (the spy sees the engine call) | `tests/actions/test_pages.py` | desktop and Pyodide | no check |
| A 1 MP PNG and a JPEG are still inserted on both platforms, then saved, reopened and opened in pikepdf and rendered in pypdfium2 (round-trip rule), those two through `tests.hostcheck.record` under `@host_check` | `tests/actions/test_pages.py` | desktop; Pyodide records the host checks | regression guard, passes on main |
| `actions.run` with `pages.insert_file` and the 48 MP PNG returns `REFUSED` with reason `image_too_many_pixels` | `tests/unit/test_webapi_actions.py` | desktop and Pyodide | the call reaches the engine |
| MCP `pages_insert_file` with a 48 MP PNG path gives `FILE_TOO_LARGE`, reason `image_pixels`; with a PDF path it inserts as before | `tests/mcp/test_image_pixels.py` | desktop (`desktop_only`) | no check on this field |
| The web merge job refuses a 48 MP PNG source with `INVALID_ARGS` naming `args.sources[i].data` before the job starts (slice 2) | `tests/unit/test_webapi_jobs.py` | desktop and Pyodide | the job runs |

No TypeScript changes, so no Vitest; no browser spec or engine worker code changes, so the AGENTS.md
web-e2e gate does not apply, and the PRs name Playwright as not run.

## 5. Risks

- **A web user inserting a TIFF, BMP or GIF over 25 MP is now refused.** 25 MP takes a 24 MP camera photo;
  larger scans were the ones that could abort the worker. The message names the limit.
- **A web user inserting a JPEG XR file is now refused** as unreadable: Pillow cannot read its header, so
  its pixels cannot be bounded. JPEG XR is rare; the desktop keeps it.
- **A desktop user inserting a large-format scan over about 179 MP is refused** (a 600 dpi A1 scan is
  about 140 MP and passes; 600 dpi A0, about 560 MP, does not). Question Q2.
- **A header that lies.** As in #1005, MuPDF decodes to the declared size and fails on extra data, so the
  declared size is the bound that matters.
- **A probe costs a Pillow header read.** Header only; no decode.

## Owner decisions

Decided here, for the owner's review, with the reason.

- **D1. The check sits in the action, not in the web RPC layer.** Reason: both `pages.insert_image` and
  `pages.insert_file` reach the engine through the action, whatever calls it (`actions.run`, the desktop
  dialogs, MCP); one check there covers every caller, uses the platform caps the web already sets, and
  reuses the reasons the front end already words.
- **D2. No format check for page insertion.** Reason: the organizer accepts TIFF, BMP, GIF, WEBP and JXR
  today and they work; the risk is the pixel count, not the format. Only an image whose header cannot be
  read is refused, and only where a pixel cap applies.
- **D3. The desktop is covered, by Pillow's bomb check only.** Reason: the action is shared, and a
  decompression bomb from a downloaded image freezes the window under the engine lock; Pillow's limit is
  its own published bomb threshold, far above any camera photo, so no desktop cap is introduced and the
  security-fixes D5 (no desktop platform caps) stands.
- **D4. Add `pages.insert_file` to the MCP image fields.** Reason: it is the same gap as this issue on the
  MCP side, found while verifying; one line, and the #1005 rule already passes PDFs through.
- **D5. The web merge job gets the same probe, as its own slice.** Reason: it decodes images too, but in a
  discarded job worker, so it is lower risk and a separate code path.

## Questions for the owner

- **Q1. Refuse an image Pillow cannot read on the web (recommended), or let the engine try it?**
  Recommended: refuse. Without a header the pixels cannot be bounded, and the main engine worker holds the
  user's documents; the only common format affected is JPEG XR.
- **Q2. On the desktop, Pillow's bomb check only (recommended), or no check at all?** Recommended: the bomb
  check. It costs a header read, refuses only headers past about 179 MP, and stops a few-kilobyte file from
  freezing the window; a user with a larger scan can rasterize it smaller first.
- **Q3. Ship the web merge probe (slice 1027-2)?** Recommended: yes. It is about 20 lines, and a job that
  is refused up front is better than one that aborts its worker after the upload.

## Owner answers

The owner accepted every recommended answer above:

- D1 (check in the action), accepted (recommended).
- D2 (no format check for page insertion), accepted (recommended).
- D3 (desktop covered by Pillow's bomb check only), accepted (recommended).
- D4 (`pages.insert_file` added to the MCP image fields), accepted (recommended).
- D5 (web merge probe as its own slice), accepted (recommended).
- Q1 (refuse an image Pillow cannot read on the web), accepted (recommended).
- Q2 (desktop: Pillow's bomb check only), accepted (recommended).
- Q3 (ship the web merge probe as slice 1027-2), accepted (recommended).
