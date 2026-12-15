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

