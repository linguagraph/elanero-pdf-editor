# MCP performance measurements (M6.4)

These are numbers recorded on one machine, from the Python source tree. The budget built on them
is decided in [design/m6.4.md](design/m6.4.md) (issue #884, M6.4); nothing here fails a build.

Run it from the repo root with `uv run python scripts/mcp_perf.py`. The script prints this page's
tables and the machine lines.

## Results

Measured on 2026-12-12 on the machine below, with `scripts/mcp_perf.py` as committed in this change.

| Measurement | Method | Result |
| --- | --- | ---: |
| Cold start, `python -m pdfeditor --mcp` | spawn to the first `server/discover` answer, median of 5 | 1.16 s |
| `render_page`, page 1, 150 dpi | median of 5 timed calls (after 1 warm-up) | 69.2 ms |
| `get_text`, page 1 | median of 5 timed calls (after 1 warm-up) | 1.4 ms |

Spread of the 5 timed calls (min to max): `render_page` 67.3 to 70.1 ms; `get_text` 1.2 to 1.8 ms.
The cold-start figure is the median of 5 runs; the script does not print its min and max.

Two earlier runs of the same script on this machine, during setup, gave cold start 1.15 s,
`render_page` 75.8 ms and `get_text` 1.4 ms. The table keeps the last run, on the final script.

## Machine

- OS: Windows 11 Pro, build 10.0.26300 (`Windows-11-10.0.26300-SP0`)
- CPU: AMD Ryzen 9 9950X 16-Core Processor, 32 logical processors
- RAM: 125.6 GB
- Python: 3.12.9 (CPython, in the project's `.venv`)
- Build: the source tree (`python -m pdfeditor`), not the frozen `Elanero.exe`

The frozen builds are not measured here. The one-file cold start is the number that the M0 closure
rule (`docs/mcp/design/m3.md` D53) compares with 5 s. The build job prints it through
`scripts/mcp_stdio_check.py`, which is where that comparison is made.

## Method

- **Fixture.** `tests/fixtures/generated/perf_mixed_1000.pdf`, a 1000-page synthetic document from
  `scripts/make_fixtures.py`. The script copies it into a temporary folder, which is the server's
  only allowed folder (`--allow-dir`). The copy is removed at the end; nothing else is written.
- **Cold start.** The driver of `scripts/mcp_stdio_check.py` (`cold_start_median`) spawns the
  server with `--mcp --allow-dir <folder>`, sends `server/discover`, and stops the clock when the
  answer arrives. Median of 5 runs, each run a new process (m3.md 2.6).
- **Calls.** The server is started once, the document is opened once with `open_document` (not
  timed). `render_page` (`doc`, `page` 0, `dpi` 150) and `get_text` (`doc`, `pages` [0]) each get
  one untimed warm-up call, then 5 timed calls over the same connection. The reported value is the
  median of those 5, in milliseconds. Each timing covers the request write to the answer read.
- **Headless.** The server runs as a stdio child process with no window; the calls go through the
  same MCP protocol that a host uses.
- **Not measured.** The 1000-page `open_document` time, cold `render_page` (the first call), and
  other tools. Numbers from different machines or builds are not comparable.

## Budget

Decided on 2026-12-13 in [design/m6.4.md](design/m6.4.md) and enforced by rows M1 to M3 of
`tests/perf/budgets.json` (slice M6.4a):

| Row | Measurement | Limit | Linux runner limit (x1.5) |
| --- | --- | ---: | ---: |
| M1 | cold start, spawn to `server/discover` | 3000 ms | 4500 ms |
| M2 | `render_page`, page 1, 150 dpi | 175 ms | 262 ms |
| M3 | `get_text`, page 1 | 10 ms | 15 ms |

The limits are about 2.5x the dev baseline above, with a 10 ms floor for `get_text` (design
section 3). `PDFEDITOR_PERF_FACTOR` scales them; the Linux job sets it to 1.5. The test is
`tests/benchmarks/test_mcp_budgets.py`, which uses the same driver and timing helper as this script.

They run nightly, on `workflow_dispatch` and on release, on Windows and Linux, never on pull
requests (the same rule as D1 to D5, design D90). The frozen builds are not budgeted (design D89).

## CI runners


## Lock windows before and after (#1025)

Slice 1025-r records the lock windows of the MCP read tools before slice 1025-1 and after the
list-read fixes (slices 1025-1 to 1025-4). The corpus, the columns and the decision rule are in
[design/issue-1025.md](design/issue-1025.md); the script is `scripts/mcp_lock_windows.py`
with its `--scale` option.

### Machine and runs

This machine is **not the owner's reference machine**. The numbers below are this machine's only. The
owner's numbers come from the owner's reference run, which is still needed for the reference-machine
figures.

- OS: Windows 11 Pro, build 10.0.26300
- CPU: AMD Ryzen 9 9950X 16-Core Processor, 32 logical processors
- RAM: 125.6 GB
- Python: 3.12.9 (CPython, in the project's `.venv`)
- Build: the source tree (`python -m pdfeditor`), not the frozen `Elanero.exe`

The three runs:

- **before**: commit `3199f961`, the parent of `829075c8` (before slice 1025-1), full corpus.
- **after**: `origin/main` at `83f82c8a` and later main, the state at the time of the run, full corpus.
- **growth**: the same code as "after", with the corpus doubled (`--scale 2`).

### Rule outcome

1. **Ordinary and hostile windows at full corpus.** On the after run no walk takes over 1 s. The
   before run had 5 rows over 1000 ms max: `hostile_page` `list_annotations`, `hostile_page`
   `list_redaction_marks` (max 3254.11 ms),
   `hostile_outline` `get_outline`, `hostile_attachments` `list_attachments` and `hostile_fields`
   `list_form_fields`. Rule 1 (design section 2.3) for ordinary documents, judged on the window max
   column (under 100 ms): holds for `ordinary_10k` `get_text` and `search` on the after run (largest
   max `search` 11.43 ms) and for `perf_mixed_1000` (max 1.71 ms). Not judged for the other ordinary
   rows, since their after-run max is not in this section.
2. **Growth at x2.** No window grows more than 2.5x. The largest per-row ratio is 2.19
   (`hostile_fields` `list_form_fields` p50, 134.69 ms to 294.59 ms).
3. **Whole-list reads.** Each whole list is read at most once per document version. The after run
   shows 0 windows for `list_attachments` and `get_outline` on repeated calls, served from the
   per-version cache.

### Rows that changed

Times in ms. The "before" and "after" columns are p50 and max of the window, over the calls in brackets.

| Row (corpus) | Calls | Before p50 | Before max | After p50 | After max |
| --- | ---: | ---: | ---: | ---: | ---: |
| `hostile_page` `list_annotations` (2000 annotations) | 10 | 3219.55 | 4229.88 | 34.12 | 56.18 |
| `hostile_outline` `get_outline` (20,000 entries) | 100 | 921.21 | 1030.52 | 0.00 | 0.00 (cached) |
| `hostile_attachments` `list_attachments` (2000 attachments) | 10 | 9610.79 | 11990.12 | 0.00 | 0.00 (cached) |
| `hostile_fields` `list_form_fields` (2000 widgets) | 10 | 3340.29 | 4378.93 | 134.69 | 187.32 |
| `hostile_page` `list_redaction_marks` | 10 | 0.01 | 3254.11 | 0.00 | 8.31 (p99 8.22; one walk, then cached) |

The `list_redaction_marks` row is as the after run printed it: p50 0.00 ms, p99 8.22 ms, max 8.31 ms.
Its before run row: calls 1, total 3.25 s, windows 10, p50 0.01 ms, p99 3252.50 ms, max 3254.11 ms,
sum 3252.62 ms (one walk of about 3.25 s; the other windows are cached).

Unchanged within noise, from the `ordinary_10k` rows: `get_text` p50 4.63 ms before and 4.34 ms after;
`search` p50 4.72 ms before and 4.66 ms after.

### What these numbers are not

- The "before" run measured the code before the fixes, so it shows the cost the fixes removed, not
  the cost of the current code.
- The 0 windows in the after rows are served from the per-version cache. They do not show a per-call
  cost. Where one whole-list read is paid, its cost is not in these p50 and max figures.
- These are this machine's numbers only. The owner's reference run is still needed for the
  reference-machine figures before #1025 can be closed.
