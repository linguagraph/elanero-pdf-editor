# fix-ocr-test-skip: the OCR cancel test fails without English OCR data

**Status: proposed, for owner approval; no production code in this change.**

## Problem

`tests/mcp/test_jobs.py::test_cancelled_ocr_leaves_the_document_unchanged` fails with
`TimeoutError` on a machine where the English OCR data (`eng.traineddata`) is not installed.
Several agents saw it on branches made from `main`. Its OCR siblings in the same file skip there.

## Verified status (origin/main at 84d335c7)

- The test was added with the rest of the file in 8362cf84 (2026-12-05, "Phase M M1.8a: long
  jobs (progress, cancellation, OCR and optimize) (#918)"). The file has no later commits.
- `tests/mcp/test_jobs.py:293` defines the test. It has no skip guard. It replaces
  `ocr.recognize` with `slow_recognize` (lines 298-313), which reports progress, then waits in
  `_wait_for_token` until the cancel arrives and raises `Cancelled` (lines 66-73). The real
  `recognize` is never reached.
- `tests/mcp/test_jobs.py:343`: the shared `_cancel_ocr_scenario` waits up to 10 s for the first
  progress report: `await asyncio.wait_for(progressed.wait(), 10)`.
- `src/pdfeditor/mcp/service_tools.py:64-66`: the `ocr_document` handler checks
  `ocr.installed_languages()` before any job starts, and raises
  `ToolError("INVALID_ARGS", "language_not_installed")` when `eng` is missing.
- The siblings skip with
  `@pytest.mark.skipif("eng" not in installed_languages(), reason="English OCR data not installed")`
  at `tests/mcp/test_jobs.py:358` (the real-OCR cancel test) and `:444` (the OCR round trip).
  `tests/services/test_ocr.py:28-29` uses the same guard.
- `src/pdfeditor/services/ocr.py:54-69`: `installed_languages()` reads the bundled folder,
  `data_path("tessdata")` (that is `src/pdfeditor/data/tessdata/`), and the user folder
  `data_dir() / "tessdata"`.
- `src/pdfeditor/data/tessdata/` is git-ignored (`.gitignore:21`) and filled only by
  `scripts/fetch_tessdata.py`. CI runs that script before pytest (`.github/workflows/ci.yml:261`
  and `:313`), and so does `scripts/build_exe.py:112`. A fresh worktree does not have it.
- `tests/conftest.py:60` points `PDFEDITOR_DATA_DIR` at a fresh temp folder, so a language the
  developer downloaded through the app never counts in tests. Only the bundled folder does.

## Root cause

Without `eng.traineddata` the handler refuses the call at `service_tools.py:66`, before the
patched `recognize` runs. No progress report is ever sent, so the wait at `test_jobs.py:343`
times out after 10 s. CI never sees it because CI fetches the data first.

## Design

The test checks the MCP cancel path: a cancel that arrives while OCR is running leaves the page
text unchanged and adds no undoable change. Its stand-in never calls Tesseract, so it does not
need the language data. It needs only the handler's language check to pass.

The fix makes the test independent of the data instead of skipping it. In the test, before
`_run`, add:

```python
monkeypatch.setattr(ocr, "installed_languages", lambda: {"eng": tmp_path})
```

The handler reads `ocr.installed_languages` through the module (`service_tools.py:64`), so the
patch applies. The real `tessdata_for` (`ocr.py:72`, called from `recognize` at `ocr.py:188`) is
never reached, because the stand-in raises `Cancelled` before it calls the real `recognize`. Add
a one-line comment saying why the patch is there.

The two siblings that run real Tesseract (`:358`, `:444`) keep their skip guards.

## Decisions

1. **Make the test independent of the data rather than skip it.** A skip would hide the MCP
   cancel path on every machine without the data, including every fresh agent worktree. The
   test never touches Tesseract, so the data has nothing to do with what it checks. With the
   patch it runs everywhere and still checks the same thing. The real cancel path is covered,
   where the data exists, by the guarded slow sibling at `:358`.
2. **Patch `installed_languages`, not the handler's check.** That keeps the production check
   (`service_tools.py:64-66`) running in the test, and adds no test hook to production code.
3. **No production change.** The handler is right to refuse a language that is not installed,
   and `test_ocr_refuses_a_language_that_is_not_installed` (`:470`) already covers that.

## Slice

One PR, branch `fix-ocr-test-skip`, from an up-to-date `origin/main`.

- Production lines: 0.
- Test lines: about 3 in `tests/mcp/test_jobs.py` (the patch and its comment).
- Well under the 50-line limit.

## Tests and where they run

All on desktop pytest. Nothing here runs under Pyodide (the MCP server is not part of the web
package), and no Playwright spec is touched.

- `tests/mcp/test_jobs.py::test_cancelled_ocr_leaves_the_document_unchanged`, run two ways:
  - without `src/pdfeditor/data/tessdata/eng.traineddata`: it fails with `TimeoutError` on main
    and passes on the branch;
  - with the data (after `uv run python scripts/fetch_tessdata.py`): it passes on both.
- The whole `tests/mcp/test_jobs.py` file, with and without the data, to show the guarded
  siblings still skip or pass as before.
- The usual checks: `ruff check`, `ruff format --check .`, `lint-imports`, `mypy`, and the full
  `pytest` run.

## Risks

- If the handler later reads the data folder before the job starts (for example by calling
  `tessdata_for` itself), the fake folder `tmp_path` has no `eng.traineddata` and the test fails.
  That failure is loud and points straight at the patch, so it is an acceptable cost.
- The patch is scoped to this test by `monkeypatch`, so other tests do not see it, including
  under `pytest -n auto`.

## Questions for the owner

1. **Make the test run without the OCR data (patch `installed_languages`), or skip it like its
   siblings?** Recommended: make it run without the data. It never uses Tesseract, so a skip
   would only lose coverage on machines without the data.
2. **Should the guarded OCR tests in `tests/mcp/` and `tests/services/` stay as skips, or fail
   loudly when the data is missing?** Recommended: keep them as skips. CI fetches the data, so
   they always run there; local machines and fresh worktrees should not fail for a missing
   download.
