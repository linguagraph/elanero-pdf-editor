# MCP frozen-build checks (M3.1, #881 M3-2)

These are by-hand runs of `scripts/mcp_stdio_check.py` against the two frozen builds, on one machine.
They are the evidence for the six M3.1 sub-checks in [#881](https://github.com/linguagraph/elanero-pdf-editor/issues/881).
The design is [design/issue-881-m3-remaining.md](design/issue-881-m3-remaining.md) (slice M3-2). Nothing here gates a build.

Run from the repo root, after the build:

```sh
uv run python scripts/build_bootloader.py
uv run python scripts/build_exe.py --all --test          # RESULT: OK, both builds
uv run python scripts/mcp_stdio_check.py --node --runs 5 \
    --exe C:/LinguaGraph_Work/Dev/pdf-editor/dist/Elanero.exe \
    --exe C:/LinguaGraph_Work/Dev/pdf-editor/dist/Elanero/Elanero.exe \
    --results <file>.json
```

The `--exe` paths were given as absolute paths. A relative path (`dist/Elanero.exe`) failed on this
machine with `[WinError 2]` before any check ran, on both builds; see "Notes" below.

## Results

Commit `a15c743e` (main, with the M3-1 harness). Run on 2026-12-31.

| Check (sub-check of M3.1) | One-file `Elanero.exe` | Folder `Elanero/Elanero.exe` |
| --- | --- | --- |
| Build: `build_exe.py --all --test` | RESULT: OK, self-test exit 0 (8.0 s) | RESULT: OK, self-test exit 0 (7.0 s) |
| stderr separation: warning on stderr, stdout clean | PASS | PASS |
| stderr separation: usage error, exit 2, stdout empty | PASS | PASS |
| discover and `tools/list` | PASS (70 tools) | PASS (70 tools) |
| 1,000 sequential requests over pipes | PASS (1000 round trips in 1.0 s) | PASS (1000 round trips in 1.1 s) |
| One 1 MiB line | PASS (refused with `INVALID_ARGS`; next request answered) | PASS (same) |
| EOF exits 0 | PASS | PASS |
| stdout carried only JSON-RPC (1004 lines) | PASS | PASS |
| Orphan kill: stdout reaches EOF within 5 s after kill | PASS | PASS |
| Orphan kill: no process of the build left | PASS | PASS |
| Host-kill: build tree ended within 10 s of its host's kill | PASS | PASS |
| Node spawn (`child_process`-style spawn, pipes), Node v22.21.0 | PASS (70 tools, exit 0) | PASS (70 tools, exit 0) |
| Cold start, spawn to first `server/discover` answer (not gated) | median 2.79 s (samples 2.46 to 3.24 s) | median 0.78 s (samples 0.76 to 0.80 s) |
| Size, as `build_exe.py` prints it | 127.5 MB (budget 150 MB) | exe 18.0 MB; folder 238.1 MB (budget 300 MB) |

Summary: 0 FAIL, 0 SKIP. Every check ran on both builds, and Node was not skipped.
The harness reported `RESULT: OK` for each build; the raw record is in the results JSON named above.

## Checks that did not run here

- **Installed copy (`--quick`).** The installer step (Inno Setup) is not built on this machine
  (design Q3, D6). It runs in CI's installer step, which M3-3 extends.
- **Store (MSIX) alias.** Not run here. It is M3-3 (M3.6), not part of M3.1.
- **Same-commit CI build job.** Not compared here. The CI run for this commit was not read in this change.

## Notes

- **Relative `--exe` paths.** `mcp_stdio_check.py` failed with `[WinError 2]` on both builds when given
  `dist/Elanero.exe`, although the files exist. The same path spawned fine when given as an absolute path.
  This bug was found in this run and fixed in this PR by resolving `--exe` to an absolute path before spawning (test: `test_a_relative_exe_is_resolved_to_an_absolute_path_before_spawning`).
- **Leftover `_MEI*` folders.** After the runs, 13 `_MEI*` folders were present in `%TEMP%`. Which of
  them come from the one-file kill cases was not separated out, so the count is recorded, not gated
  (`docs/mcp/design/issue-881-m3-remaining.md` section 5; `docs/guide/mcp.md:41-43`).
- **1 MiB line.** The M3.1 wording says "answered correctly". The harness defines the check as a refusal
  with `INVALID_ARGS` on the oversized line, with the next request answered. That is what was run and
  what passed; it is recorded as such, not as an answer to the line.
- **Cold start.** Measured, not gated. The one-file start (2.79 s here) is under the 5 s line that the
  M0 rule uses; CI measured 5.33 s on a runner in an earlier run.
- **Node host.** Node is the stand-in for Claude Desktop and VS Code (design D7). The owner's own
  configuration was not touched.

## Store (MSIX) and installer checks (M3-3)

- **CI steps added.** The build job runs `mcp_stdio_check.py --quick --node` on the installed copy
  (after its self-test, before uninstall) and on the Store execution alias (before
  `Remove-AppxPackage`). Both are in the `build` job, which the required checks cover. No CI run of
  these steps is cited yet, so M3.6 stays unticked (D8).
- **Local MSIX layout (ran).** `build_exe.py --skip-build --msix` built the layout from the existing
  `dist/Elanero.exe`. makeappx packed only 119 of the 1,207 files of that `build/msix/layout` (its
  files are reparse points) on every retry. A fresh copy of the same layout packed all 1,206 files
  with exit 0, so the packaging step's own check is right; the layout copy is the problem. Not fixed
  in this PR.
- **Local Store run (not run here).** The package was not registered. This machine already has
  `SGNSolutions.Elanero-PDFEditor` 0.4.1.0 installed, and its `Elanero.exe` execution alias is the
  same name, so registering the dev layout would change an install that is not ours. The process
  tree under the Node host and the AppData refusal by hand were not checked.
- **Installer (not run here).** Inno Setup is not installed (Q3, D6); CI's installer step is the
  only run.

## Machine

- OS: Windows 11 Pro, build 10.0.26300 (`Windows-11-10.0.26300-SP0`)
- CPU: AMD Ryzen 9 9950X 16-Core Processor, 32 logical processors
- Python: 3.12.9 (project `.venv`, for the build and the harness)
- Node: v22.21.0 (on PATH)
