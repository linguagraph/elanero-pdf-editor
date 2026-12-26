# Annotation rect drift on PyMuPDF 2.3 (#1074)

**Status: proposed, for owner approval; no production code in this change.**

PR #1074 moves PyMuPDF from 2.2 to 2.3. On 2.3 a bordered square or circle moves inwards on every
edit, and the PR fails engine tests because of it. The owner chose to fix the engine first, then
move to 2.3. This note gives the cause (measured), the fix, and the slices.

## Verified status (origin/main, 2026-12-26)

Write side, `src/pdfeditor/engine/mupdf/annots.py`:

- Squares and circles are written with `/Rect` itself, not with MuPDF's `set_rect()`
  (`_EXACT_BOX_TYPES`, lines 72-75; `_write_box`, lines 147-153). `add()` calls `_write_box`
  after the constructor (lines 435-437), `update()` calls it before the properties
  (lines 450-457). The docstring of `_write_box` (line 150) states the assumption this change
  breaks: "Read-back is `annot.rect`, which is /Rect, so the rect written is the rect read."
- FreeText callouts are written as `/CL`, `/Rect` (box plus line) and `/RD` (lines 156-177).
  `callout_box` (lines 180-191) reads the box back as `annot.rect` minus `/RD`.
- The other rect types (Text, FreeText without a callout, Stamp, FileAttachment, Caret) are
  moved with `annot.set_rect()` (line 467). A FreeText whose callout was removed gets a plain
  `/Rect` with `/RD` cleared (lines 459-465).
- Vertex types (Line, Polygon, PolyLine, Ink, text markup) write their vertices; MuPDF derives
  `/Rect` from them (lines 468-487).

Read side, `src/pdfeditor/engine/mupdf/page.py`, `_annot_model` (lines 440-523): the model rect
is `annot.rect` (line 467), or `callout_box(...)` for a callout (lines 472-476), turned into
visible space by `_vrect` (line 492). `annot.rect` is the only other read of the rect in the
backend, apart from `created = annot.rect` for a new image stamp (annots.py line 380, no `/RD`
there).

Tests that encode the behaviour:

