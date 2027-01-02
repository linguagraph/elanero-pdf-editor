# Phase M: Elanero MCP server (tools over MCP)

Tracking issue: [#877](https://github.com/linguagraph/elanero-pdf-editor/issues/877). One sub-issue per
stage: M0 [#878](https://github.com/linguagraph/elanero-pdf-editor/issues/878), M1
[#879](https://github.com/linguagraph/elanero-pdf-editor/issues/879), M2
[#880](https://github.com/linguagraph/elanero-pdf-editor/issues/880), M3
[#881](https://github.com/linguagraph/elanero-pdf-editor/issues/881), M4
[#882](https://github.com/linguagraph/elanero-pdf-editor/issues/882), M5
[#883](https://github.com/linguagraph/elanero-pdf-editor/issues/883), M6
[#884](https://github.com/linguagraph/elanero-pdf-editor/issues/884). Design notes go in
`docs/mcp/design/`; the first is [design/m0.md](design/m0.md), which holds the evidence, the
detailed design, the slice plan and the owner decisions this plan refers to.

This phase is **separate from `PLAN.md`**. Its tasks are ticked here and in their stage issue, never
in `PLAN.md`.

## Goal

Elanero becomes a local Model Context Protocol (MCP) server. An MCP host (Claude Desktop, Claude
Code, VS Code and others) starts `Elanero.exe` and reads, searches and edits PDFs through Elanero's
own engine, with the same safety rules as the app: every change is an undoable action, saves go
through temp, verify and atomic replace, forms and signatures are never silently flattened, and
redaction is checked for leaks. Elanero also serves **Agent Skills over MCP** (SEP-2640; deferred, see M2): Markdown
instructions, versioned with the server, that teach an agent to use these tools safely.

Documents stay on the user's machine. The server is a local process started by the host.

## Scope

In scope:

- A headless MCP core in `pdfeditor.mcp` over the actions layer (`pdfeditor.actions`), services and
  core: read tools, an allowlist of action tools, undo, redo, save and save-as, resources and long
  jobs with progress.
- Skills over MCP (`io.modelcontextprotocol/skills`), bundled in `src/pdfeditor/data/skills/`. _(Deferred: see M2.)_
- A stdio transport in the shipped executable, an MCPB bundle for Claude Desktop, and config
  snippets for other hosts.
- Desktop integration: Preferences, an activity log, and (after v1) a live mode that edits the
  document open in the window.
- WebMCP tools in the browser app, feature-detected (M5).

Out of scope (for now):

- Digital signing, the certificate store, and anything that touches a PIN or token. Signing tools are
  never exposed.
- Password-protected PDFs in v1, so passwords never pass through the model.
- Remote or multi-user hosting. **Owner decision of 2026-11-30: GitHub Pages hosts no MCP server and
  no skill copies. Pages only serves the web app, whose in-page WebMCP tools are stage M5.**
  Pages is static (GET only, no server code), so it cannot answer MCP's JSON-RPC POSTs, and a server
  hosted elsewhere would have to receive the user's PDFs.
- Streamable HTTP on localhost (needs its own design note if a host ever requires it).
- MCP Apps (`ui://` views), Sampling, Roots and Logging (the last three are deprecated in the
  2026-07-28 spec).
- Forms authoring (as in the rest of the project).

## Architecture

```
pdfeditor.ui | pdfeditor.webapi | pdfeditor.mcp     front ends, independent of each other
pdfeditor.actions                                     typed, undoable actions (REGISTRY)
pdfeditor.services                                    search, text, assembly, OCR, optimize, ...
pdfeditor.core                                        DocumentSession, safe save, ENGINE_LOCK, jobs
pdfeditor.engine                                      Protocols + MuPDF backend
pdfeditor.model                                       pure dataclasses (+ the shared type walk)
```

- `pdfeditor.mcp` is a third independent front end beside `ui` and `webapi` in the "Layered
  architecture" contract. It imports `actions`, `services`, `core`, `model` and `bundle`, and is
  added to the "no PyMuPDF" and "Qt-free" forbidden contracts. Nothing below it imports it. The
  `--mcp` switch is dispatched in `pdfeditor.app` (outside the layer contract) before Qt is
  imported. M4's live mode decides, in its own note, how `ui` talks to it.
- Elanero's logic (tool table, handlers, file policy, handles) is plain Python with no SDK import;
  a thin adapter binds it to the official `mcp` SDK. That keeps the in-house fallback cheap and lets
  build scripts and the web generator read the tool table without the SDK.
- Tool schemas are generated at development time into `src/pdfeditor/data/mcp/tools.json` by
  `scripts/make_mcp_tools.py` (with `--check` for drift), from the action arg dataclasses through a
  type walk shared with `scripts/make_web_types.py`. The exe reads the JSON through
  `bundle.data_path()`; M5 generates the web's WebMCP definitions from the same JSON.
- Stateless handles (SEP-2567): `open_document` returns an opaque `doc` handle that every other tool
  takes. Handles live in an in-process LRU.
- File access is limited to folders the user allows (`--allow-dir`, later Preferences). Writes create
  new files by default; overwriting is opt-in per folder.

## Workflow

AGENTS.md "Agent roles and the issue procedure" applies to every task:

1. An Opus 5.5 design note at `docs/mcp/design/<task-id>.md` when the task needs one beyond
   [design/m0.md](design/m0.md) (M4.3 and M5.1 do). The owner approves; the coordinator merges design
   PRs by hand, never with auto-merge.
2. Haiku 5.5 implements **one slice per PR, at most 1,800 production lines**, on branch
   `phase-m-<task-id>-<short-name>` (for example `phase-m-m1.2-handles`), from an up-to-date
   `origin/main` in its own worktree.
3. Sonnet 5.5 reviews with `gh pr review --comment`, using the checklist below; fixes go on the same
   branch and are re-reviewed.
4. Auto-merge only after the review, the owner's approval and green required checks (and a checked
   web-e2e run when M5 touches browser specs). Then tick the task here and in its stage issue.

## Tasks

Slices, line estimates and test locations for each task are in
[design/m0.md, "Slice plan"](design/m0.md#slice-plan-m1-to-m6).

### M0: Design, decisions and spikes (Opus 5.5) · [#878](https://github.com/linguagraph/elanero-pdf-editor/issues/878)

_Complete under its acceptance criteria (owner decision 2026-11-30, "M0 closure", in [design/m0.md](design/m0.md#owner-decisions)). The open spike checks are carried to M3.1 and M5.1._

- [x] M0.1 Plan file (this file) and the AGENTS.md line naming Phase M.
- [x] M0.2 Design note [design/m0.md](design/m0.md).
- [ ] M0.3 Spike: stdio from the frozen `console=False` exe (Haiku, after the design is approved; result recorded in the note). _(partial: PASS in both builds; 1,000 round trips, 1 MiB line, stdout-only JSON-RPC, Node spawn, orphan kill and cold start now run on both frozen builds in CI (#963, `scripts/mcp_stdio_check.py`; green on a28a354f); stderr separation and the by-hand frozen runs carried to M3.1)_
- [x] M0.4 Spike: `mcp` SDK footprint, conformance and Pyodide import (Haiku, after the design is approved; result recorded in the note). _(size, version and core conformance recorded; the Pyodide import check, carried to M5.1, recorded there as FAIL and accepted, m5.md E22)_
- [x] M0.5 Owner decisions recorded in the note (the six from the tracking issue, plus any the spikes raise).
- [x] M0.6 Slice plan for M1 to M6.

### M1: Headless MCP core · [#879](https://github.com/linguagraph/elanero-pdf-editor/issues/879) · depends on M0

_Design: [design/m1.md](design/m1.md) (merged in PR 890; 13 slices, decisions D1 to D36, cap 600 lines per PR at the time; the cap is now 1,800 lines, see AGENTS.md)._

- [x] M1.1 Package skeleton, `server/discover`, SDK dependency, import-linter contracts. _(PR #897)_
- [x] M1.2 Handles and file policy (`open_document`, `close_document`). _(merged in #903; known gap accepted by the owner, #929)_
- [x] M1.3 Read tools (shared type walk first; then text, search, render, metadata, outline; then annotations, forms, signatures, page objects, attachments). _(PR #907, #911; engine form-fields listing in #898)_
- [x] M1.4 Action tools from the allowlist (`tools.json` generator; then decoding, dispatch and error mapping). _(PR #891, #904, #906, #909)_
- [x] M1.5 Undo, redo, save and save-as, with the round-trip test.
- [x] M1.6 Resources (`elanero://doc/<handle>/page/<n>.png` and `.../text`).
- [x] M1.7 Redaction safety (leak report surfaced; save refused while a leak is unresolved).
- [x] M1.8 Long jobs with progress and cancellation (progress plumbing with OCR and optimize; then merge, split and extract-pages tools). _(M1.8a #918, M1.8b #927, M1.8c #928 merged)_

### M2: DEFERRED (owner decision 2026-11-30: no skills in v1; revisit when a released mcp SDK includes the skills module) · Agent Skills over MCP (SEP-2640) · [#880](https://github.com/linguagraph/elanero-pdf-editor/issues/880) · depends on M1.1

_Out of the active plan. The tasks below are kept as the design on record; none is planned for v1._

- [ ] M2.1 Filesystem-backed skills provider over `data/skills/`.
- [ ] M2.2 Catalogue content: `pdf-basics`, `redaction`, `page-assembly`, `review-and-comments`, `forms-and-signatures-safety`, `search-ocr-export`.
- [ ] M2.3 Conformance and integrity tests (digests, sizes, frontmatter, limits, `sep-2640.yaml`).
- [ ] M2.4 Frozen-exe check (spec collects `data/skills/**`; `--self-test` lists skills and checks a digest).
- [ ] M2.5 (stretch) The same skills as a local Claude Code plugin folder, shipped with the desktop install only.

### M3: Transports, packaging and install · [#881](https://github.com/linguagraph/elanero-pdf-editor/issues/881) · depends on M1 and the M0.3/M0.4 results

- [x] M3.1 stdio transport (`Elanero.exe --mcp`, or the console launcher if M0.3 requires it). Carries the open M0.3 checks (M0 closure, 2026-11-30). _(frozen checks automated in CI build job, run 48852768261; all six by-hand sub-checks passed on both frozen builds, see [m3-frozen-checks.md](m3-frozen-checks.md))_
- [x] M3.2 Self-test of the server in the frozen exe; size budget held.
- [x] M3.3 MCPB bundle for Claude Desktop, from the same build. _(PR #967)_
- [x] M3.4 Config snippets (`--mcp-config claude-desktop|claude-code|vscode`). _(PR #973)_
- [ ] M3.5 (optional) MCP Registry `server.json`. _(not pursued: owner decision, "M3.5 won't be done"; the draft stays in docs/mcp/registry/server.json and nothing is published)_
- [x] M3.6 Store (MSIX) and installer builds checked; limits recorded in the guide. _(CI run 52985297881 on PR #1103, `build` job: `--quick` on the installed one-file copy and on the installed MSIX package both passed, 70 tools; the local Store registration was not run here, because the owner's own package uses the same alias; see [m3-frozen-checks.md](m3-frozen-checks.md))_

### M4: Desktop integration · [#882](https://github.com/linguagraph/elanero-pdf-editor/issues/882) · depends on M3

- [x] M4.1 Preferences, "Agent access (MCP)" (off by default; folders, overwrite, copy config). _(M4.1a #965, M4.1b PR #986)_
- [x] M4.2 Activity log (tool, file name, result code, time; no document text). _(M4.2a #969, M4.2b PR #989)_
- [x] M4.3 Live document mode (design note first). _(M4.3a #972 pipe, M4.3b #984 and #991 app-side host, M4.3c #998 relay, M4.3d1 #1016 live serve, M4.3d2 #1023 live window)_
- [x] M4.4 Confirmation for destructive calls in live mode. _(M4.4a app-side tickets #1033; M4.4b agent side and window dialog #1038; M4.4c live save and file replacement, this PR, per D100 (design/m4.md, #1034))_

### M5: Web, WebMCP tools in the browser app · [#883](https://github.com/linguagraph/elanero-pdf-editor/issues/883) · depends on M1 only

- [x] M5.1 Design note `docs/mcp/design/m5.md`. Records the Pyodide import check of the `mcp` SDK carried from M0.4 (not a gate). _(FAIL recorded in m5.md section 11, accepted as the result, m5.md E22, 2026-12-13)_
- [x] M5.2 WebMCP tools in the web app (feature-detected; definitions generated from `tools.json`). _(M5.2a #958, M5.2b #964, M5.2c #968, M5.2d #971 with the gate workflow #974 merged; M5.2e origin-trial token pending the owner's token)_
- [x] M5.3 Install section in the user guide. _(PR #970)_

### M6: Quality, security review, guide and release · [#884](https://github.com/linguagraph/elanero-pdf-editor/issues/884) · depends on M3 to M5 (M2 deferred)

- [x] M6.1 Security review `docs/mcp/security-review.md`. _(review merged in #1007; its four findings are fixed: #1003 in #1021, #1004 in #1022, #1006 in #1020, #1005 in #1030; the fix design is docs/mcp/design/security-fixes.md, #1018)_
- [x] M6.2 Adversarial fixtures. _(#997: fixtures, the 1,024-character field cap with the `truncated` signal, and cut-form name resolution; the per-call budget is merged in #1015, see "M6 follow-ups")_
- [x] M6.3 Conformance suite in CI (nightly and release). _(suite and workflow merged in #992; v1 core scenarios only, `sep-2640.yaml` deferred, see M2. Nightly runs on main succeeded (run 51585337174, 2026-12-24; run 51783544104, 2026-12-25). Release run: MCP conformance for the v0.5.0 tag, run 53294752013, success.)_
- [x] M6.4 Performance budget (cold start, `render_page` and `get_text` latency). _(budgets M1 to M3 merged in #999 (M6.4a), decided in [design/m6.4.md](design/m6.4.md) (#993); the Linux run on main passes: CI run 52995510633 (main, dispatched 2026-12-31; test-linux success, all other required jobs success or in progress at the time of writing; the earlier citation 51765450555 no longer resolves)_
- [ ] M6.5 User guide checked end to end, with troubleshooting. _(partial: guide fixes and troubleshooting entries in the M6.5 docs PR (design/issue-884-m6.md section 2, part 1); the by-hand run (design/m6.5.md section 2, owner, Windows 11 on a local build) is not done, so section 9 "Run record" is empty)_
- [x] M6.6 Release. _(v0.5.0 published, not a draft, with Elanero.exe, pdfeditor-0.5.0-setup.exe and Elanero-0.5.0-x64.mcpb; release run 53294752061 all jobs success, including microsoft-store; version PR #1115, release-notes PR #1108)_

M6 follow-ups (recorded, not planned as slices yet):

- The frozen-exe `--walkthrough` stdio scenario (m6.5.md slice 2b) is not built. Decided in the M6.6 design (`design/issue-884-m6.md`, Q2): the CI build job lacks pypdfium2, and the same path is covered by `tests/mcp/test_redaction.py`, `tests/mcp/test_adversarial.py` and by hand on the frozen bundle (m6.5.md step 8 and 3c.6).
- Web tool descriptions say a cut string is named in `truncated` (`get_metadata`, `get_outline`, `get_page_info`, `list_attachments`, and the list tools), but the web handler in `web/app/src/webmcp/readTools.ts` sends `truncated` only for document text, annotations, marks and page objects (#997).
- MuPDF's outline loader recurses in C, so a file with about 15,000 outline levels can still stack-overflow in `open_document` (#997). Fixed in #1014: an outline deeper than 1,000 levels is refused before MuPDF loads it (`OPEN_FAILED`, reason `outline_too_deep`).
- A per-call size budget for list results was merged in #1015 (50,000 characters per call, with a `nextCursor` only signal). The web port is merged in #1019 (budget) and #1029 (string cut at 1,024 characters and the thread reply cap).
- Follow-ups from the security design, filed as issues: #1025 (finish the per-page lock windows, from #1003), #1026 (cap characters one page may produce, from #1004), #1027 (check the web pages.insert_image pixel cap, from #1005).

## Decisions

The owner approved the plan in the tracking issue on 2026-11-30. The decisions, with their reasons,
are recorded under "Owner decisions" in [design/m0.md](design/m0.md#owner-decisions). In short:

1. Separate plan file and Phase M naming: `docs/mcp/plan.md`, branches `phase-m-<task-id>-<short-name>`.
2. The official `mcp` SDK, pinned to a minor range: **confirmed (2.3.x) 2026-11-30**, after M0.4.
   The in-house stdio JSON-RPC fallback is not needed.
3. stdio from `Elanero.exe --mcp`. **Confirmed by M0.3 (PASS in both builds)**; the remaining checks
   run in M3.1, and only if one fails there: a console launcher `elanero-mcp.exe` in the folder (onedir)
   build (M3.1b).
4. v1 is a separate headless process that works on files; live mode is M4.3.
5. Save-as to a new path in an allowed folder by default; overwriting is opt-in per folder;
   destructive tools carry `destructiveHint: true`.
6. WebMCP ships in the public web app, feature-detected, with no visible UI until Chrome ships it.
7. GitHub Pages hosts no MCP server and no skill copies; M5 depends on M1 only (owner, 2026-11-30).
8. Agent Skills over MCP (SEP-2640) are deferred for v1 (owner decision 2026-11-30): no skills module, no `skills/*` methods, no skills capability. Revisit when a released mcp SDK includes the skills module. The SDK pin (decision 2) stays; skills are no longer a reason for it.

## Review checklist (Sonnet 5.5)

Every Phase M implementation PR is checked against this list, in addition to AGENTS.md:

- [ ] The slice matches its contract in [design/m0.md](design/m0.md) and stays within 1,800 production lines.
- [ ] `pdfeditor.mcp` imports no `ui`, `webapi`, PyMuPDF or Qt; `lint-imports` passes with the contracts unchanged except as the slice says.
- [ ] Every engine call holds `session.lock`; every mutation goes through an action or Command; no PyMuPDF object leaves the engine.
- [ ] No path is opened or written without the file policy (`mcp/paths.py`); no new way to widen the allowed folders exists in any tool.
- [ ] No signing, certificate, security (`security.set`/`security.remove`) or password input is reachable; password fields are fixed to `None`.
- [ ] Every tool has its annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint: false`) from the allowlist, and `tools.json` is regenerated (`--check` clean).
- [ ] Errors use the codes in the note's error table; no stack traces, paths or document text in error messages.
- [ ] Document-derived text (page text, annotation contents, outline titles, metadata, file names inside the PDF) is returned only in fields marked as document content.
- [ ] Output caps hold (characters, hits, pixels, pages per call) and are tested.
- [ ] Nothing writes to the protocol stream except the transport; logs go to stderr or the log file.
- [ ] Editing tools have a round-trip test (edit, save, reopen, assert; pikepdf opens it, pypdfium2 renders it); redaction has a leak test.
- [ ] The tests fail on main (they test the change), and the PR names the checks it did not run (Pyodide, Playwright, exe build).
- [ ] A new runtime dependency works frozen (hidden imports, data files, `DEV_EXCLUDES`), is recorded in `pyproject.toml`, and its licence is AGPL-compatible and in the notices.
- [ ] User-facing changes update `docs/guide/`; the task is ticked here and in its stage issue, not in `PLAN.md`.
