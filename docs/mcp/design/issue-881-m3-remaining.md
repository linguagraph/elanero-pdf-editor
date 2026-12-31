# Issue #881: the remaining M3 work (M3.1 frozen checks, M3.5, M3.6)

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#881](https://github.com/linguagraph/elanero-pdf-editor/issues/881), part of #877 (Phase M).
The stage design is [m3.md](m3.md); this note designs only what is still open on `main` and does not
reopen its decisions. The owner asked for M3 to be completed and delegated the owner decisions to the
design agent; they are under "Owner decisions" below, each with its reason.

Verified on `origin/main` at 34dae404 (2026-12-31). Production line counts exclude tests, fixtures,
generated files, CI YAML and dev scripts (`scripts/`), as AGENTS.md says.

## 1. Verified status

### 1.1 Done and ticked: M3.2, M3.3, M3.4

| Item | Evidence on main |
|---|---|
| M3.2 self-test | `src/pdfeditor/selftest.py:660-680` `mcp_server()` starts the server in-process, checks the SDK version from metadata (`:672-674`) and the tool count against `data/mcp/tools.json` (`:675`); `packaging/pdfeditor.spec:8`, `:87` `copy_metadata("mcp")`. Ticked at `docs/mcp/plan.md:141`. |
| M3.3 MCPB bundle | `scripts/mcpb_package.py:171` `pack()`; `scripts/build_exe.py:13`, `:316`, `:357-362` `--mcpb`; CI build job builds it on every app change (`.github/workflows/ci.yml:355-357`). Ticked at `plan.md:142` (PR #967). |
| M3.4 config snippets | `src/pdfeditor/app.py:142` dispatches `--mcp-config`; `src/pdfeditor/mcp_config.py:133` `snippet()`, `:98` `one_file_notice()`. Ticked at `plan.md:143` (PR #973). |

### 1.2 M3.1 stdio transport: code done, the six carried checks open

The transport is merged (#956): `app.py:146` dispatches `--mcp`; `mcp/stdio.py:48`, `:66` the options;
`:178` the log handler writes to stderr only; `:203-205` the one-file notice on stderr. The parent
watcher is `mcp/parent_watch.py:89` `arm()`, armed for the one-file child (`:38`). #988 ticked M3.1 on
CI evidence (run 48852768261); #1060 unticked it again (`plan.md:140` partial note), because the six
sub-checks in the issue body say "by hand" and none is recorded as run by hand.

What `scripts/mcp_stdio_check.py` (301 lines) checks today, per target exe, and what it does not:

| Check (issue #881) | Automated now | Gap |
|---|---|---|
| (a) 1,000 sequential requests in order | `_check_build`, 1,000 `list_documents` calls, each answer's id matched by `request()` (`ROUND_TRIPS`, 60 s budget). Source: `tests/mcp/test_stdio.py:31`. | None in the check; no by-hand frozen run recorded. |
| (b) one line of at least 1 MiB | A 1 MiB `pad` argument, expects `INVALID_ARGS`, then the next request answered. Source: `test_stdio.py:76`. | None (a refusal is the correct answer, m3.md 2.6); no by-hand run recorded. |
| (c) stderr separation | Frozen: every stdout line parses as JSON-RPC. Source: `test_stdio.py:85` `test_stray_output_goes_to_stderr` (print, fd 1 write and a log line all land on stderr, via `tests/mcp/stdio_child.py`). | **Frozen builds never check that log output reaches stderr**; stderr is drained and discarded. |
| (d) Node spawn | `_node_check` runs `tests/mcp/node_spawn.mjs` with `child_process.spawn` and three pipes. Source: `test_stdio.py:98-99` (skipped without `node`). | None in the check; no by-hand run recorded. |
| (e) orphan kill | Kills the spawned exe with stdin held open; passes when stdout reaches EOF within 5 s. Source: `tests/mcp/test_parent_watch.py:83` `test_parent_kill_ends_server` (an intermediate process killed). | **No process listing**: the issue's wording is "no `Elanero.exe` running". **No host-kill case on the frozen builds** (only the direct kill of the exe). |
| (f) cold start, both frozen builds | `cold_start_median`, median of 5, printed. #988 recorded one-file 5.33 s, folder 0.99 s (CI runner). | Not recorded on a user machine; no results file, only console output. |

The 5 s rule has already been applied for the one-file build: the guide says the one-file exe is not
supported for agent access (`docs/guide/mcp.md:41-43`, `:257-260`), `stdio.py:203-205` warns on stderr
and `mcp_config.py:98` adds the note to the snippet. Nothing is left to do for it but record the
numbers.

### 1.3 M3.5 MCP Registry entry: draft only

`docs/mcp/registry/server.json` (20 lines) and its README exist (#987); `plan.md:144` notes that
publishing waits for the owner. This note plans no publish step (D1).

### 1.4 M3.6 Store and installer builds: refusal code done, the runs and the CI steps open

- Merged (#994): `src/pdfeditor/mcp_settings.py:57-62` refuses folders inside or above AppData in the
  packaged build; the guide's "Which copy of Elanero to use" and "Limits we know of"
  (`docs/guide/mcp.md:33-64`) and the troubleshooting entry (`:267-273`).
- Not done: m3.md 7.2 planned a `--quick` mode of `mcp_stdio_check.py` for the installed copies, run in
  the installer step and in the MSIX step of the build job. `--quick` does not exist (`main()` has only
  `--exe`, `--source`, `--node`, `--runs`), and the installer steps (`ci.yml:379-437`) and the MSIX steps
  (`ci.yml:439-464`) run only `--self-test`.
- Not done: no run of `--mcp` from an installed package is recorded. The guide still says so
  (`mcp.md:62-64`).
- The MSIX is full trust, not an app container (m3.md 1.1, `packaging/msix/AppxManifest.xml:30`, `:61`),
  so "app-container paths" in the issue reduce to the AppData redirection, which #994 handles.

## 2. What runs on this machine, and what does not

Checked on the owner's Windows 11 machine on 2026-12-31:

| Need | Present | Consequence |
|---|---|---|
| Frozen builds | `dist/Elanero.exe` and `dist/Elanero/Elanero.exe` exist but date from 2026-11-15, before most of M3 and M4 | Rebuild from `main` first: `uv run python scripts/build_exe.py --all --test` (the bootloader is built by `scripts/build_bootloader.py`, as CI does). |
| Node | v22.21.0 on PATH | Check (d) runs here. |
| Windows SDK (makeappx) | 10.0.26100.0 x64 | `--skip-build --msix` builds here. |
| Developer Mode | on (`AllowDevelopmentWithoutDevLicense = 1`) | The package layout can be registered without a certificate or elevation (D5). |
| Administrator | no | The signed `.msix` with the test certificate can't be installed here (the certificate goes into the machine's TrustedPeople store). CI does that install. |
| Inno Setup 6 | not installed | `--installer` does not build here; the installed-copy check runs in CI only (D6). |
| Claude Desktop, VS Code | both installed | Not driven by agents (D7); the Node host stands in for them. |

So on this machine all six M3.1 checks run against both frozen builds, and the Store check runs
against a registered package layout. The installer check runs only in CI.

**Linux and Mac.** The frozen product is Windows only, and the parent watcher is Windows only
(m3.md 2.5). The source-level stdio tests run on Linux in the nightly `test-linux` job (#995). No M3
check needs a Linux or Mac host, and none is claimed for one. A Mac run has never been made and is not
planned here.

## 3. Slice plan

Three slices, in order. Each is its own PR from an up-to-date `origin/main`, implemented by Haiku and
reviewed by Sonnet.

### Slice M3-1 "frozen checks harness" (branch `phase-m-m3.1-frozen-checks`)

Production lines: **0** (all in `scripts/` and `tests/`). Estimate: about 220 script lines and 120 test
lines.

Changes to `scripts/mcp_stdio_check.py`:

1. **stderr check (c)**, per target: start the exe with `--allow-dir <folder> --allow-dir <missing>`
   and expect the warning `does not exist; skipped` on stderr (the log path of `stdio.py:178`) while
   every stdout line parses as JSON-RPC; then run `--mcp --allow-dir relative` and expect exit 2, a
   message on stderr and an empty stdout. A stray `print` can't be injected into a frozen exe without a
   test hook in production code, which this slice does not add (D3).
2. **Process check (e)**: a Windows-only helper, `ctypes` only (`CreateToolhelp32Snapshot`,
   `QueryFullProcessImageNameW`), that lists the processes whose image path equals the target's
   (`os.path.normcase`). After each kill case, poll up to 5 s; pass when none is left. On other systems
   it prints "process check skipped (Windows only)". The one-file bootloader and its child have the
   same image path, so one listing covers both.
3. **Host-kill case (e)**, besides the existing direct kill: a small host process (a Python child of
   the driver, started with `CREATE_NEW_PROCESS_GROUP`) spawns the exe with pipes and holds them; the
   driver kills the host with `TerminateProcess`. Pass: no process with the target's image path within
   10 s. This is the issue's literal case, "killing the parent".
4. **`--quick`** (m3.md 7.2): discover, `tools/list`, `open_document` and `save_as` of a fixture into the
   allowed folder, the saved file exists at its real path, EOF exit 0, and the Node spawn. Skips the
   1,000 trips, the 1 MiB line and the kill cases. `--pdf <path>` names the fixture; the default is the generated
   `text_multipage` fixture that `test_round_trip_over_stdio` uses (`tests/fixtures/generated/`).
5. **`--results <file.json>`**: one record per target with each check's name, PASS/FAIL/SKIP, the
   measured numbers (round-trip seconds, cold-start samples and median), the exe size in MB, its
   modification time, `git rev-parse HEAD`, the Windows version and the Node version. Printed output
   stays as it is, so the CI step is unchanged.

Tests (`tests/mcp/test_mcp_stdio_check.py`, desktop pytest, `desktop_only`): the new checks run against
`--source` (stderr and usage-error checks, `--quick` with a save, the results file's shape); the process
helper finds the driver's own Python child and then finds none after it exits (Windows only, skipped
elsewhere); the host-kill case passes on `python -m pdfeditor --mcp --mcp-watch-parent`. Each new
check gets one negative test: a fake target that prints a non-JSON line, or that leaves a sleeping
child, makes that check FAIL.

### Slice M3-2 "run and record" (branch `docs-m3.1-frozen-results`)

Docs only, after M3-1 merges. Production lines: 0.

1. On this machine, from `main`: `uv run python scripts/build_bootloader.py`, then
   `uv run python scripts/build_exe.py --all --test` (must end `RESULT: OK`; record both sizes against
   the 150 MB one-file budget and the 300 MB folder budget).
2. `uv run python scripts/mcp_stdio_check.py --node --runs 5 --exe dist/Elanero.exe
   --exe dist/Elanero/Elanero.exe --results <scratch>/m3-frozen.json`.
3. Record the results in a new `docs/mcp/m3-frozen-checks.md` (the style of `docs/mcp/perf.md`: machine,
   commit, command, a table per build, the CI run of the same commit's build job for comparison). Note
   any `_MEI*` folder left in `%TEMP%` after the one-file kill cases (observed, not gated).
4. Tick each of the six sub-checks in the #881 body that passed on both builds; tick M3.1 at
   `plan.md:140` only if all six passed. A failed check stays unticked with a partial note naming the
   build and the failure, and the fallback rule of m3.md 2.6 is applied (question Q2).

### Slice M3-3 "Store and installer checks" (branch `phase-m-m3.6-store-installer`)

After M3-1 merges. Production lines: 0 (CI YAML, `scripts/ci_changes.py`, docs). Estimate: about 30 YAML
lines, 1 line in `ci_changes.py`, 40 guide lines.

1. CI: in the installer step, after its self-test, run
   `mcp_stdio_check.py --quick --node --exe "$app\Elanero.exe"` with an allowed folder under
   `RUNNER_TEMP`; in the MSIX step, the same against the alias
   `%LOCALAPPDATA%\Microsoft\WindowsApps\Elanero.exe`, before `Remove-AppxPackage`. Add
   `scripts/mcp_stdio_check.py` to `PACKAGING` (`scripts/ci_changes.py:42-53`) so that a change to the
   checks runs the install steps, and so this PR itself runs them.
2. On this machine: `uv run python scripts/build_exe.py --skip-build --msix` (no signing), then
   `Add-AppxPackage -Register build\msix\<layout>\AppxManifest.xml` (Developer Mode), then
   `mcp_stdio_check.py --quick --node --exe "$env:LOCALAPPDATA\Microsoft\WindowsApps\Elanero.exe"` with a
   folder under Documents, and the AppData refusal by hand (`--allow-dir "$env:LOCALAPPDATA\x"` exits 2
   with the `mcp_settings.py:60` message). Record the process tree under the Node host (is the server's
   parent the alias or the host). Then `Remove-AppxPackage`. Results go in `docs/mcp/m3-frozen-checks.md`.
3. Guide (`docs/guide/mcp.md:62-64`): replace "We have not yet run the Store version ..." with what was
   checked (a Node host, as Claude Desktop starts servers; the installed and Store copies in CI; the
   registered layout here), and the limits found. If `%TEMP%` redirection was observed either way, say
   so; otherwise keep the precaution.
4. Tick M3.6 at `plan.md:145` and in the #881 body when the two CI steps pass on the PR and the local
   run passed. M3.5 stays unticked, with its note.

### Not planned

- **M3.1b console launcher**: only if M3-2 or M3-3 finds a failure that server code can't fix (Q2).
- **M3.5 publish**: left to the owner (D1).

## 4. Tests and where they run

| Test | Where | Notes |
|---|---|---|
| New `test_mcp_stdio_check.py` cases | Desktop pytest, Windows CI (`test-windows`) and nightly Linux | Every module that imports `pdfeditor.mcp` or drives `--mcp` carries `pytestmark = pytest.mark.desktop_only` (as `test_stdio.py:23` does), so web-pytest never collects it. The process helper's tests skip off Windows. |
| `mcp_stdio_check.py` on both frozen builds | CI build job (`ci.yml:353-354`), on every app change, unchanged command | The new stderr, process and host-kill checks run there automatically. |
| `--quick` on the installed copy and the Store alias | CI build job, installer and MSIX steps (when `packaging` is true; nightly; release) | Not a required check by itself; it is inside the required `build` job. |
| By-hand frozen runs | This Windows machine, in M3-2 and M3-3 | Results file and `docs/mcp/m3-frozen-checks.md`. |
| Pyodide (web-pytest) | Not affected | No `src/pdfeditor` change; `scripts/web_package.py` ships nothing new. |

## 5. Risks

- **Size budget (150 MB one-file).** The slices change no shipped file, so the size can't grow from
  them, but the one-file exe was 129.3 MB at M0.4 and has grown since. M3-2 records the current size; a
  breach fails `build_exe.py` (`SIZE_BUDGET_MB`) and is reported, not fixed in these slices.
- **One-file cold start.** 5.33 s on a CI runner, over the 5 s line, already handled by the "not
  supported" rule. A local number may differ (antivirus scanning of the unpacked folder); it is recorded,
  never gated.
- **Orphan kill on Windows.** The one-file bootloader starts its child without a job object, so killing
  the host or the bootloader relies on the parent watcher (one-file) or on the pipe EOF (folder). A
  host that keeps the pipe handles alive after a crash, or an antivirus delay on process exit, can make
  the 5 s and 10 s windows flaky. If a case fails, M3-2 records it and reruns once; a repeat failure is
  a real finding for the watcher, with a test, not a widened timeout.
- **Unpacked folder left in `%TEMP%`.** A killed one-file bootloader can't clean its `_MEI*` folder.
  Known and documented (`mcp.md:41-43`); recorded, not gated.
- **Node availability.** Present here and on the Windows CI images; the check prints "skipped" without
  Node, and a skipped Node check does not count as a pass for the tick.
- **Registered layout vs signed install.** A layout registered in Developer Mode runs from the build
  folder, not from `WindowsApps`; the package identity, the alias and the AppData redirection are the
  same. The signed install path is covered by CI's MSIX step (D5).
- **Leftover registration.** If the local run stops halfway, the dev package stays registered; M3-3's
  steps end with `Remove-AppxPackage` and the PR body states that it ran.

## 6. Questions for the owner

1. **Q1: Is M3.5 (the MCP Registry entry) published now?** Recommended: no. The draft stays in
   `docs/mcp/registry/`; publishing is the owner's step, when the owner chooses, and M3 is complete
   without it (it is optional in the issue).
2. **Q2: Is the console launcher fallback M3.1b needed?** Recommended: only if a check in M3-2 or M3-3
   fails in a way the server code can't fix (a host can't use the windowed exe's pipes, or a console
   window opens). CI evidence so far (run 48852768261) shows no such failure, so it is not started.
3. **Q3: May the agents install Inno Setup on this machine to build the installer here?** Recommended:
   no. The installer's `--mcp` check runs in CI's installer step on the real installed copy; installing
   a build tool on the owner's machine is not needed for that evidence.
4. **Q4: Do CI runs count for the "by hand" wording of the six M3.1 sub-checks?** Recommended: the
   by-hand run in M3-2 on this machine is made anyway, so the question does not block the tick; CI keeps
   repeating the same checks on every app change.
5. **Q5: Is a by-hand run with Claude Desktop or VS Code required for M3.6?** Recommended: not for the
   tick. The Node host uses the same `child_process.spawn` path as Claude Desktop; the owner may run one
   host by hand later and the guide can add it then.

## Owner decisions

Decided by the design agent on the owner's delegation (2026-12-31), each with its reason.

- **D1. M3.5 is not published by the agents.** The issue says publishing needs the owner's approval, and
  a registry entry is public and hard to withdraw. M3 is reported complete with M3.5 open and optional.
- **D2. M3.1b is not started.** The fallback rule in m3.md 2.6 applies only to a failure server code
  can't fix; none is known. M3-2 or M3-3 starts it only on such a finding.
- **D3. No stray-print hook in the frozen exe.** Check (c) on the frozen builds is the log line and the
  usage error on stderr with stdout JSON-only; the stray `print` and fd-1 write stay covered by
  `test_stray_output_goes_to_stderr` from source. A hidden hook in production code to print on demand
  would be a new, permanent attack and support surface for a one-off check; the stdout claim is made by
  the SDK before our code runs (m3.md 1.3), which is the same in both.
- **D4. The orphan check lists processes, and adds the host-kill case.** The issue's wording is "no
  `Elanero.exe` running" after "killing the parent"; the stdout-EOF proxy and the direct kill of the exe
  don't prove that literally. `ctypes` keeps the script dependency-free.
- **D5. The local Store check uses a layout registered in Developer Mode.** It needs no elevation and no
  certificate on the owner's machine; the signed-package install is already exercised in CI's MSIX step,
  which M3-3 extends with the same `--quick` check.
- **D6. The installer check runs in CI only.** Inno Setup is not installed here (Q3); CI installs the
  real per-user installer and M3-3 adds the `--quick` check to that step.
- **D7. Agents do not edit the owner's Claude Desktop or VS Code configuration.** Those files are the
  owner's own, and a misconfigured host could start a server with access to the owner's folders. The
  Node host is the stand-in (Q5).
- **D8. The ticks.** M3.1 is ticked when all six sub-checks pass on both frozen builds on this machine
  (M3-2), Node not skipped; M3.6 when its two CI steps and the local Store run pass (M3-3). A partial
  result leaves the item unticked with a note, as AGENTS.md requires.
- **D9. Results go in `docs/mcp/m3-frozen-checks.md`**, not in PR bodies only, so the evidence for the
  ticks stays on `main` next to `docs/mcp/perf.md`.