- `tests/engine/test_annotations_write.py` lines 455-574 (issues #163, #164, #170):
  `test_bordered_box_reads_back_the_rect_it_was_written_with` (add, three updates, delete and
  re-create, save, reopen, pikepdf keys, pypdfium2 render, all at `BOX` within 0.01 pt) and
  `test_degenerate_box_is_refused_and_leaves_the_square_unchanged` (the square is still at `BOX`
  after a refused update).
- `tests/engine/test_callouts_stamps.py` covers callout create, move and reopen.
- `tests/engine/test_shared_objects.py` lines 75-168 moves a shared circle and asserts its
  `rect.x0` after the move.
- `tests/engine/test_mupdf_scan.py` line 40 asserts the OCR form name `fzFrm0` (a separate 2.3
  change, already handled by ce99358c on the PR branch).

The repo `.venv` currently has PyMuPDF 2.3 installed (from the PR branch); the engine tests on
main were run with it, see "Failing on 2.3" below.

## Measurements

Scratch scripts outside the repo, two scratch venvs: PyMuPDF 2.2 (MuPDF 1.28.6) and PyMuPDF
2.3 (MuPDF 1.28.7). Page 595 x 792, box `(100, 50, 200, 110)` in MuPDF's top-down space, which is
`/Rect [100 682 200 742]`. Each step follows the engine: write `/Rect`, `set_border`,
`update()`; an "update" writes back the rect it read.

### Square and circle, engine flow (read `annot.rect`, write it back)

Squares and circles gave identical numbers, so one table serves both. "x0" is the left edge of
`annot.rect`; the other three edges move the same amount.

| Width | Version | After create: `annot.rect` / stored `/Rect` | After update 1 | Update 2 | Update 3 | `/RD` |
|---|---|---|---|---|---|---|
| 0 | 2.2 | 100..200 / `[100 682 200 742]` | 100 / `[100 682 200 742]` | 100 | 100 | `[1 1 1 1]` |
| 1 | 2.2 | 100..200 / `[100 682 200 742]` | 100 / unchanged | 100 | 100 | `[1 1 1 1]` |
| 2 | 2.2 | 100..200 / `[100 682 200 742]` | 100 / unchanged | 100 | 100 | `[1 1 1 1]` |
| 0 | 2.3 | **101..199** / `[100 682 200 742]` | 102 / `[101 683 199 741]` | 103 | 104 | `[1 1 1 1]` |
| 1 | 2.3 | **101..199** / `[100 682 200 742]` | 102 / `[101 683 199 741]` | 103 | 104 | `[1 1 1 1]` |
| 2 | 2.3 | **101..199** / `[100 682 200 742]` | 102 / `[101 683 199 741]` | 103 | 104 | `[1 1 1 1]` |

The same on a page with `/Rotate 90`.

### What the inset is

It is not half the border width. It is `/RD`:

| Case (2.3) | `/RD` | `annot.rect` | stored `/Rect` |
|---|---|---|---|
| square, width 0 or 2 | `[1 1 1 1]` | inset 1 | full |
| square, width 4 | `[2 2 2 2]` | inset 2 | full |
| square, width 6 | `[3 3 3 3]` | inset 3 | full |
| square, `/RD` removed | none | full | full |
| square, `/RD [5 5 5 5]` (as another writer may store it) | 5 | inset 5 | full |
| FreeText callout | `[52.4 190 0 0]` | the text box (already minus `/RD`) | box plus line |
| FreeText, Stamp, Text, FileAttachment with `/RD [5 5 5 5]` forced | 5 | inset 5 | full |
| Line, Polygon, Ink, Highlight | none | full, with a `UserWarning` "using annot bounds" | full |

On 2.2 `annot.rect` is the full `/Rect` in every row. So 2.3 changed `Annot.rect` (it now calls
MuPDF's `pdf_annot_rect`) to mean "`/Rect` minus `/RD`". On 2.3 `annot.bounds` gives the full
`/Rect`, but 2.2 has no `bounds`.

On 2.3, `set_rect()` uses the same meaning: `set_rect(r)` stores `r` plus `/RD`, so for the types
moved with `set_rect()` the read and the write agree (three read-then-`set_rect` cycles left a
Stamp, Text and FileAttachment with `/RD 5` where they were). The drift happens only where the
engine reads with `annot.rect` and writes `/Rect` directly: squares, circles, and callouts.

### Callouts double-subtract on 2.3

`callout_box` subtracts `/RD` from `annot.rect`, which on 2.3 has already had `/RD` subtracted.
When the leader line runs above or below the box, the second subtraction gives an empty box and
`callout_box` falls back to `annot.rect` (line 191), which happens to be right: that is why
`tests/engine/test_callouts_stamps.py` passes on 2.3. A leader line beside the box is not caught.
Measured through the engine (box `(100, 100, 250, 160)`, line from `(70, 130)` to
`(100, 130)`):

| Version | After add | Update 1 | Update 2 | Update 3 | `/RD` after |
|---|---|---|---|---|---|
| 2.2 | x0 100 | 100 | 100 | 100 | `[30 0 0 0]` |
| 2.3 | x0 **130** | **190** | 190 | 190 | `[120 0 0 0]` |

### The fix, measured

Reading the stored `/Rect` (from `xref_get_key(xref, "Rect")`) and writing it back: after three
updates the square and the circle with width 2 still have `/Rect [100 682 200 742]`, on 2.2 and
on 2.3.

## Failing on 2.3

`pytest tests/engine -n auto` on main with PyMuPDF 2.3 installed: 7 failed, 433 passed.

| Test | Cause |
|---|---|
| `test_annotations_write.py::test_bordered_box_reads_back_the_rect_it_was_written_with[square]` | square drift |
| `test_annotations_write.py::test_bordered_box_reads_back_the_rect_it_was_written_with[circle]` | circle drift |
| `test_annotations_write.py::test_no_fill_removes_the_interior_colour` | square drift |
| `test_annotations_write.py::test_degenerate_box_is_refused_and_leaves_the_square_unchanged` | square reads inset |
| `test_shared_objects.py::test_shared_annotation_keeps_its_id_on_the_edited_page` | circle reads inset |
| `test_mupdf_scan.py::test_old_style_ocr_form_is_hidden_and_convertible` | generated form name (ce99358c) |
| `test_mupdf_incremental.py::test_version_is_the_locked_pymupdf` | lock file, not code (slice 2) |

The first five are this note's bug. No current test catches the callout case above.

## Design

One rule: **the engine reads back the rectangle in the same convention it wrote it.**

1. A helper in `annots.py`, `stored_rect(doc, fz_page, xref) -> pymupdf.Rect | None`, reads
   `/Rect` with `xref_get_key` (a missing or malformed array gives `None`) and converts it from
   PDF space with the inverse of `space.visible_to_pdf(fz_page)`, the exact inverse of
   `_pdf_rect` that writes it. It returns MuPDF's unrotated page space
   (`... * fz_page.derotation_matrix`) so `_annot_model` keeps calling `_vrect` as it does now.
   It does not depend on what `Annot.rect` means in a given PyMuPDF version.
2. `_annot_model` uses `stored_rect` instead of `annot.rect` for:
   - `SQUARE` and `CIRCLE` (written by `_write_box`);
   - the vertex types `LINE`, `POLYGON`, `POLYLINE`, `INK`, the four text markups and
     `REDACT`, whose `/Rect` MuPDF derives itself. The values are the same as now on both
     versions (measured for Line, Polygon, Ink and Highlight; PolyLine, the other markups and
     Redact are not measured, and slice 1's tests must show them equal before they are
     included), and 2.3 stops warning on every read.
   It falls back to `annot.rect` when `stored_rect` returns `None`.
3. `callout_box` starts from `stored_rect` instead of `annot.rect`, so `/RD` is subtracted once.
4. Text, Stamp, FileAttachment, Caret and FreeText without a callout keep `annot.rect`, because
   they are written with `set_rect()`, and `set_rect()` and `annot.rect` agree on both versions.
   Changing their read without changing their write would start a drift on 2.3 when `/RD` is
   present.
5. The `_write_box` docstring is corrected: read-back is the stored `/Rect`, not `annot.rect`.

What changes for users:

- On PyMuPDF 2.2: nothing. `annot.rect` equals the stored `/Rect` for every type changed above
  (measured), and no write changes. Saved files are byte-for-byte what they are today.
- On PyMuPDF 2.3: squares, circles and callouts read back where they were written and stay
  there through edits. A square drawn by another program with a large `/RD` (for example a
  cloudy border) reads as its full `/Rect`, as it does on 2.2 today.
- Existing saved files are not rewritten. A file already edited with a 2.3 build (only possible
  from the PR branch; no release shipped 2.3) keeps the shrunk `/Rect` it was saved with.

The web build is unaffected either way: it pins PyMuPDF 1.28.2 (`web/spike/versions.json`), and
the new read does not depend on the PyMuPDF version.

## Slice plan

### Slice 1: read-back from the stored /Rect (on 2.2) — about 40 production lines

Branch `fix-annot-rect-readback`, from `origin/main`, still on PyMuPDF 2.2.

- `annots.py`: `stored_rect`, `callout_box` change, `_write_box` docstring (about 25 lines).
- `page.py`: choose `stored_rect` for the types listed in Design step 2 (about 15 lines).

Tests (desktop pytest on Windows, `tests/engine/`, also run in web-pytest under Pyodide unless
marked `desktop_only`; pikepdf and pypdfium2 checks go through `tests.hostcheck.record`):

- Parametrize `test_bordered_box_reads_back_the_rect_it_was_written_with` over border widths
  0, 2 and 6 (6 gives `/RD [3 3 3 3]`, the case that drifts by more than 1 pt).
- New: a square and a circle with a foreign `/RD [5 5 5 5]` (written with the raw-object test
  helper) read back as the full `/Rect`, and an update with an unchanged model leaves `/Rect`
  byte-equal. Save, reopen, `annot_keys_pikepdf`, `render_pdfium`.
- New: a callout whose leader line runs beside the box (the measured case: box
  `(100, 100, 250, 160)`, line `(70, 130)` to `(100, 130)`), created, updated three times with an
  unchanged model, saved and reopened, keeps its box and its `/CL` within 0.01 pt. The existing
  callout tests use lines above or below the box, which the empty-box fallback hides, and allow
  1.5 pt.
- New: reading a Line, Polygon and Ink annotation raises no `UserWarning`
  (`warnings.catch_warnings` with `simplefilter("error")`), and gives the same rect as
  `annot.rect` on 2.2.
- All existing annotation tests stay green on 2.2. These are the tests that show the fix: run the
  same `tests/engine` set once by hand with PyMuPDF 2.3 installed and record the result in the
  PR body (CI on this branch runs 2.2 only).

### Slice 2: adopt PyMuPDF 2.3 — about 5 production lines

On the PR #1074 branch after slice 1 merges (merge `origin/main` into it, plain push), or a new
branch `phase-deps-pymupdf-2-3` if Dependabot's branch is closed.

- `pyproject.toml`: `pymupdf>=2.3,<2.4`, and update the cap comment. The comment says the
  in-place save internals in `engine/mupdf/document.py` `incremental_bytes` must be re-read
  against the new source before raising the cap: that re-read is part of this slice and its
  result goes in the PR body.
- Tests from ce99358c: the OCR form name prefix (`test_mupdf_scan.py`). The change in
  `test_degenerate_box_is_refused_and_leaves_the_square_unchanged` is **dropped**: with slice 1
  the square reads back at `BOX` again, so the original assertion should stay.
- Full desktop suite on Windows (serial reference run), `build_exe.py --test` (frozen exe with
  2.3), mypy, ruff, lint-imports.

## Risks

- **Other 2.3 changes.** This note covers the rect only. Slice 2 must run the whole suite on 2.3;
  any other failure is reported, not folded into slice 2.
- **Rotated, cropped pages.** `stored_rect` uses `space.visible_to_pdf`, the matrix every write
  uses, so read and write agree on every box layout. `test_mupdf_rotated_cropped.py` must stay
  green; slice 1 adds a rotated-and-cropped square to the read-back test.
- **Malformed `/Rect`** (missing, not four numbers, indirect array). `stored_rect` returns
  `None` and the read falls back to `annot.rect`, as today.
- **Types left on `annot.rect`** read the inner rect on 2.3 when another writer stored `/RD` on
  them (a Stamp, Text, FileAttachment or plain FreeText). That is stable (no drift), but differs
  from 2.2 by `/RD`. On 2.2 those same annotations already grow by `/RD` on each `set_rect()`
  (measured: a Stamp with `/RD 5` grew 5 pt per side per edit). That is an existing 2.2 bug,
  out of scope here, and fixed by 2.3 itself.
- **The image stamp aspect fit** (annots.py line 380) reads `annot.rect` right after
  `add_stamp_annot`, which writes no `/RD`; it is unaffected.

## Owner decisions

The owner delegated these. Each is recorded with its reason.

1. **Read the stored `/Rect`, not `annot.bounds` or `annot.rect + /RD`.** `bounds` does not
   exist on 2.2, and re-adding `/RD` would tie the engine to what `Annot.rect` means in each
   PyMuPDF version. The stored `/Rect` is what the engine writes, so reading it is the exact
   inverse on every version, desktop and web.
2. **Do not switch squares and circles back to `set_rect()`**, although on 2.3 `set_rect()` and
   `annot.rect` agree. On 2.2 `set_rect()` grows the shape (#163), so this would need a version
   switch, and it would change what is stored for every existing file.
3. **Also read the stored `/Rect` for the vertex types.** The value is the same on both versions
   (measured), and on 2.3 it stops a `UserWarning` on every annotation read.
4. **Leave Text, Stamp, FileAttachment, Caret and plain FreeText on `annot.rect`**, because their
   writes go through `set_rect()`, which matches `annot.rect` on both versions.
5. **The fix lands on 2.2 first, as its own PR**, so it is reviewed and merged without the
   dependency change, and the 2.3 bump then only changes the pin and the two test expectations.
6. **Revert the degenerate-box test change from ce99358c in slice 2.** The original assertion
   (the square is still at `BOX`) is what users need, and it passes again after slice 1.

## Questions for the owner

1. Should a document already edited with a 2.3 build (shrunk `/Rect`) be repaired on open?
   **Recommended: no.** No release shipped 2.3, so only files edited from the PR branch are
   affected, and guessing the original size from `/RD` could enlarge shapes that were meant to
   be small.
2. Should slice 1 also fix the 2.2 growth of Stamp, Text and FileAttachment with a foreign `/RD`?
   **Recommended: no, not in this change.** 2.3 fixes it by itself, and slice 2 follows slice 1.
   If 2.3 is delayed, open a separate issue.
3. Should slice 1 include a test that runs only on 2.3 (skipped on 2.2) so CI would catch a
   regression after the bump? **Recommended: no.** After slice 2 the whole suite runs on 2.3,
   and the round-trip tests above then cover it with no version skips.
