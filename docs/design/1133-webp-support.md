# WEBP support: read WEBP images wherever an image is accepted (issue #1133)

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1133](https://github.com/linguagraph/elanero-pdf-editor/issues/1133), a follow-up of #1096. The
owner decided on the issue that WEBP support is needed.

**Main finding: no new dependency is needed.** The issue assumes Pillow would be a new one. It is already a
core dependency (`pyproject.toml:26`), and today's executable already contains its WEBP decoder (§1.4).

Verified on `origin/main` at 592da23c (2027-01-02) with PyMuPDF 2.3, MuPDF 1.28.7 and Pillow 13.1.0
(libwebp 1.6.0). Production line counts exclude tests and generated files, as AGENTS.md says. This is not a
PLAN.md item, so nothing is ticked there.

## 1. Verified status

### 1.1 Where WEBP is accepted, and where it fails

WEBP is accepted by every check and then fails in the engine.

| Step | Evidence | WEBP today |
| --- | --- | --- |
| Suffix list | `src/pdfeditor/services/assembly.py:26` (`IMAGE_SUFFIXES`) | listed |
| Content sniff | `services/assembly.py:58` (`RIFF` at 0, `WEBP` at 8-11) | `SourceKind.IMAGE` |
| Page image check | `src/pdfeditor/actions/images.py:43-71` (`check_page_image`) | passes |
| Content image check | `actions/images.py:16-40` (`check_image`) | passes on the desktop |
| File pickers | `ui/dialogs/pages.py:88` (Combine, Insert Pages, Watermark), `ui/tools/edit.py:367` (Add Image), `ui/edit_controller.py:166` (Replace Image) | all offer `*.webp` |
| Web Combine picker | `web/app/src/combine/sources.ts:13` | offers `.webp` |
| **Insert as a page, Combine, MCP merge** | `src/pdfeditor/engine/mupdf/pages.py:192-211` (`insert_image_page`), refused at `:202` (`convert_to_pdf`) | **`EngineError`** |
| **Combine preview** | `services/assembly.py:170-179` | **"this image can't be read"** |
| **Add Image** | `engine/mupdf/pages.py:278-292` (`stamp_image`) | **raw MuPDF `FzErrorFormat`** |
| **Replace Image** | `engine/mupdf/content.py:850-857` (`replace_image`) | **`EngineError`** |

Two details go beyond the issue:

- **Add Image and Replace Image fail too**, not only page insertion and Combine.
- **Add Image leaks a raw MuPDF exception.** `stamp_image` does not wrap engine errors, and `run_edit`
  (`ui/tools/edit.py:54-62`) catches only `UnsupportedFeature`, `EngineError` and `ActionError`, so the
  user does not get the normal refusal message.

An image watermark below 100 % opacity already works with WEBP, because `_with_opacity`
(`engine/mupdf/pages.py:295-303`) decodes with Pillow and writes PNG. At 100 % it fails as Add Image does.

### 1.2 The measured failure

Measured with six Pillow-made files: lossy, lossless, with alpha, with an ICC profile, with EXIF, animated.
All six behave the same:

| Call | Result |
| --- | --- |
| `pymupdf.open(stream=data)` | `FileDataError: Failed to open stream` |
| `pymupdf.open(stream=data, filetype="webp")` | the same |
| `pymupdf.open(stream=data, filetype="png")` | opens lazily |
| ... then `.convert_to_pdf()` | `FzErrorFormat: code=7: unknown image file format` |
| `pymupdf.Pixmap(data)` | the same `FzErrorFormat` |

This confirms what the #1096 note records.

### 1.3 Tests that leave WEBP out

- `tests/services/test_combine_sources.py:119-120`: the comment in `_IMAGE_CASES` that excludes WEBP from
  `test_merged_file_round_trips`.
- `tests/services/test_combine_sources.py:180` asserts only that the sniff calls WEBP an image.
- `tests/engine/test_page_ops.py` has no WEBP case. No test asserts that WEBP is refused.

### 1.4 Pillow is already shipped

- It is imported at module level in the engine (`engine/mupdf/scan.py:30`, `engine/deskew.py:11`), so the
  app does not run without it.
- `dist/Elanero.exe` (the local build, 134,096,999 bytes, 127.9 MB) contains
  `PIL\_webp.cp312-win_amd64.pyd`: 568,832 bytes, 270,089 compressed. PyInstaller collects it today with no
  entry in `packaging/pdfeditor.spec`.
- The generated `THIRD_PARTY_NOTICES.txt` already includes the libwebp 1.6.0 notice.

### 1.5 Not verified

- WEBP decoding **inside the frozen executable**. The module is in the archive, but it was not run there. The
  self-test in slice 1 closes this.
- The web engine, which has MuPDF 1.28.2. The staged Pillow 12.2.0 wasm wheel contains
  `PIL/_webp.cpython-314-wasm32-emscripten.so`, but no WEBP was decoded under Pyodide.
- Camera or phone WEBP files: all samples here are synthetic.

## 2. Options

### 2.1 Comparison

| | A. Pillow, pixels inserted directly | B. Another decoder | C. Pillow, re-encoded as PNG, then the existing path |
| --- | --- | --- | --- |
| New dependency | none | yes | none |
| Size added to the exe | 0 | see 2.2 | 0 |
| Work in the spec file | none | hidden imports, self-test, notices | none |
| Transparency | needs its own mask code | own code | handled by MuPDF's PNG reader (measured) |
| ICC profile | needs its own code | own code | handled by MuPDF's PNG reader (measured) |
| Page size | needs its own code | own code | the existing 96 dpi rule (measured) |
| Insert, stamp and replace | three new code paths | three new code paths | one helper in front of the three calls |

### 2.2 Decoders other than Pillow (option B)

Licences here are the PyPI metadata values. The licence files themselves were not read: **To confirm** if one
of these is ever chosen.

| Package | Licence (PyPI metadata) | Windows wheel | Problem |
| --- | --- | --- | --- |
| `webp` 0.4.0 | MIT | 0.2 MB | requires Pillow **and** numpy; last release June 2024 |
| `imagecodecs` 2027.1.1 | BSD-3-Clause | 21.2 MB | requires numpy |
| `opencv-python-headless` 5.1.0.95 | Apache 2.0 | 47.8 MB | requires numpy; the wheel is larger than the 22.1 MB left in the budget |

All three need numpy, which `DEV_EXCLUDES` keeps out of the executable (`packaging/pdfeditor.spec:63-67`).

Qt's WEBP plugin (`qwebp.dll`) also ships in the folder build. It is not usable here: Qt stays in `ui/`
(architecture rule 4), and the services, the MCP server and the web build need the decoder without Qt.

### 2.3 Licence

Read from `pillow-13.1.0.dist-info/licenses/LICENSE`:

- **Pillow: MIT-CMU** (the issue calls it HPND). It permits use, modification and distribution, and asks for
  the notices to be kept and the authors' names not to be used in advertising.
- **libwebp 1.6.0: BSD-3-Clause**, Copyright (c) 2010, Google Inc.

Both are permissive and add no term that conflicts with AGPL-3.0-or-later. The project already ships both, so
this change adds no licence obligation. To confirm: Google's separate libwebp patent grant is not in
Pillow's licence file and was not reviewed.

### 2.4 Frozen build

Options A and C change neither the spec file, `hiddenimports`, `DEV_EXCLUDES` nor the data files. The size
stays at about 127.9 MB of the 150 MB budget (`scripts/build_exe.py:45`).

### 2.5 Transparency and colour

Measured with option C; each result was saved and then opened in pikepdf and pypdfium2:

| Input | Result in the PDF |
| --- | --- |
| Lossy, lossless | `DeviceRGB`, correct colour in both renderers |
| 50 % transparent red | image with a soft mask; renders as pink on white in both |
| sRGB ICC profile | `ICCBased` colour space: the profile is kept |
| Damaged ICC profile | MuPDF logs and ignores it; the page is made with `DeviceRGB` |
| Animated, 2 frames | one page with the first frame |

WEBP has no CMYK form, so no CMYK handling is needed.

### 2.6 Page size and orientation

- Without a stored resolution the page uses 96 dpi, the rule `insert_image_page` already documents
  (200 x 100 px gives 150 x 75 pt).
- WEBP can carry EXIF. For a JPEG, MuPDF applies both the EXIF orientation and the EXIF resolution
  (measured: 200 x 100 px at 300 dpi, orientation 6, gives 24 x 48 pt). For a PNG it **ignores** the EXIF
  orientation. So the helper must turn the pixels itself and pass the resolution on; otherwise photos come
  in sideways. With both steps, the same picture as WEBP gives the same 24 x 48 pt.

### 2.7 Security limits

Existing limits, which all read the header only, and which WEBP already goes through:

| Where | Limit | Location |
| --- | --- | --- |
| Web | 50 MiB and 25 megapixels | `src/pdfeditor/webapi/limits.py:62-63` |
| MCP | 40 megapixels | `src/pdfeditor/mcp/decode.py:39` |
| Desktop actions | Pillow's bomb check, about 179 megapixels | `actions/images.py:58-63`, `services/image_input.py:47` |
| Desktop Combine and its preview | **none** | `services/assembly.py:170-179`, `:256-261` |

With the helper, Pillow's bomb check also covers WEBP in desktop Combine, because it runs when the image is
opened. Measured: a 9,836-byte WEBP that declares 256 megapixels is refused with `DecompressionBombError`
before its pixels are decoded.

A truncated WEBP is refused ("could not create decoder object"); no partial picture is inserted.

WEBP decoders have had serious flaws: CVE-2023-4863 affects Pillow before 10.0.1. The project's floor is
`Pillow>=10.0`, which still allows 10.0.0 (see Q1).

### 2.8 Cost

Synthetic noisy photos, on the development machine:

| | 12 MP | 40 MP |
| --- | --- | --- |
| WEBP file (quality 80) | 0.25 MB | 0.77 MB |
| Decode and write PNG, level 1 | 0.25 s | 0.82 s |
| Decode and write PNG, level 6 | 0.54 s | 1.66 s |
| PDF through PNG | 5.8 MB | 16.9 MB |
| PDF through JPEG quality 95 | 1.5 MB | 4.5 MB |

The PDF has the same size at both PNG levels, so level 1 is used: it is twice as fast and costs nothing.

## 3. Recommendation

**Option C: decode WEBP with the Pillow we already ship, re-encode it as PNG in memory, and pass that to the
existing calls.** It adds no dependency and no size, and transparency, colour profiles and page size go
through the PNG path that is already in use.

### 3.1 Design

A new private module, `src/pdfeditor/engine/mupdf/images.py`, with one function:

```python
def readable_image(data: bytes) -> bytes:
    """``data`` in a format MuPDF reads: WEBP becomes PNG, anything else comes back unchanged."""
```

1. Return `data` unchanged unless it starts with the WEBP signature. Other formats keep their exact bytes, so
   a JPEG is still embedded as it is.
2. Open with `Image.open(..., formats=("WEBP",))`, so only the WEBP reader sees the bytes.
3. Use the first frame, apply the EXIF orientation, and keep the alpha channel and ICC profile. Pass the EXIF
   resolution on when it is present and valid.
4. Save as PNG at `compress_level=1`. EXIF and XMP are not copied.
5. Turn any Pillow failure, including `DecompressionBombError`, into `EngineError("not a supported image: ...")`.

Callers, all in `engine/mupdf/`:

- `pages.insert_image_page`: before `pymupdf.open`. The comment at `:197` about WEBP is corrected.
- `pages.stamp_image`: before `fz.insert_image`, when the opacity step has not already made a PNG. The
  `insert_image` call also gets the `EngineError` wrapper that `replace_image` has, which fixes the raw
  exception from §1.1 for every bad image.
- `content.replace_image`: before `fz.replace_image`.

It belongs in the engine backend because not reading WEBP is a limit of MuPDF, not of the app. One place then
covers Insert Pages, Combine and its preview, Add Image, Replace Image, watermarks and the MCP tools. No
service, action or UI file changes: they already accept WEBP.

### 3.2 The web version

The engine module ships in the web package too. Web Combine and Insert from file, which accept `.webp` today,
should start to work, because the staged Pillow wheel has the decoder (§1.5). The web-pytest run must prove
it. Add Image on the web stays PNG and JPEG only (`webapi/platform.py`, `image_formats`).

### 3.3 Rejected

- **A, inserting pixels directly:** it needs new code for masks, colour profiles and page size in three
  places, to save under a second on a 40 MP picture.
- **B, another decoder:** each one adds a dependency that needs numpy, for a decoder the app already has.
- **Converting to JPEG:** the PDF is about a quarter of the size, but it compresses a lossy picture a second
  time and cannot hold transparency (see Q2).
- **Converting in `services/` or `actions/`:** Combine, the preview and the content actions reach the engine
  by different routes, so each would need its own call, and a missed one would fail as today.
- **Keep refusing WEBP:** the owner decided against it.

## 4. Slice plan

One slice. Splitting off the self-test would merge a feature that is unproven in the executable.

| Slice | Production files | Estimate |
| --- | --- | --- |
| 1133-1 | `engine/mupdf/images.py` (new, about 50); `engine/mupdf/pages.py` (about 12); `engine/mupdf/content.py` (about 3); `selftest.py` (about 15); `pyproject.toml` (1, if Q1 is accepted) | about 80 lines, cap 600 |

Branch `fix-1133-webp`, from an up-to-date `origin/main`; the PR says `Closes #1133`. PR #1135 (open) also
edits `docs/guide/pages.md`, so this slice starts after it merges.

Documentation in the same PR:

- `docs/guide/pages.md`: the main page for image import. Line 49 lists PNG, JPEG and TIFF for Combine; add
  WEBP. Say that an animated image gives its first frame.
- `docs/guide/editing.md`: "Add images", step 2 (line 77), says PNG or JPEG; add WEBP for the desktop.

### 4.1 Tests

| Test | File | Runs in | Fails on main because |
| --- | --- | --- | --- |
| **Round trip:** a WEBP case in `_IMAGE_CASES`, replacing the comment at `:119-120`: merge, save, reopen, then pikepdf (page count) and pypdfium2 (page not blank) | `tests/services/test_combine_sources.py` | desktop and Pyodide | merge raises `EngineError` |
| `insert_image_page` with lossy, lossless, transparent, ICC and animated WEBP: one page, expected size, soft mask kept, first frame | `tests/engine/test_page_ops.py` | desktop and Pyodide | `EngineError` |
| The same picture as JPEG and as WEBP, with EXIF orientation 6 and 300 dpi, gives the same page size and the same corner colour | same file | desktop and Pyodide | `EngineError` |
| A truncated WEBP, and one past Pillow's pixel limit (lowered with monkeypatch), raise `EngineError`; the document keeps its page count | same file | desktop and Pyodide | the limit case fails for another reason, so assert on the message |
| `stamp_image` with WEBP adds the image; with junk bytes it raises `EngineError` | same file | desktop and Pyodide | raw `FzErrorFormat` |
| `content.add_image` and `content.replace_image` with WEBP: edit, save, reopen, pikepdf and pypdfium2, and undo | `tests/actions/test_content.py` | desktop and Pyodide | both raise |
| `describe_source` on a WEBP: one page with a preview, no error | `tests/services/test_combine_sources.py` | desktop and Pyodide | "this image can't be read" |
| MCP `merge_files` with a WEBP source | `tests/mcp/` | desktop | `EngineError` |
| Insert Pages from a `.webp` file (`gui` marker, `QT_QPA_PLATFORM=offscreen`) | `tests/ui/test_organize_ui.py` | desktop | the insertion is refused |
| **Frozen self-test:** the "page operations" check makes a small WEBP with Pillow and inserts it as a page | `src/pdfeditor/selftest.py`, run by `scripts/build_exe.py --test` and `tests/unit/test_bundle_selftest.py` | the built executable, and from source | the insertion is refused |

The self-test extends an existing check, so the count of 27 in `test_bundle_selftest.py` stays.

Gates: the usual five checks, `build_exe.py --test` ending in `RESULT: OK` with the size reported, the
web-pytest job, and a web-e2e run on the branch checked by hand, because the in-browser engine is touched.

## 5. Risks

- **Larger PDFs.** A lossy WEBP photo is stored without loss, so the PDF can be over 20 times the size of the
  WEBP (§2.8). Reduce File Size can recompress it afterwards.
- **Memory on very large images.** The desktop allows up to about 179 megapixels, as it does for the other
  kinds, and WEBP briefly holds the decoded picture and its PNG together. Decoding runs under the engine
  lock, as it already does for the other formats.
- **Decoder flaws.** Pillow's libwebp will now read untrusted files in more places. It already reads WEBP
  headers in `probe_image` and whole WEBP files in `_with_opacity`. The `pip-audit` job reports new advisories.
- **Web Pillow differs** (12.2.0 against 13.1.0). If a WEBP case fails only under Pyodide, stop and report it;
  do not skip it.
- **EXIF resolution can be meaningless** (many cameras write 72 dpi). The result is then the same as for a
  JPEG with the same tag.

## 6. Questions for the owner

- **Q1. Approve Pillow as the WEBP decoder, and raise its floor from `>=10.0` to `>=10.0.1`?** Recommended:
  yes. It is not a new dependency, but decoding WEBP is a new use of it. 10.0.1 is the first release without
  CVE-2023-4863, and the environment already has 13.1.0.
- **Q2. Store WEBP without loss, and accept larger PDFs?** Recommended: yes. It keeps the quality and the
  transparency, and the user can still reduce the file size. The alternative is JPEG at quality 95 for lossy
  pictures without transparency: about a quarter of the size, with a second quality loss.
- **Q3. Include Add Image and Replace Image, although the issue names only page insertion and Combine?**
  Recommended: yes. Their file pickers already offer WEBP, and the same helper fixes them in a few lines.

## 7. Owner decisions

Made by the design agent under the owner's delegation. Q1 to Q3 stay open until the owner approves this note.

- **D1. Option C (Pillow to PNG).** Reason: no new dependency, no added size, and it reuses a path whose
  transparency, colour and page size were measured to be right.
- **D2. The conversion lives in the MuPDF backend.** Reason: the limit is MuPDF's, and one place covers every
  entry point.
- **D3. EXIF orientation and resolution are applied as for JPEG.** Reason: the same photo should give the same
  page in either format.
- **D4. An animated WEBP gives its first frame, with no message.** Reason: a PDF page is still, and the guide
  says so.
- **D5. No new pixel limit.** Reason: the web, MCP and Pillow limits already apply before WEBP pixels are
  decoded. A desktop Combine limit for the other formats is outside this issue.
- **D6. Add Image on the web stays PNG and JPEG.** Reason: that is an earlier decision about the web platform
  (W6.7b), and this issue is about the desktop and MCP.
- **D7. One slice.** Reason: about 80 lines, and the frozen self-test belongs with the feature it proves.
