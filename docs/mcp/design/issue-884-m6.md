# M6.5 and M6.6: the guide finished, and the first release with the MCP server

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#884](https://github.com/linguagraph/elanero-pdf-editor/issues/884), tasks M6.5 and M6.6.
Plan lines: `docs/mcp/plan.md:166` ("- [ ] M6.5 User guide checked end to end, with
troubleshooting.") and `docs/mcp/plan.md:167` ("- [ ] M6.6 Release."). M6.3 (`plan.md:164`) is still
open only for its release run, which M6.6 makes. This note builds on
[m6.5.md](m6.5.md) (merged in #1062) and does not replace it: its by-hand checklist (section 2) and
its decisions O1 to O8 still apply. Everything below was checked on `origin/main` at `9ab4913c`
(2026-12-31).

## 1. Verified status

### M6.5

Done on main:

- The page is `docs/guide/mcp.md` (369 lines), titled "Agent access (MCP)" (`mcp.md:1`), with a
  nav entry (`mkdocs.yml:76`), an entry on the guide's front page (`docs/guide/index.md:33`) and a
  pointer from the general troubleshooting page (`docs/guide/troubleshooting.md:59`). Slices 1 and 2a
  of m6.5.md merged in #1065.
- The "Troubleshooting" section is `mcp.md:256-319`. It covers: Elanero not appearing in Claude
  Desktop, the host not starting Elanero, the one-file build, agent access off, the Store AppData
  refusals, a missing Store alias, the allowed-folder messages with all twelve reason tokens, opening
  and replacing files, live mode errors, and a long call stopping early.
- `tests/unit/test_mcp_guide_strings.py` checks 16 quoted phrases in both the guide and their source
  (table at lines 32-53), so the existing quotes cannot drift.

Not done:

- **Slice 2b (the `--walkthrough` stdio scenario) was not built.** #1065's body says why: its reopen
  check needs pypdfium2, and the CI `build` job installs only `.[build]` (`ci.yml:346`), which is
  `pyinstaller`, `mcp` and `jsonschema` (`pyproject.toml:41`). pikepdf is a core dependency
  (`pyproject.toml:24`), but pypdfium2 is only in `dev` (`pyproject.toml:56`). See decision Q2.
- **Slice 3 (the by-hand run) has not been done.** Section 9 of m6.5.md, "Run record", still reads
  "Empty until slice 3." (`m6.5.md:256`). This is the reason M6.5 is unticked.

Guide claims checked against the source in this note (all match unless listed under "Problems"):

| Guide claim | Source |
|---|---|
| Host names `claude-desktop`, `claude-code`, `vscode` (`mcp.md:330`) | `src/pdfeditor/mcp_config.py:26` |
| Claude Desktop and Claude Code use `mcpServers`, VS Code uses `servers` (`mcp.md:333-335`) | `mcp_config.py:152-158`; Claude Code and VS Code also get `"type": "stdio"` |
| The server is named `elanero` in every snippet | `mcp_config.py:27` |
| The copied config is `--mcp` alone and lists no folders (`mcp.md:100-101`) | `mcp_config.py:144-147` (`from_preferences`) |
| With no `--allow-dir`, Documents is used and named (`mcp.md:346-348`) | `mcp_config.py:258-264` |
| A missing folder is kept with a warning (`mcp.md:348-349`) | `mcp_config.py:170-171` |
| A network, relative or `${...}` path stops `--mcp-config` (`mcp.md:349-350`) | `mcp_config.py:169`, `mcp_settings.py:70-72` |
| An overwrite folder is also allowed | `mcp_config.py:150`, `mcp/stdio.py:122` |
| Store alias `%LOCALAPPDATA%\Microsoft\WindowsApps\Elanero.exe` (`mcp.md:354`) | `mcp_config.py:32, 118-126` |
| The one-file note in Preferences (`mcp.md:102`) | `ui/dialogs/preferences.py:384` |
| UI labels: Let AI agents use Elanero (MCP), Add…, Remove, May replace files, Copy configuration for…, Activity log…, Show folder, Clear log… | `preferences.py:308, 325, 335, 337, 357, 370`; `ui/dialogs/activity.py:54, 56` |
| At most 32 folders (`mcp.md:84`) | `mcp_settings.py:26` |
| Folders are read when the host starts Elanero (`mcp.md:88-89`) | `stdio.py:87-107` |
| 40 million pixels (`mcp.md:31`) | `mcp/decode.py:39`, `mcp/service_tools.py:45` |
| `merge_files` 1 GiB (`mcp.md:116`) | `mcp/__init__.py:36` |
| Activity log: 30 days, 5 MB, newest 1,000 (`mcp.md:210`) | `mcp/activity.py:28-29`, `mcp_settings.py:207` |
| Live mode: Share with Agent, Stop Sharing with Agent, Agent connected, Agent is editing…, Stop | `ui/main_window.py:440, 442`; `ui/live_share.py:28-29, 118` |
| Live confirmation closes after five minutes (`mcp.md:240`) | `mcp/live/host.py:62` (`_TTL = 300.0`) |
| Web: 250,000 characters a page (`mcp.md:144`) | `engine/base.py:56` |
| Web: two minutes for the confirm dialog (`mcp.md:170`) | `web/app/src/webmcp/agentConfirm.ts:19` |
| Web: dialog title (`mcp.md:166-167`) | `web/app/src/i18n/en.ts:1070` |
| MCPB folder titles (`mcp.md:24, 26`) | `scripts/mcpb_package.py:91, 100` |
| Bundle name `Elanero-<version>-x64.mcpb` (`mcp.md:15, 23`) | `scripts/build_exe.py:67-68` |

Problems found in the current page:

1. **A stray, stale sentence.** `mcp.md:297`, at the end of the allowed-folder entry, says "The
   unpacking time and the `%TEMP%` leftovers of the one-file build were not measured in this check."
   It does not belong to that entry, and M3-2 has since measured them on one machine: a cold start
   median of 2.79 s for the one-file build, and 13 `_MEI*` folders left in `%TEMP%` that were not
   attributed to a cause (`docs/mcp/m3-frozen-checks.md`, results table and "Notes").
2. **The release page has no bundle yet.** `mcp.md:15-16` sends the reader to the releases page for
   `Elanero-<version>-x64.mcpb`. The newest release is v0.4.1 (2026-11-15), which predates the MCPB
   (#967), so no release holds one. M6.6 makes the claim true; nothing in the guide changes for it.
3. **"The assistant cannot open a file" assumes the bundle.** `mcp.md:298-299` says to install the
   bundle again. A user with a config from Preferences or with `--allow-dir` fixes it there instead.
4. **"The log warns that the execution alias is missing"** (`mcp.md:284`) does not say which log. The
   warning is written by `--mcp-config` on stderr, and by Preferences into the app's log
   (`mcp_config.py:121-125`).
5. **The page's opening** (`mcp.md:8`) says it "explains how to install the Claude Desktop bundle",
   but it also covers Preferences, other hosts, the activity log and live mode.
6. **The issue-tracker line** (`mcp.md:317-319`) asks for the Claude Desktop version only. A report
   needs the host and its version, and Elanero's version and copy (bundle, installer, Store).

Messages the server can give that the page does not mention (from the code):

- "No allowed folder: every path tool will refuse its path." (`stdio.py:124`): every folder given or
  listed was skipped, for example a disconnected drive.
- "--allow-dir: an unexpanded placeholder was ignored" (`stdio.py:76`): the host did not fill a
  `${...}` value. The bundle passes `${user_config.overwrite_directories}` (`mcpb_package.py:80`);
  whether Claude Desktop sends an empty list or leaves the placeholder when no replace folder was
  picked is not verified. If it leaves it, this line appears on every start and is harmless.
- "--allow-dir: folder '…' does not exist; skipped" (`stdio.py:81`).
- A command-line folder that breaks a rule ends the server with exit code 2 before it answers
  (`stdio.py:77-79, 184-185`), and "An allowed folder could not be opened; check the --allow
  options." (`stdio.py:189`). The host then reports that the server did not start.
- The server writes its messages to stderr only, never to a file (`stdio.py:178`), so they are in the
  host's own log. A crash writes "A crash report was saved to …" (`stdio.py:167`).
- "The activity log could not be set up; it is off for this run." (`stdio.py:222`).
- `TOO_MANY_DOCUMENTS`, "Too many documents are open with unsaved changes." (`mcp/errors.py:49`),
  with `--mcp-max-docs` (default 8) and `--mcp-idle-minutes` (default 30) (`stdio.py:57-65`).
- `ENCRYPTED_NOT_SUPPORTED`, "Encrypted PDFs are not supported." (`errors.py:46`).
- `LEAK_UNRESOLVED`, "A redaction left text behind. Undo it before saving." (`errors.py:53`): a save
  is refused while a redaction leak is open (M1.7).

### M6.6

- The release workflow is `.github/workflows/release.yml`. A pushed tag `v*` runs `version` (the tag
  must match `__version__`, lines 31-36, and the Store listing must be current, line 39), then `ci`
  (the whole of `ci.yml`, line 48) and `web-perf` (line 58), then `github-release` (lines 62-98), then
  `microsoft-store` (lines 100-159), which waits for the owner in the `microsoft-store` environment.
- `github-release` already downloads the `elanero-mcpb` artifact (lines 82-85) and attaches every
  file in `assets/` (line 98). The CI `build` job makes it with `build_exe.py --skip-build --mcpb` and
  uploads it on any event but a pull request (`ci.yml:357-362`). So the MCPB asset needs no workflow
  change; it has simply never been released.
- **The release notes do not list the tools.** They are one line about the web engine wheel and
  GitHub's generated notes (`release.yml:98`: `--notes "Web engine wheel: …" --generate-notes`). The
  issue asks for the tools and the MCPB asset to be listed. `gh release create --help` (gh 2.89.0)
  says that text given with `--notes` is prepended to the generated notes, and `--notes-file` reads
  that text from a file.
- `github-release` runs on `ubuntu-latest` with no checkout (lines 64-85), so a notes script there
  needs a checkout step. The tool list is `src/pdfeditor/data/mcp/tools.json` (70 tools; each has
  `name`, `title`, `description`, `annotations`, `inputSchema`), the same file the MCPB manifest
  (`mcpb_package.py:23, 145`) and the self-test (`selftest.py:675`) read.
- **RELEASING.md does not mention the bundle.** Step 10 says the release attaches `Elanero.exe` and
  the installer (`RELEASING.md:107-110`), "Making a release" says the same (line 218), and the
  post-release check downloads only the exe (lines 138-143).
- The app version is 0.4.1 (`src/pdfeditor/__init__.py:3`); the last tag is `v0.4.1`. The "What's
  new" section of `packaging/store/listing-en.md:78-84` is still the v0.4.1 text, and `release.yml`
  refuses a release whose What's new equals the last tag's (`RELEASING.md:227-231`).
- `scripts/build_exe.py --test` prints `built … (N MB) in Ns` and fails over 150 MB (lines 45,
  129-132), then `self-test exit code 0 in X s` (line 146); the report ends `RESULT: OK`
  (`selftest.py:783`), and its MCP line reads `mcp <version>, 70 tools, discover + open + get_text +
  close OK` (`selftest.py:705`). The last recorded local run: 127.5 MB, `RESULT: OK`, at `a15c743e`
  (`m3-frozen-checks.md`). `--skip-build --mcpb` prints `built …\Elanero-<version>-x64.mcpb (N MB)`
  and fails over 150 MB (`build_exe.py:365`, `mcpb_package.py:24, 200-201`).
- **M6.3's release run.** `.github/workflows/mcp-conformance.yml` triggers on `schedule`, on
  `workflow_dispatch` and on `push: tags: ["v*"]` (lines 13-18). It is a separate workflow: it does
  not gate `release.yml`, and nothing in the release waits for it. It installs `.[mcp]` from source on
  Ubuntu (lines 49-52), serves the same server object over Streamable HTTP on `127.0.0.1:8765` through
  the test-only `scripts/mcp_conformance_http.py` (lines 54-73), and runs the pinned
  `@modelcontextprotocol/conformance` `server` command with `--requirements 2026-07-28` and
  `--expected-failures expected-failures.yml` (lines 75-84). A new failure, or a listed failure that
  now passes, fails the run (`expected-failures.yml:6-8`). It tests the source at the tag, not the
  frozen exe. The last three nightly runs passed (52531815076, 52753858498, 52970386977); it has never
  run for a tag.

## 2. M6.5 design: finish the guide (one docs PR)

Branch `docs-m6.5-finish`, from `origin/main`. Haiku writes it; Sonnet reviews it. No production code.
It has two parts, in two commits on the same PR:

**Part 1, the guide** (`docs/guide/mcp.md` only), checked section by section:

| Section | Lines now | What the PR does |
|---|---|---|
| Opening | 1-9 | Problem 5: one sentence on what the page covers |
| What you need, Install the bundle | 11-31 | No change (problem 2 is fixed by M6.6) |
| Which copy of Elanero to use | 33-73 | No change; the Store lines keep their "not verified" marks (m6.5.md O4) |
| Turning agent access on | 75-95 | No change (all labels and limits checked above) |
| Copying the configuration | 97-102 | No change |
| What Elanero does for the assistant | 104-116 | No change |
| Agents in the web app | 118-194 | No change (checked above; M5 owns it) |
| The activity log | 196-217 | No change |
| Letting an agent edit an open document | 219-254 | No change |
| Troubleshooting | 256-319 | Problems 1, 3, 4, 6, and the new entries below |
| Other hosts | 321-369 | No change |

The troubleshooting topics after the PR, in this order. "New" marks an entry this PR adds; the rest
exist and are only corrected where noted.

1. Elanero does not appear in the host (exists).
2. The host cannot start Elanero (exists). **Add:** the server writes its messages to stderr only, so
   they are in the host's own log; a folder on the command line that breaks a rule ends the server
   with exit code 2, and the host reports a failed start; "An allowed folder could not be opened;
   check the --allow options."; a crash leaves "A crash report was saved to …". Where each host keeps
   that log stays "To confirm" until the by-hand run reads it.
3. The one-file `Elanero.exe` is not supported (exists).
4. Every path is refused: agent access is off (exists).
5. **New: every path is refused: no folder could be used.** "No allowed folder: every path tool will
   refuse its path.", with the skipped-folder lines ("A folder in Preferences was skipped: …",
   "--allow-dir: folder '…' does not exist; skipped").
6. **New: "an unexpanded placeholder was ignored".** Harmless when no replace folder was picked in the
   bundle; otherwise the host did not fill a folder. Which of the two Claude Desktop does is "To
   confirm" until the run.
7. Store build: the AppData refusals (exists).
8. Store build: the alias is missing (exists). Problem 4: say where the warning appears.
9. Allowed-folder messages (exists). Problem 1: remove the stray sentence. Move the one-file note to
   entry 3 only if the owner wants the measured numbers in the guide (decision Q4).
10. The assistant cannot open a file (exists). Problem 3: cover Preferences and `--allow-dir` too.
    **Add:** `ENCRYPTED_NOT_SUPPORTED` and `TOO_MANY_DOCUMENTS` with `--mcp-max-docs`.
11. The assistant cannot replace a file (exists).
12. **New: a save is refused after a redaction.** `LEAK_UNRESOLVED`: undo the redaction, mark the
    remaining text, apply again, then save.
13. Live mode errors (exists).
14. A long call stops early (exists; the run fills in the host setting, per m6.5.md O6).
15. **New: the activity log is off for this run.** "The activity log could not be set up; it is off
    for this run."; the tools still work.
16. Reporting a problem. Problem 6: host and version, Elanero version and copy.

Every new quoted phrase also gets a row in the table of `tests/unit/test_mcp_guide_strings.py`
(decision Q3). That is a test change, so CI runs `test-windows` for this PR, which is wanted.

**Part 2, the run record.** The owner runs m6.5.md's by-hand checklist (section 2, steps 1 to 11) on a
local `--all` build of `main` with its MCPB (commands in section 3, step 1). Haiku writes the results
into m6.5.md section 9 ("Run record") and turns each "To confirm" in the guide into what the run
showed, or leaves it marked when the run could not show it. If the run finds a product bug, it is
filed as an issue and does not go into this PR.

Production lines: 0. Docs about 60 to 100 lines; test rows about 10.

## 3. M6.6 design: the release

Four steps, in order. Steps 3a and 3b are PRs under the normal procedure. **Step 3c (tag and GitHub
release) and the Store approval in it are outward-facing and hard to reverse: they need the owner's
explicit go-ahead in chat, given after 3a and 3b are merged, and no agent runs them without it.** A
pushed tag is never moved or deleted (`RELEASING.md:144-146`), and a published release is public at
once.

### 3a. Release notes list the tools and the MCPB (code PR)

Branch `phase-m-m6.6a-release-notes`. Haiku implements; Sonnet reviews.

- `scripts/release_notes.py` (stdlib only, about 60 lines): reads `src/pdfeditor/data/mcp/tools.json`
  and an `--assets` folder, and writes Markdown to `--out`: the existing wheel line first (passed in
  with `--wheel-file` and `--wheel-sha256`), then an "Agent access (MCP)" section: the bundle's file
  name and its sha256, a link to `https://linguagraph.github.io/elanero-pdf-editor/guide/mcp/`, and
  the tools as a `<details>` list of `name`: `title`, sorted, with their count. It fails when the
  folder holds no `Elanero-*-x64.mcpb`, or more than one, or when `tools.json` lists no tools.
- `release.yml`, job `github-release`: add an `actions/checkout` step (pinned like the others, with
  `persist-credentials: false`), run `python3 scripts/release_notes.py … --out notes.md`, and change
  line 98 to `gh release create "$TAG" assets/* --verify-tag --notes-file notes.md --generate-notes
  --title "Elanero $TAG"`. The wheel sha256 check at lines 95-97 stays before it.
- `RELEASING.md`: step 10 and "Making a release" name the `.mcpb` as a third asset; step 14 adds
  `gh release download vX.Y.Z --pattern "Elanero-*-x64.mcpb"` and a sha256 comparison with the notes;
  a new step after 10 checks the tag's `mcp-conformance` run (section 3d).
- Test `tests/unit/test_release_notes.py`: the notes name every tool in `tools.json` and the count,
  name the bundle and a 64-hex sha256 that matches the file, put the wheel line first, and fail with
  no bundle or two. It runs in desktop pytest; it reads files only.

Production lines: about 80 (script and workflow). Under the 1,800 cap.

### 3b. Version and What's new (release PR)

Branch `phase-m-m6.6b-version`. Haiku writes it; Sonnet reviews.

- Set the version to the one in decision Q1 in every place `RELEASING.md:21-28` lists:
  `pyproject.toml`, `src/pdfeditor/__init__.py`, `web/app/package.json`, both places in
  `web/app/package-lock.json`, `web/app/src/version.ts`.
- Replace "What's new in this version" in `packaging/store/listing-en.md` with text that names agent
  access (MCP) for Claude Desktop and other hosts, within its 1,500 characters.
- Checks: `uv run python scripts/store_listing.py` exits 0, and the four grep lines of
  `RELEASING.md:23-27` print the same version.
- The PR body carries the pre-tag results of RELEASING.md steps 3 to 8a (the owner's machine for the
  steps that need it), including the local build of step 3c.1.

### 3c. Tag and publish (owner go-ahead required)

Run from the main checkout once 3a and 3b are merged, the M6.5 PR is merged, and the owner says go.
Version `X.Y.Z` is the one from Q1.

1. **Local build from the updated main** (the issue's report):

   ```sh
   git fetch origin main && git switch main && git merge --ff-only origin/main
   uv run python scripts/build_exe.py --test
   ```

   Expected: `built …\dist\Elanero.exe (N MB) in Ss` with N at most 150 (127.5 MB at `a15c743e`),
   `self-test exit code 0 in X s (includes unpacking)`, and a report that ends `RESULT: OK` and has the
   MCP line `mcp 2.4.x, 70 tools, discover + open + get_text + close OK`. For the by-hand run and the
   MCPB size:

   ```sh
   uv run python scripts/build_bootloader.py
   uv run python scripts/build_exe.py --all --test
   uv run python scripts/build_exe.py --skip-build --mcpb
   ```

   Expected: `RESULT: OK` for both builds, then `built …\dist\Elanero-X.Y.Z-x64.mcpb (N MB)` with N
   at most 150. Report N for the exe and the bundle and the self-test result in 3b's PR and in the
   issue.
2. **Tag (owner go-ahead).**

   ```sh
   git tag -a vX.Y.Z -m "Elanero X.Y.Z" && git push origin vX.Y.Z
   ```

   Expected: `release.yml` starts and its `version` job is green; `mcp-conformance.yml` starts for the
   same tag.
3. **Watch the release.**

   ```sh
   gh run list --workflow release.yml --limit 1
   gh run watch <run-id>
   ```

   Expected: `version`, `ci`, `web-perf` and `github-release` green; `microsoft-store` waiting.
4. **Check the GitHub release.**

   ```sh
   gh release view vX.Y.Z --json assets,body --jq '.assets[].name, .body'
   ```

   Expected assets: `Elanero.exe`, `pdfeditor-X.Y.Z-setup.exe`, `Elanero-X.Y.Z-x64.mcpb`. Expected
   body: the wheel line, the "Agent access (MCP)" section with the bundle's sha256 and 70 tool names,
   then GitHub's generated notes.
5. **Store (owner approval in Actions).** Read the What's New text, then approve the
   `microsoft-store` job (`RELEASING.md:116-118`). Expected: the job uploads and submits the MSIX.
   This is a second go-ahead: approving it sends the build to Microsoft certification.
6. **Post-release check** (`RELEASING.md:138-143`, plus the bundle):

   ```powershell
   gh release download vX.Y.Z --pattern Elanero.exe --pattern "Elanero-*-x64.mcpb" --dir $env:TEMP\elanero-check
   & $env:TEMP\elanero-check\Elanero.exe --self-test --self-test-report $env:TEMP\st.txt
   Get-Content $env:TEMP\st.txt -Tail 1
   Get-FileHash $env:TEMP\elanero-check\Elanero-X.Y.Z-x64.mcpb -Algorithm SHA256
   ```

   Expected: `RESULT: OK`, and the hash equals the one in the release notes. Then install the
   downloaded bundle in Claude Desktop and repeat m6.5.md step 8 (redact the fixture, a clean leak
   check, save a new file that opens in pikepdf and renders in pypdfium2): this is the issue's "Done
   when" on the shipped asset (decision Q5).

If a job fails, re-run only that job (`release.yml:11`). If the release itself is bad, follow
"Rollback (manual)" (`RELEASING.md:365-389`): never delete the tag.

### 3d. M6.3's release run

Triggered by the tag push in 3c.2, by `mcp-conformance.yml`'s `push: tags: ["v*"]`. Check it with:

```sh
gh run list --workflow mcp-conformance.yml --event push --limit 3
```

Pass: the run for `vX.Y.Z` is `success`. It checks the 2026-07-28 core requirement set of the pinned
conformance suite against the server from the tag's source over loopback HTTP, with the expected
failures of `scripts/mcp_conformance/expected-failures.yml` (fixture-only tools and resources, and
features the server does not offer). It does not test the frozen exe or stdio; the CI `build` job's
`mcp_stdio_check.py` run inside `release.yml` covers those. A red run does not stop the release; it is
a bug to fix in the next release, and M6.3 stays unticked until a tag run passes.

### 3e. Release record (docs PR)

Branch `docs-m6.6-release-record`. Haiku writes into section 9 of this note: the tag, the run URLs of
`release.yml` and `mcp-conformance.yml`, the exe and bundle sizes, the self-test result, the asset
names and the bundle's sha256, and the post-release check. It ticks M6.3 and M6.6 (section 7). This PR
says `Closes #884` only if every "Done when" item holds (decision Q6).

## 4. Tests, and where each runs

| Change | Check | Where |
|---|---|---|
| M6.5 PR | `uv run python scripts/build_site.py` (mkdocs strict: links, anchors, nav) | locally; CI `docs.yml` |
| M6.5 PR | `uv run ruff check .`, `uv run ruff format --check .`, `uv run lint-imports` (unchanged code; confirms nothing else moved) | locally; CI `checks` |
| M6.5 PR | `uv run pytest tests/unit/test_mcp_guide_strings.py` with the new rows | locally; CI `test-windows` |
| M6.5 PR | m6.5.md's by-hand checklist | owner, Windows 11, local `--all` build and MCPB |
| 3a | `uv run pytest tests/unit/test_release_notes.py`; full `ruff check`, `ruff format --check`, `lint-imports`, `mypy`, `pytest` | locally; CI `checks`, `test-windows` |
| 3a | The notes script on a real run | only in `release.yml` at the tag (no dry run exists); a local run on `dist/` after `--mcpb` stands in |
| 3b | `uv run python scripts/store_listing.py`; the version greps | locally; `release.yml` `version` job at the tag |
| 3c | `uv run python scripts/build_exe.py --test`; `--all --test`; `--skip-build --mcpb` | owner's machine, before the tag |
| 3c | Full CI, the build, `mcp_stdio_check.py` on both builds, installer and MSIX install checks | `release.yml` `ci` job at the tag |
| 3d | MCP conformance suite | `mcp-conformance.yml` at the tag |
| 3c | Post-release self-test, sha256, Claude Desktop "Done when" | owner, by hand |

Not run in any of these: Pyodide and Playwright (no web change beyond the version string; the
release's `ci` and `web-perf` run them), a local Store registration (M3.6 records why).

## 5. Risks

- **The release is public and cannot be withdrawn cleanly.** A tag stays forever, and Store users get
  the build once certified. Mitigation: the owner's go-ahead for 3c.2 and 3c.5; the local build and
  the by-hand run before the tag; the rollback procedure in `RELEASING.md`.
- **The notes script only runs for real at the tag.** A bug there fails `github-release` after `ci`
  passed. Mitigation: the unit test, and the job can be re-run alone without a rebuild
  (`release.yml:11`) once a fix is merged; but a fix to the script needs a new commit, which the tag
  does not contain. So a failure there means a draft is removed and the release is redone with a new
  patch version. Keep the script small and test it on a local `dist/`.
- **The version bump touches the web app**, so the web deploy and `web-perf` see a new version.
  `web-perf` compares with `baseline_ref`, and step 10a moves it after the release.
- **Host behaviour is not ours.** The by-hand run records the host versions; the guide quotes only
  Elanero's messages (m6.5.md section 6).
- **The run may find a bug.** Then the release waits for the fix, or the owner records why it can
  wait. The tick waits either way.
- **Conformance can go red for a reason outside our code** (a new suite rule on a pinned version
  should not happen, but the runner image can change). It does not block the release, and M6.3 waits.
- **The Store job fails while another submission is in certification** (`RELEASING.md:224-225`).
  Then it is re-run later; the GitHub release is not affected.

## 6. Owner decisions

Decided by the Opus 5.5 design agent on 2026-12-31, under the owner's delegation, except where the
owner's own go-ahead is required. The owner may overrule any of them when reviewing this PR.

- **Q1: which version is the first release with the MCP server? Decided: 0.5.0.** Reason: agent
  access is a new feature for users, not a fix, so the minor number goes up; nothing breaks for
  existing users.
- **Q2: build m6.5.md slice 2b (the frozen `--walkthrough`) before M6.5 ticks? Decided: no; it
  becomes an M6 follow-up.** Reason: the CI build job lacks pypdfium2, adding it widens the build's
  environment, and the same path is covered in process (`tests/mcp/test_redaction.py`,
  `tests/mcp/test_adversarial.py`) and by hand on the frozen bundle (m6.5.md step 8 and 3c.6). This
  overrides m6.5.md O3 for M6; the follow-up goes into the "M6 follow-ups" list of `docs/mcp/plan.md`.
- **Q3: add the new quoted phrases to `test_mcp_guide_strings.py` in the docs PR? Decided: yes.**
  Reason: the test exists to stop exactly this drift; the rows are test code, not production code.
- **Q4: put the measured one-file numbers (2.79 s, 13 `_MEI*` folders) in the guide? Decided: no.**
  Reason: one machine and one run; the product's own notice says "about 5 s" and "about 240 MB"
  (`mcp_config.py:91-95`), and the guide should match what the product says. Only the stray sentence
  goes.
- **Q5: where does the issue's "Done when" scenario run? Decided: on the released bundle, after 3c, as
  well as in the M6.5 run on the local build.** Reason: "given only the MCPB install" is about what
  users get; the local run finds problems before the tag, the released run proves the shipped file.
- **Q6: close #884 when M6.5 and M6.6 tick, with M3.5 unticked? Decided: yes, with `Closes #884` in the
  release-record PR.** Reason: M3.5 is optional and was dropped by the owner ("M3.5 won't be done",
  `plan.md:144`), M2 is deferred by owner decision, and M0.3's open parts were carried to M3.1, which
  is ticked. The PR body says so, so the "every task ticked" line of the issue is read with those
  recorded decisions.
- **Q7: list the bundle's sha256 in the release notes? Decided: yes.** Reason: the wheel already has
  one there (`release.yml:93-98`), and it lets a user check the file they install into Claude Desktop.
- **Q8: may an agent push the tag or approve the Store job? Decided: no; owner's go-ahead required.**
  Not delegable: both are outward-facing and hard to reverse. The coordinator asks the owner in chat
  after 3a, 3b and the M6.5 PR are merged, with the local build results.

## 7. Ticks

The rule (AGENTS.md, "Progress tracking"): an item is ticked only when its tests and checks pass.
Partial work stays unticked with a short note, for example `- [ ] M6.6 Release. _(partial: notes
script merged in #…; not yet tagged)_`.

| Item | Ticked in `docs/mcp/plan.md` and #884 when | By |
|---|---|---|
| M6.5 | The M6.5 PR is merged with the run record in m6.5.md section 9 and every guide entry checked or still marked "To confirm" with the reason | the M6.5 PR itself |
| M6.3 | The `mcp-conformance` run for the release tag is green | the release-record PR (3e) |
| M6.6 | The GitHub release has the three assets and notes that list the tools and the bundle, the local build size and self-test result are reported, and the post-release check passed | the release-record PR (3e) |
| #884 | All of the above, and the "Done when" scenario passed on the released bundle (Q5, Q6) | `Closes #884` in 3e |

If the Store job is still in certification at 3e, M6.6 still ticks (the Store submission is recorded
as submitted, not as live). If any check in a row fails, that row stays unticked with a note, and the
others tick on their own.

## 8. Not verified in this note

- Whether Claude Desktop sends an empty list or the raw placeholder for an empty optional folder field.
- Where each host keeps a server's stderr, and each host's message for a server that does not start.
- Whether Claude Desktop supports form elicitation (it decides how a replace behaves with the bundle).
- That `--notes-file` with `--generate-notes` prepends the file's text: read from `gh release create
  --help` (gh 2.89.0), which states it for `--notes`; 3a's PR checks it on a draft release before merge
  if the owner allows one, or on the release itself.

## 9. Release record

Empty until 3e.
