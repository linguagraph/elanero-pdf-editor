# Issue #1121: MCP setup is unreliable (folder access, restarts, Codex and ChatGPT configs)

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1121](https://github.com/linguagraph/elanero-pdf-editor/issues/1121). A user turned agent
access on, added a folder, copied the configuration for Claude Desktop (Microsoft Store build), pasted it
and restarted Claude Desktop. Every path was refused with `PATH_NOT_ALLOWED`, nothing said why, and the
agent, reading Elanero's own tool descriptions, told the user that folders come only from `--allow-dir`.

This note sits with the other Agent access notes in `docs/mcp/design/` (as `issue-1119.md` does). It is
not a Phase M plan task, so implementation branches are `fix-1121-<slice-name>` and nothing is ticked in
`docs/mcp/plan.md` or `PLAN.md`.

Verified on `origin/main` at 778932db (2027-01-02, after #1124 merged). Production line counts exclude
tests and generated files, as AGENTS.md says.

## 1. Verified status

### 1.1 What the copied configuration does

| Fact | Evidence |
| --- | --- |
| "Copy configuration for…" copies `--mcp` alone, so the server reads the Preferences settings file, not the command line. | `src/pdfeditor/ui/dialogs/preferences.py:536-544` calls `mcp_config.snippet(host, from_preferences=True)`; `src/pdfeditor/mcp_config.py:144-147` drops the folders |
| The Store copy is started through its execution alias `%LOCALAPPDATA%\Microsoft\WindowsApps\Elanero.exe`, only when `bundle.channel()` is "Microsoft Store". | `mcp_config.py:32`, `:109-126`; `src/pdfeditor/bundle.py:40-59` |
| Three hosts only: Claude Desktop, Claude Code, VS Code. No Codex, no ChatGPT. | `mcp_config.py:26`, `:152-159`; `preferences.py:67-72` |
| The copy button copies from the **saved** settings' point of view, but does not save. Agent settings are saved only by **OK**; Cancel, Esc or the close button drop them. A user who adds a folder, copies, pastes and restarts the host with the dialog still open (or closes it without OK) gives the server a file with no folder. | `preferences.py:536-544` (no save), `:500-534` `_save_agent_access`, called only from `accept()` at `:974` |
| The settings file is `data_dir()/mcp/settings.json`; `data_dir()` is `%LOCALAPPDATA%\pdfeditor` for every copy (source, installer, portable, Store). Nothing in the path names the copy. | `src/pdfeditor/mcp_settings.py:48-50`; `src/pdfeditor/core/paths.py:27-43` |
| If `LOCALAPPDATA` (and `XDG_STATE_HOME`) are missing from the server's environment, `data_dir()` becomes `~/.local/state/pdfeditor`, where no settings file exists, so the server sees agent access off. | `core/paths.py:39-41` |
| Under MSIX, a Store app's writes under `%LOCALAPPDATA%` go to `Packages\<family>\LocalCache\Local`. The code uses this only to show paths. | `core/paths.py:50-66` (`visible_path`); `docs/mcp/design/m3.md:50`; `docs/mcp/design/m4.md:459` (R11) |
| The settings are saved with a temp file and `os.replace`. | `mcp_settings.py:191-197` |

### 1.2 What the server does

| Fact | Evidence |
| --- | --- |
| The settings are read **once, at start**. | `src/pdfeditor/mcp/stdio.py:183` `_config` -> `:120` `_preference_folders` -> `:91` `mcp_settings.load()` |
| The folder policy is built twice from that one reading: once for the log filter, once inside the core. Both are fixed for the life of the process. | `mcp/stdio.py:187-191` (`FilePolicy`, `install_logging`); `src/pdfeditor/mcp/core.py:183-184` (`self.policy`, passed to `HandleTable`); `src/pdfeditor/mcp/logs.py:27-29` (the filter copies the folders at construction) |
| Every path tool reads `ctx.core.policy`. | `mcp/save.py:62`, `:83`; `mcp/service_tools.py:116`, `:152`, `:184`, `:214`, `:251-257`; `mcp/decode.py:73`; `mcp/handles.py:65`, `:74`, `:86` |
| Command-line folders replace the Preferences folders wholesale. | `mcp/stdio.py:110-120` |
| Agent access off, a folder that fails a rule, a missing folder, and "no allowed folder" are each only a WARNING on stderr, which only the host's log shows. | `mcp/stdio.py:92-93`, `:101-103`, `:123-124` |
| Live mode (a window shares its document) reads the same Preferences folders through the same function. | `src/pdfeditor/app.py:85-94` (`_live_config`) |
| `PATH_NOT_ALLOWED` says "The path is not in an allowed folder.", with a reason such as `outside` or `link`; nothing says that no folder is shared or that access is off. | `src/pdfeditor/mcp/errors.py:42`; `src/pdfeditor/mcp/paths.py:30-31` |
| Every path parameter tells the agent "Folders are set by the host." This is wrong for the Preferences setup and is what sent the agent to `--allow-dir`. | `src/pdfeditor/mcp/catalogue.py:52-57` (`_PATH`); `scripts/make_mcp_tools.py:50` (`PATH_DESCRIPTION`); 10 fields in `src/pdfeditor/data/mcp/tools.json` (lines 88, 92, 281, 652, 776, 1224, 1585, 1687, 2426, 2493) |
| The web tools do not carry this text (no path tools in the web), so the change does not touch `web/app/src/webmcp/tools.generated.ts`; its `--check` is still run. | `grep "set by the host" web/app/src` finds nothing |
| The server instructions say nothing about folders. | `src/pdfeditor/mcp/sdk.py:49-54` |

### 1.3 What the user is told

| Fact | Evidence |
| --- | --- |
| The page says a change applies "when the agent's host next starts Elanero", and shows no sign of whether that happened. | `preferences.py:320-326`; `docs/guide/mcp.md` ("The list is read when the assistant starts Elanero") |
| The guide says the Store version "has not been run with Claude Desktop or VS Code"; only a CI spawn from a Node host was checked. | `docs/guide/mcp.md:66-74` |
| The guide's recommended Claude Desktop route is the `.mcpb` bundle, which keeps its folders in Claude Desktop's own install dialog and does not use the settings file. | `docs/guide/mcp.md:22-32`; `m4.md:459` (R11) |

### 1.4 What caused the user's failure

**Not proven.** Three causes fit the symptoms, and the code cannot tell them apart after the fact:

1. **The settings were never saved** (the dialog was still open or closed without OK when the host
   started Elanero). Verified possible: §1.1, row 4.
2. **A settings file mismatch between copies.** The Store server reads the package's view of
   `%LOCALAPPDATA%\pdfeditor\mcp\settings.json`. On a machine where a source run, the installer or the
   portable exe also ran, the real file and the package's private copy can differ. How Windows treats the
   temp-file-plus-`os.replace` save when the real file already exists outside the package is **To
   confirm** (Microsoft documents that new files go to the package's private folder and existing files
   may be changed in place; a rename over an existing file is not described).
3. **The host runs in a package context** and its child sees another AppData view (`m3.md:763`, R8).
   Whether the current Claude Desktop for Windows is an MSIX package is **To confirm**.

Whichever it was, nothing let the user find out. That is what this design fixes.

### 1.5 Host facts (checked 2027-01-02)

| Host | Fact | Status |
| --- | --- | --- |
| Codex CLI, IDE extension | Config `~/.codex/config.toml`, project `.codex/config.toml` (trusted projects only); stdio keys `command`, `args`, `env`, `env_vars`, `cwd`, `startup_timeout_sec` (default 10), `tool_timeout_sec` (default 60), `enabled`; CLI `codex mcp add <name> --env VAR=VALUE -- <command>`. | From OpenAI's MCP page (learn.chatgpt.com/docs/extend/mcp, the target of developers.openai.com/codex/mcp) |
| Codex on Windows | `~` is `%USERPROFILE%`, and `CODEX_HOME` moves the folder. | **To confirm** (third-party sources only) |
| Codex environment | Codex starts stdio servers with a reduced environment; a Windows default list includes `USERPROFILE`, `TEMP`, `TMP`, `PATH`. Whether `LOCALAPPDATA` and `APPDATA` are forwarded by default is not documented. | **To confirm**; the snippet forwards them with `env_vars`, which the page documents |
| ChatGPT desktop app | OpenAI's page: "The ChatGPT desktop app, Codex CLI, and IDE extension share this configuration"; in the app, Settings > MCP servers > Add server (STDIO or Streamable HTTP), Save, Restart. | Documented; **To confirm** on the Windows app, and whether the servers serve ordinary chats or only Codex tasks |
| ChatGPT on the web | Developer mode takes remote (SSE, streaming HTTP) servers only and does not read local Codex files. A local stdio server cannot be used. | From OpenAI's developer-mode page; out of scope (§2.8) |
| Claude Desktop | Config `%APPDATA%\Claude\claude_desktop_config.json`; quitting from the tray is needed for a restart. | Path seen on the reporting machine; whether a packaged Claude Desktop uses a redirected path is **To confirm** |
| Claude Code | `claude mcp add <name> -- <command> <args>`; user scope in `~/.claude.json`, project scope in `.mcp.json`. | Documented by Anthropic; the exact Windows quoting of the Store alias path is **To confirm** by hand |

### 1.6 Not verified here

- A Store install with each host on a real machine (the guide says this was never done).
- The cold start time of the Store alias under Codex's 10 s default `startup_timeout_sec`.

## 2. Design

The fix has two halves: **make the common path work without a restart and without a missed OK**, and
**make every remaining failure visible in Elanero, in words a user can act on**. No step writes a host's
configuration except one optional button, behind an explicit click with a preview and a backup.

### 2.1 Agent access settings save at once

The Agent access page saves each change as it is made (switch, Add, Remove, the "May replace files"
tick), with the same `mcp_settings.save` and the same error message as today. OK and Cancel no longer
affect this page, and its caption says so: "Changes to agent access are saved at once." The dropped-folder
check of `_save_agent_access` runs on page load instead of on OK (it removes a stored folder that fails
the rules, then saves and names it, as today). The unreadable-file rule is unchanged: the file is replaced
only after the user's first change.

Why: it removes cause 1 outright, and it matches live reload (§2.2): a change that takes effect at once
must not wait for a second button. Rejected: saving on "Copy configuration" only (still loses a change
made after copying) and a "pending changes" warning (one more thing to read).

### 2.2 The running server follows the settings file

For the Preferences setup only (no `--allow-dir` or `--allow-overwrite`), the server re-reads
`settings.json` when its stamp (`st_mtime_ns`, `st_size`, inode or file ID) changes, checked once at the
start of each tool call (one `os.stat`). Command-line folders stay fixed, as today.

- A new `PolicySource` in `pdfeditor.mcp` owns the current `FilePolicy` and the stamp. `McpCore.policy`
  becomes a property that asks the source; `HandleTable` takes the source, not a policy. The stdio server
  and live mode (`app.py:_live_config`) build the same source.
- The log filter scrubs the **union** of every folder the process has used, so a folder removed mid-run
  is still scrubbed from later log lines. `AllowedPathFilter` gains `add_folders`.
- The file is replaced atomically (`mcp_settings.py:191-197`), so a half-written file is never read. A
  malformed or unreadable file keeps the last good settings and logs one WARNING per stamp.
- **Narrowing applies at once.** After a reload, a tool on a handle whose source is no longer inside an
  allowed folder refuses with `PATH_NOT_ALLOWED`, reason `folder_no_longer_shared`; `close_document`
  still works. Adopted live handles (the window's own share, D81) are exempt, because the window's click
  governs them. Turning agent access off makes every path refuse with reason `agent_access_off`.
- No reload while a tool runs: the check is at the start of the call, under the same lock the call takes.

Why: hosts keep the server alive (Claude Desktop's tray), so "restart the host" is what failed here.
Rejected: a file watcher thread (more moving parts, same result as one `stat` per call), and reload only
when a path tool runs (a switched-off server would still serve open handles).

### 2.3 Each running server reports what it sees

At start and after each reload, a Preferences-mode or command-line server writes
`data_dir()/mcp/running/<pid>-<start-time>.json`, replaced atomically:

```json
{"version": 1, "pid": 1234, "started": "2027-01-02T10:00:00Z", "channel": "Microsoft Store",
 "program": "<sys.executable>", "settings_file": "<visible_path(settings_path())>",
 "settings_stamp": "<mtime_ns>:<size>", "source": "preferences", "access": "on",
 "folders": ["D:\\Scans"], "skipped": ["the folder does not exist"]}
```

`skipped` holds the fixed reason phrases only (`mcp_settings.folder_problem`), never the path. The file
is removed at exit; a reader ignores (and deletes) a file whose PID is gone or whose process start time
differs, so a crash cannot show a ghost "connected". No document name, text or tool argument is ever
written.

A new option `--mcp-status` runs the same configuration code as `--mcp` (the same `_config`, the same
checks), prints the same object as JSON on stdout (through `mcp_config._Output`, so the windowed exe can
print) and exits 0 without starting the SDK. Because it goes through the same command as the host, it
runs in the same package context as the host's child.

### 2.4 The Agent access page shows the status and can check the setup

- **Status line**, refreshed when the page opens, after each save and every 5 s while the page is
  visible: "1 agent is using Elanero and sees 2 folders." / "No agent is using this copy of Elanero
  (Microsoft Store)." / "An agent is using older settings; restart the host." (a stamp differs after a
  change, which live reload makes rare: it means a command-line server, whose folders are fixed).
- **Check setup** button (the issue calls it "Check connection"). On click, as a cancellable `Job` off the
  GUI thread, it runs a headless `mcp_check.check()` (a new top-level module beside `mcp_config`, no Qt)
  that:
  1. runs **this copy's own** launch command (`mcp_config._launch()`) with `--mcp-status`, with a 20 s
     timeout, and compares what that process reads with what this window saved: settings file, stamp,
     access, folders;
  2. reads, **read-only**, the known host config files (Claude Desktop, Claude Code user scope, Codex,
     VS Code user `mcp.json` when present), finds an `elanero` entry, and compares its command and
     arguments with this copy's snippet. It never runs a command read from a host's file.
- The result is a short list of findings, each with what to do, for example:
  - "Claude Desktop starts a different copy of Elanero (C:\…\Programs\pdfeditor\Elanero.exe). Copy the
    configuration again from this copy, or share the folder in that copy."
  - "Codex starts Elanero with --allow-dir, so it ignores this page."
  - "The copy your hosts start reads a different settings file and sees no folders." (the Store
    mismatch, cause 2), with a link to the guide section that explains it.
  - "No Elanero entry found in Claude Desktop's configuration."
  - "Everything matches: 2 folders shared."
- Reading host files needs no consent beyond the click: they are local, nothing leaves the computer, and
  only the `elanero` entry is kept in memory. The page names each file it read.

### 2.5 Words for the agent

- Path fields (`catalogue._PATH`, `make_mcp_tools.PATH_DESCRIPTION`): "Absolute path inside a folder the
  user shared with Elanero (in Elanero: Edit > Preferences > Agent access, or the host's own setting)."
  Regenerate `tools.json`.
- `PATH_NOT_ALLOWED` gains fixed reasons `no_folder_shared`, `agent_access_off` and
  `folder_no_longer_shared` (§2.2). `FilePolicy` knows when it has no roots and why (the source tells it).
  The message stays a fixed string; no path is echoed (D2).
- Server instructions (`sdk.py:49-54`) gain one sentence: "The user chooses the folders Elanero may use;
  if a path is refused with no_folder_shared or agent_access_off, ask the user to share a folder in
  Elanero's Agent access preferences rather than editing the host configuration."

### 2.6 Hosts: Codex and the ChatGPT desktop app

- `mcp_config.HOSTS` gains `codex`. The snippet is TOML text, produced by a small fixed emitter (one
  table, strings as TOML literal strings `'...'` so backslashes stay as written, arrays of basic strings).
  No TOML writer library is added; the emitter is tested by parsing its output with `tomllib`.

  ```toml
  [mcp_servers.elanero]
  command = '%LOCALAPPDATA%\Microsoft\WindowsApps\Elanero.exe'
  args = ["--mcp"]
  env_vars = ["LOCALAPPDATA", "APPDATA", "USERPROFILE"]
  startup_timeout_sec = 30
  ```
  (the real snippet holds the expanded path; `env_vars` guards against §1.1's `data_dir()` fallback; the
  30 s timeout is a safe upper bound until a cold start is measured, **To confirm**).
- The Copy menu lists "Claude Desktop", "Claude Code", "VS Code", "Codex (CLI and IDE)", and "ChatGPT
  desktop app". The ChatGPT entry copies the Codex snippet, because the two share `config.toml`, and its
  status text gives the in-app route (Settings > MCP servers > Add server > STDIO). The entry stays until
  the Windows app is checked by hand; if that check fails, the entry is removed in the same slice.
- Each entry's status text says where to paste and which restart is needed ("Quit Claude Desktop from the
  tray icon, then start it").
- "Copy command line" for Claude Code and Codex copies the one-line CLI form (`claude mcp add elanero --
  "<command>" --mcp`, `codex mcp add elanero -- "<command>" --mcp`), which is less error-prone than
  editing their files. `--mcp-config codex` prints the TOML for scripts.

### 2.7 Optional "Add to Claude Desktop" (explicit click only)

**The rule: Elanero never edits a host's configuration file unless the user clicked a button on that
screen that names the host and says it will change that file.** No background writes, no writes at
install or update, no other host in this issue.

The button shows a preview dialog first: the file path, the exact `elanero` entry before and after, and
"A backup is kept as claude_desktop_config.json.elanero-backup-<date>". On **Add**, it reads the file,
refuses if it is not valid JSON (and says so, changing nothing), changes only `mcpServers.elanero`, keeps
every other key and its order, writes a backup beside the file, then writes with temp-file plus replace and
re-reads to verify. If Claude Desktop is running, the dialog says to quit it from the tray and start it.

The button is **disabled in the Store copy** until §1.4 cause 2 is confirmed, because the Store copy's
write to `%APPDATA%` could land in its private copy that Claude Desktop never reads. Claude Code and Codex
get the command-line copy instead (their files are rewritten by the hosts themselves; `~/.claude.json`
holds much more than MCP entries).

### 2.8 Rejected alternatives

- **Folders in the launch arguments by default** (`--allow-dir` in every snippet). Each folder change
  would mean editing the host config and restarting the host, the folders would live in two places, and
  hosts that sync configs would spread private folder names. It stays available (`--mcp-config`).
- **One-click install into every host as the main path.** Editing other programs' files is an action the
  user must ask for; TOML writing needs a library; the Store redirection may send the write to a private
  copy. Kept as one optional, guarded button.
- **Move the settings out of AppData** (Documents, or the user profile). Does not fix a mismatch between
  copies, puts a config file in a user folder, and does not detect a stale server.
- **A status line without live reload.** It would only tell the user to restart the host, which is what
  failed here.
- **ChatGPT on the web.** Needs a network-facing server, against "Elanero itself makes no network calls"
  (`docs/guide/mcp.md:4-5`).
- **Telling the agent the folder list** (a `list_shared_folders` tool). Sends private folder names to the
  model; the fixed reasons in §2.5 are enough for the agent to send the user to the right place.

## 3. Slice plan

Each slice is one PR on `fix-1121-<name>` from an up-to-date `origin/main`, at most 600 production lines.

| # | Slice | Files | Estimate |
| --- | --- | --- | --- |
| 1 | **Agent-facing words.** `_PATH` and `PATH_DESCRIPTION` text, server instructions, new `PATH_NOT_ALLOWED` reasons `no_folder_shared` and `agent_access_off` (raised by `FilePolicy` when it has no roots); regenerate `tools.json`; MCPB manifest and release notes follow. | `mcp/catalogue.py`, `scripts/make_mcp_tools.py`, `mcp/sdk.py`, `mcp/paths.py`, `mcp/stdio.py`, `data/mcp/tools.json` (generated) | 80 |
| 2 | **Save agent access at once.** Per-change save on the page, dropped-folder check on load, caption text. | `ui/dialogs/preferences.py`, `docs/guide/preferences.md`, `docs/guide/mcp.md` | 150 |
| 3 | **Live reload.** `PolicySource`, `McpCore.policy` property, `HandleTable` on the source, log filter union, handle refusal after narrowing, live mode on the same source. | new `mcp/policy_source.py`, `mcp/core.py`, `mcp/handles.py`, `mcp/logs.py`, `mcp/stdio.py`, `app.py` | 350 |
| 4 | **Status files and `--mcp-status`.** Writer in the server, reader and pruning in `mcp_settings` (no MCP import, as the activity reader does), the option and its dispatch. | new `mcp/status.py`, `mcp/stdio.py`, `mcp_settings.py`, `app.py` | 300 |
| 5 | **Headless setup check.** `mcp_check.check()`: own `--mcp-status` run, read-only host config readers (JSON, `tomllib`), findings with fixed texts. | new `src/pdfeditor/mcp_check.py`, `mcp_config.py` | 400 |
| 6 | **Page status line and Check setup.** Status line with its timer, the button, the Job, the findings list. | `ui/dialogs/preferences.py`, `docs/guide/mcp.md`, `docs/guide/troubleshooting.md` | 350 |
| 7 | **Codex and ChatGPT desktop.** `codex` host, TOML emitter, `--mcp-config codex`, menu entries, CLI copy, per-host status texts, guide. | `mcp_config.py`, `ui/dialogs/preferences.py`, `docs/guide/mcp.md` | 300 |
| 8 | **Add to Claude Desktop.** Preview dialog, backup, entry-only merge, verify; off in the Store copy. | new `src/pdfeditor/host_config.py`, new `ui/dialogs/add_to_host.py`, `ui/dialogs/preferences.py`, `docs/guide/mcp.md` | 450 |

Order: 1, 2 and 7 are independent and can go first, in any order. 3 before 4 (the status file is
written after each reload). 4 before 5, 5 before 6. 8 last. Largest slice: 8, about 450 lines.

## 4. Tests and where they run

All are desktop pytest; the Agent access page and the MCP server are not in the web build. GUI tests use
the `gui` marker and `QT_QPA_PLATFORM=offscreen`; tests that start a subprocess or read Windows paths are
`desktop_only`. No Pyodide, Vitest or Playwright test is affected; `make_web_mcp_tools.py --check` still
runs in CI's `checks` job and must pass unchanged.

| Slice | Test | Where |
| --- | --- | --- |
| 1 | No field in `tools.json` or the catalogue contains "set by the host"; `PATH_NOT_ALLOWED` with no roots gives `no_folder_shared`, with access off `agent_access_off`; no path in the message or reason | `tests/mcp/test_catalogue.py`, `tests/mcp/test_paths.py`, `tests/mcp/test_errors.py` |
| 1 | `make_mcp_tools.py --check`, MCPB manifest and release-notes drift | CI `checks` |
| 2 | Add a folder, then Cancel: the file already holds it; a failed save shows the old message and keeps the file; an unreadable file is kept until the first change | `tests/ui/test_agent_access_preferences.py` (gui, offscreen) |
| 3 | Add, remove, switch off, malformed file, atomic replace during a call, overwrite flag change; a handle in a removed folder refuses with `folder_no_longer_shared`, `close_document` works; an adopted live handle is not refused; the log filter still scrubs a removed folder; command-line folders never reload | `tests/mcp/test_policy_source.py`, `tests/mcp/test_handles.py`, `tests/mcp/test_logs.py`, `tests/mcp/test_live_serve.py` |
| 3 | A stdio server started in Preferences mode picks up a folder added after start, with no restart | `tests/mcp/test_mcp_stdio_check.py` (subprocess, `desktop_only`) |
| 4 | The status file appears at start, changes after a reload, disappears at exit; a stale PID is pruned; the file holds no document name; `--mcp-status` prints the same object and exits 0 | `tests/mcp/test_status.py` (subprocess, `desktop_only`) |
| 5 | Fixture host files: matching entry, other copy's command, `--allow-dir` present, no entry, malformed JSON and TOML, missing file; a host file command is never executed (fake runner records calls) | `tests/unit/test_mcp_check.py` |
| 6 | Status line texts for 0, 1 and 2 servers and a stale stamp; Check setup runs off the GUI thread and shows findings; cancel | `tests/ui/test_agent_access_preferences.py` (gui, offscreen) |
| 7 | The Codex snippet parses with `tomllib` and round-trips a path with backslashes, spaces and non-ASCII; `--mcp-config codex` prints it; CLI lines quote a path with spaces | `tests/mcp/test_mcp_config.py` |
| 8 | Fixture config with other servers and unknown keys: only `elanero` changes, key order kept, backup written, invalid JSON refused with no write, nothing written without the Add click, button disabled when packaged | `tests/unit/test_host_config.py`, `tests/ui/test_add_to_host.py` (gui, offscreen) |

The round-trip rule does not apply: no slice edits a PDF.

By hand, recorded in this note before the issue closes (one run per host, Store and installer copies):
Claude Desktop, Claude Code, Codex CLI and, if §1.5 confirms it, the ChatGPT desktop app. Each run:
share a folder, have the agent open a PDF in it, remove the folder without restarting the host, see the
refusal, and see Check setup's findings.

## 5. Docs

- `docs/guide/mcp.md`: hosts (Codex, ChatGPT desktop app, command-line forms), "Changes apply at once",
  the status line and Check setup, a troubleshooting section keyed to each finding, the Store settings
  note, and the "Add to Claude Desktop" button (slices 2, 6, 7, 8).
- `docs/guide/preferences.md`: the Agent access page saves at once (slice 2).
- `docs/guide/troubleshooting.md`: "An agent says it cannot open files" points to Check setup (slice 6).

## 6. Risks

- **MSIX AppData behaviour is loosely documented.** Check setup makes a mismatch visible, but only the
  by-hand Store runs show whether it happens. If it does, a follow-up moves the Store copy's settings to
  a path both views share (**To confirm** which).
- **Live reload widens access without a restart.** The change comes from the user's own page, so that is
  intended; narrowing now applies at once, which is safer than today.
- **Saving at once changes Cancel's meaning on one page.** The caption says so; every other page is
  unchanged.
- **Reading host config files** could read a large or odd file: readers cap the size (1 MB), parse only
  JSON and TOML with the standard library, and keep only the `elanero` entry.
- **Codex on Windows** (environment forwarding, quoting, start timeout) is reported unreliable by users;
  the snippet forwards the needed variables and the by-hand run checks it.
- **Stale status files** after a crash: pruned by PID plus start time.
- **The ChatGPT desktop entry may be wrong on Windows** until checked by hand; it is removed in slice 7 if
  the check fails.

## 7. Questions for the owner

1. **Save the Agent access page at once, outside OK and Cancel?** Recommended: yes (§2.1).
2. **Live reload of the Preferences folders in a running server, including narrowing open handles?**
   Recommended: yes; command-line folders stay fixed (§2.2).
3. **May Check setup read host config files (read-only, on click)?** Recommended: yes; it is the only way
   to detect "the host starts another copy" (§2.4).
4. **Ship "Add to Claude Desktop" now, or only copy and paste?** Recommended: ship it as the last slice,
   installer and source copies only, with the preview and backup (§2.7).
5. **Offer the ChatGPT desktop app before the Windows check?** Recommended: no; the entry merges only
   after the by-hand check in slice 7.

## Owner decisions

The owner delegated these decisions to the design agent. Each is recorded with its reason.

- **D1. Fix both halves: behaviour and visibility.** Status alone would still need host restarts; reload
  alone would leave a copy mismatch invisible.
- **D2. Agent access saves at once.** Removes the missed-OK cause, which the code shows is possible, and
  fits live reload.
- **D3. Live reload on a `stat` per tool call, Preferences mode only.** Cheapest reliable trigger; the
  command line stays an explicit, fixed choice.
- **D4. Narrowing applies to open handles, except adopted live handles.** A user who removes a folder
  expects the agent to stop using it; the window's own share is governed by its click (D81).
- **D5. Status files plus `--mcp-status`, holding folder paths and fixed reasons only.** Folder paths are
  the user's own choices, already stored in the same per-user folder; nothing is sent to the agent.
- **D6. Check setup runs only this copy's own command and reads host files read-only.** Running a command
  taken from another program's file would execute whatever that file names.
- **D7. No folder list for the agent.** Fixed reasons tell it where to send the user without sending
  private names to the model.
- **D8. Codex via a fixed TOML emitter, no new dependency.** The snippet has one fixed shape; `tomllib`
  verifies it in tests.
- **D9. ChatGPT desktop app shares the Codex snippet; ChatGPT on the web is out of scope.** OpenAI documents
  the shared config; the web needs a network server.
- **D10. One optional host write, Claude Desktop only, not in the Store copy until confirmed, always with
  a preview and a backup, never without a click.** It follows the rule in §2.7 and avoids a write that
  might land where the host never reads it.
- **D11. Not a Phase M plan task.** Branches `fix-1121-<name>`; nothing is ticked in `docs/mcp/plan.md`
  or `PLAN.md`; each PR says `Part of #1121`, and the last one `Closes #1121` after the by-hand runs are
  recorded here.
