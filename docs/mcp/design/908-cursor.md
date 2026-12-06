# #908 (part): cursor test gaps, the pixel check test, and binding cursors to their arguments

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#908](https://github.com/linguagraph/elanero-pdf-editor/issues/908) (follow-ups from the M1
reviews; part of #879). This note covers two checkboxes of #908, both from PR #907:

- **C. Test gaps.** (C1) No test of a cursor used on a second handle of the same tool. (C2) No test
  that the pixel check in `render_page` runs before drawing.
- **D. Cursors are not bound to `query` or `pages`.** Decide whether to bind them, and record it.

The first two checkboxes of #908 are done ([908.md](908.md), merged in #941). The PR #903 and #904
follow-ups are not in this note. Parent design: [m1.md](m1.md) (section 2.9, D7, D23).

## 1. Verified status (origin/main at `0de790cf`)

Both items are **still open** on main.

| Item | Evidence | Finding |
|---|---|---|
| C1 | `src/pdfeditor/mcp/cursor.py:43-44`: `decode` refuses `name != tool or doc != handle` with `INVALID_ARGS` reason `cursor`. | The handle check exists. |
| C1 | `tests/mcp/test_read_tools.py:125-146` `test_a_forged_or_foreign_cursor_is_invalid_args`: a flipped byte, a `get_text` cursor given to `search`, and garbage. `tests/mcp/test_read_lists.py:243-260`: a cursor from another list tool. `tests/mcp/test_read_tools.py:149-161`: a stale cursor. | No test passes a cursor to the **same tool on another handle**. Deleting `or doc != handle` at `cursor.py:43` fails no test. Open. |
| C1 | `src/pdfeditor/mcp/handles.py:60-61` and `tests/mcp/test_handles.py:91`: opening the same file twice keeps one handle; `handles.py:86` a new handle is `doc_` plus 16 random bytes. | A second handle on the same content needs either a second copy of the file at another path, or a close and reopen. |
| C2 | `src/pdfeditor/mcp/read_tools.py:196-202`: under the lock, `page.rect`, then the cap test `round(w*scale) * round(h*scale) > MAX_RENDER_PIXELS` raises `RENDER_TOO_LARGE`, then `page.render(...)`. | The order is right on main. |
| C2 | `tests/mcp/test_read_tools.py:235-258` (`capped` at 150 dpi on `big_page`), `tests/mcp/test_resources.py:121-132` (resource path, cap patched to 1000). Both assert only the error code. `tests/mcp/test_read_tools.py:323-340` proves the **dpi** check runs before any engine call, not the pixel check. | Moving the cap test after `page.render(...)` would still raise `RENDER_TOO_LARGE` and pass every test. Nothing proves no pixel is drawn. Open. (`export_page_images` already has a "before any write" test, `tests/mcp/test_export_tools.py:364-383`; it is not in #908's scope.) |
| D | `src/pdfeditor/mcp/cursor.py:25-31`: the signed body is `{"t": tool, "h": handle, "v": version, "p": {i, o}}`. `read_tools.py:55-77` `_position` and `_next`; `list_tools.py:45, 57, 64, 67` reuse them. | Nothing in a cursor records the other arguments of the call that issued it. |
| D | `src/pdfeditor/mcp/catalogue.py:68-73`: the cursor schema says "The nextCursor of the previous call, **with the same other arguments**." | The contract already asks for the same arguments; the server does not check it. |
| D | `read_tools.py:152-173` (search: `i` counts into the page list, `o` counts hits on that page for this query); `:121-133` (get_text: `o` counts characters); `list_tools.py:45-55` (`o` counts rows). | A cursor replayed with another `query`, `case_sensitive`, `whole_word` or `pages` resumes at a position that belongs to another list. The result is silently wrong: hits skipped or repeated, pages skipped. It cannot read another document or anything the client could not read anyway, which is why #908 calls it harmless. Open. |
| D | `src/pdfeditor/mcp/cursor.py:22` `_KEY = secrets.token_bytes(32)` per process; module docstring: "cursors do not outlive the server process". | Every cursor dies with the process, so a change of cursor format breaks no stored cursor and needs no version field or migration. |
| D | `src/pdfeditor/mcp/core.py:267` `_validate` checks the schema but does not fill defaults (no `default` handling in `core.py`); handlers read defaults themselves (`read_tools.py:145`, `:184`). | `{"query": "x"}` and `{"query": "x", "whole_word": false}` reach the handler as different mappings for the same call. A binding must treat them as equal. |
| D | `src/pdfeditor/mcp/resources.py:98, 115` uses `cursor.encode/decode` with handle `""` and version `0` for the resource listing. `save.py:119-120` uses `sign/verify`, not `encode/decode`. | The binding must keep a default that leaves the resource listing as it is. `sign`/`verify` are not touched. |

## 2. Design

### 2.1 C1: a cursor on a second handle of the same tool

Test only. The test must fail when `or doc != handle` is removed from `cursor.py:43`, so the second
handle must hold the **same content** at the **same undo version**: with a smaller second document the
cursor's `i` would exceed the page list and `_position` (`read_tools.py:70-71`) would refuse it with
the same `INVALID_ARGS` reason `cursor`, so the test would pass without the handle check.

- Copy `many_pages` to two paths in the allowed folder (`a.pdf`, `b.pdf`); open both (two handles,
  both at version 0).
- For `get_text` and for `search` (`query: "needle"`): take `nextCursor` from handle A, call the same
  tool on handle B with it. Each is `{"code": "INVALID_ARGS", "reason": "cursor", "retryable": false}`.
- A control call: the same cursor on handle A still resumes (proves the cursor itself is valid, so the
  refusal on B is the handle check).
- Second case, same file: open `a.pdf`, take a cursor, `close_document`, open `a.pdf` again (a new
  random handle, `handles.py:86`), call with the old cursor on the new handle: `INVALID_ARGS` reason
  `cursor`.

### 2.2 C2: the pixel check runs before drawing

Test only. Call `read_tools.render_page` directly, as the dpi test does (`test_read_tools.py:330-340`),
with a fake entry:

- `session.lock` is a `threading.RLock()`, `session.page_count` is 1, `session.document.page(0)`
  returns a fake page whose `rect` is `Rect(0, 0, 3000, 3000)` (4000 by 4000 pixels at 96 dpi, over
  the 4,000,000 cap) and whose `render` raises `AssertionError("drawn before the pixel check")`.
- Assert `ToolError` with code `RENDER_TOO_LARGE`. Fails if the cap test moves after `render`.
- Boundary case, same fake: `monkeypatch` `MAX_RENDER_PIXELS` to exactly `round(w*s) * round(h*s)`
  for a small rect; `render` is a spy returning a 1 by 1 RGB result (`width=1, height=1,
  samples=b"\0\0\0", stride=3`). Assert one render call and a PNG in the outcome (the cap is
  "greater than", not "greater or equal").

The resource path (`resources.py:129`) calls the same handler, so it is covered by this test; no
separate resource test is added.

### 2.3 D: bind each cursor to the arguments of the call that issued it

**Decision: yes, bind** (decision 908-7). The cursor carries a digest of the call's other arguments,
and a cursor replayed with different arguments is `INVALID_ARGS` reason `cursor`.

Why bind, weighed against the format change:

- **The format change costs nothing here.** Cursors are signed with a per-process key and die with the
  process (`cursor.py:22`). No cursor is stored anywhere that outlives a restart, so there is no old
  format to accept and no migration. A client sees an opaque string either way.
- **It turns a silent wrong answer into a clear error.** Today a model that edits its query, or narrows
  `pages`, while echoing `nextCursor` gets plausible results with hits skipped or repeated. A model
  cannot notice that. With binding it gets `INVALID_ARGS` reason `cursor`, which tells it to start
  without a cursor.
- **It enforces a contract the schema already states** (`catalogue.py:72`, "with the same other
  arguments"). No schema text or `tools.json` change is needed.
- **It complements the stale-cursor rule, it does not replace it.** The version stamp says "the
  document is the same"; the binding says "the question is the same". A cursor is valid only when both
  hold. Neither weakens the other.
- **Cost:** about 45 more characters per cursor (well under `maxLength: 4096`), one SHA-256 over at
  most a few kilobytes of arguments (`query` at most 500 characters, `pages` at most 200 items).

Rejected alternative: leave cursors unbound and document it. That keeps a silent wrong-result path in a
tool a model drives without supervision, to save about 40 production lines.

The binding:

1. **What is bound.** Every argument of the call except `cursor` itself, with the tool schema's
   `default` values filled in for absent properties (`ctx.tool.input_schema["properties"][name]
   ["default"]`). `doc` is included too; it is already in `h`, so this changes nothing, and including
   everything avoids a per-tool list that could drift when a tool gains an argument. Filling defaults
   makes `{"query": "x"}` and `{"query": "x", "whole_word": false}` the same call. `pages` is bound
   as given: `[0, 1]` and `[1, 0]` are different walks (the order is the read order, `catalogue.py:66`),
   and an absent `pages` differs from an explicit full list. That is stricter than needed and harmless.
2. **The digest.** `scope = sha256(json.dumps(normalised, sort_keys=True, separators=(",", ":"),
   ensure_ascii=False).encode()).hexdigest()[:32]` (128 bits). The cursor's MAC already stops forgery;
   the digest only has to tell two honest argument sets apart, and a digest keeps a 500-character query
   or a 200-page list out of the cursor.
3. **Where it lives.** `cursor.encode(tool, handle, version, *, scope="", **position)` adds `"s":
   scope` to the signed body; `cursor.decode(token, tool, handle, version, *, scope="")` refuses a
   body whose `"s"` differs. The default `""` keeps `resources.py` unchanged (its listing takes no
   arguments). `_fields` checks `"s"` is a string.
4. **Order of checks in `decode`.** MAC, then shape, then tool and handle, then scope, then version. A
   cursor that is both for other arguments and from an older version is `INVALID_ARGS`, not
   `STALE_CURSOR`: retrying it as is cannot succeed, and the client's mistake is the arguments.
5. **The error.** `INVALID_ARGS` with reason `cursor`, as for a cursor from another tool or handle
   (m1.md 2.3, error table line 196). No new code, reason or message (decision 908-8).
6. **Call sites.** A helper `_scope(ctx)` in `read_tools.py` computes the digest. `_position` already
   takes `ctx` and passes `scope=_scope(ctx)` to `decode`. `_next` gains a `scope` keyword; the six
   call sites (`read_tools.py:113, 136, 176, 263`, `list_tools.py:57, 67`) have `ctx` in reach and
   pass it. `search` computes the scope once, next to its `version`.
7. **Docs.** The implementation PR updates m1.md section 2.9 (the cursor paragraph at `m1.md:417-419`)
   to name the `"s"` field and the rule. No user guide page changes: the desktop app has no MCP UI, and
   the tool contract text is unchanged.

What does not change: the cursor's other fields, the `STALE_CURSOR` rule, `sign`/`verify`, the resource
listing cursor, the schemas and `tools.json`, `errors.py`.

## 3. Slice plan

Two slices, two implementation PRs, both from `origin/main`. Slice 908c has no production code, so it
can merge first and guard the handle check before 908d touches `cursor.py`.

| Slice | Branch | Files | Production lines (added or changed) |
|---|---|---|---|
| 908c: tests for C1 and C2 | `phase-m-908c-cursor-pixel-tests` | `tests/mcp/test_read_tools.py` only | 0 (tests about 90) |
| 908d: bind cursors to their arguments | `phase-m-908d-cursor-scope` | `src/pdfeditor/mcp/cursor.py`, `read_tools.py`, `list_tools.py`; `docs/mcp/design/m1.md` (2.9 text); tests | about 35 to 45 (`cursor.py` about 12, `_scope` helper about 12, call sites about 15) |

Both are far under the 400-line cap. PLAN.md has no item for #908; each PR body says `Part of #908`,
and after 908c merges the coordinator ticks the "Test gaps" box, after 908d the "Cursors are not
bound" box.

## 4. Tests and where they run

All desktop pytest under `tests/mcp/` (`uv run pytest tests/mcp`, then the full suite with
`QT_QPA_PLATFORM=offscreen`). `pdfeditor/mcp/` is excluded from the web package and the MCP test
modules are `desktop_only`, so nothing runs under Pyodide or Playwright.

Slice 908c, in `tests/mcp/test_read_tools.py`:

1. `test_a_cursor_from_another_handle_of_the_same_tool_is_invalid_args` (2.1, two copies of
   `many_pages`, `get_text` and `search`, with the control call on handle A). Mutation check in review:
   delete `or doc != handle` at `cursor.py:43` locally; the test must fail.
2. `test_a_cursor_from_before_a_close_and_reopen_is_invalid_args` (2.1, same file, new handle).
3. `test_render_page_refuses_an_oversized_page_before_drawing` (2.2, fake page whose `render` fails the
   test). Mutation check: move the cap test after `page.render(...)`; the test must fail.
4. `test_render_page_draws_a_page_exactly_at_the_pixel_cap` (2.2 boundary).

Slice 908d, in `tests/mcp/test_read_tools.py`, `tests/mcp/test_read_lists.py` and a small
`cursor`-level test:

5. `search`: a cursor from `query: "needle"` replayed with `query: "needles"`, with
   `case_sensitive: true`, with `whole_word: true`, and with `pages: [0, 1]` is `INVALID_ARGS` reason
   `cursor` each time. Fails on main (main resumes and returns hits).
6. `search`: a cursor from `{"query": "needle"}` replayed with `{"query": "needle",
   "case_sensitive": false, "whole_word": false}` resumes, and the full walk still has 25 by 60 hits
   with no gap or repeat (defaults are filled before the digest).
7. `get_text` with another `pages` list, `list_annotations` with another `pages` list, and
   `list_page_objects` with another `page`: `INVALID_ARGS` reason `cursor`.
8. Order: a cursor replayed with other arguments after an edit is `INVALID_ARGS`, not `STALE_CURSOR`;
   the same arguments after an edit stay `STALE_CURSOR` (the existing test at
   `test_read_tools.py:149` keeps passing).
9. `cursor.decode` with a different `scope` is `INVALID_ARGS` reason `cursor`; a body whose `"s"` is
   not a string (signed in the test with the module key) is `INVALID_ARGS`.
10. Regression, unchanged and passing: the paging walks (`test_read_tools.py:81`, `:196`,
    `test_read_lists.py:217`), the foreign-cursor tests, the `test_lock.py` search tests, and the
    resource listing cursor (`test_resources.py:77`).

Checks for each PR: `ruff check`, `ruff format --check .`, `lint-imports`, `mypy` (also `--platform
linux`), `pytest tests/mcp`, then the full offscreen suite.

## 5. Risks

- **A client that varies arguments between pages now gets an error.** That client was already outside
  the stated contract (`catalogue.py:72`) and was getting wrong results; it now restarts without a
  cursor. Hosts that echo the arguments, which the existing paging tests do, see no change.
- **Defaults drift.** If a handler's own default (`read_tools.py:145`) ever differs from the schema's
  `default`, the digest follows the schema. That is the right side: the schema is what a client sees.
  The existing drift test for `render_page` dpi (`test_read_tools.py:343`) is the model if the owner
  wants one for `search`; not proposed here.
- **Floats and key order in the digest.** `json.dumps(sort_keys=True)` fixes key order. Schemas allow
  only integers, booleans, strings and integer arrays for the bound arguments, so there is no float
  formatting question.
- **Test 1 depends on equal content.** If `many_pages` changes so that one `get_text` call reads every
  page, there is no `nextCursor`; the test asserts `nextCursor` is present first, so it fails loudly
  instead of passing without checking anything.
- **Fake-page test brittleness (test 3, 4).** It relies on `render_page` reading `session.lock`,
  `session.page_count`, `session.document.page(i).rect` and `.render`. If the handler changes shape the
  fake fails with `AttributeError`, not a silent pass.

## 6. Owner decisions

Made by the Opus design agent on the owner's behalf, as AGENTS.md asks; each can be overturned in the
review of this PR.

- **908-7. Bind cursors to the call's other arguments.** Reason: cursors are per-process, so the format
  change has no compatibility cost; binding turns a silent wrong result into a clear, documented error;
  the schema already promises "the same other arguments"; and it adds about 40 production lines. The
  version stamp still guards document changes, so stale-cursor safety is kept and extended, not traded.
- **908-8. A mismatch is `INVALID_ARGS` reason `cursor`, checked before the version.** Reason: it is
  the same class of mistake as a cursor for another tool or handle, it needs no new code, and retrying
  the same call cannot succeed, so `STALE_CURSOR` (retryable) would mislead.
- **908-9. Bind every argument except `cursor`, with schema defaults filled; store a 128-bit digest.**
  Reason: a per-tool list of bound arguments would drift as tools change; filling defaults avoids
  refusing equivalent calls; a digest keeps cursors short whatever the query or page list.
- **908-10. Two slices: tests first (908c), binding second (908d).** Reason: 908c is test-only and
  guards the handle check before 908d edits `cursor.py`; each PR stays small to review.
- **908-11. `export_page_images` and the resource test are not widened in 908c.** Reason: #908 names
  `render_page`; the export tool already has its own before-any-write test, and the resource path calls
  the same handler.

## 7. Questions for the owner

- **Q1. Bind cursors to their arguments (908-7), or leave them unbound and only document it?**
  Recommended: bind. No stored cursor exists to break, and it removes a silent wrong-result path.
- **Q2. One PR for both slices, or two?** Recommended: two (908-10). If you prefer one approval, the
  combined PR is still about 45 production lines and can be done as one.
- **Q3. Should an absent `pages` and an explicit list of every page count as the same call?**
  Recommended: no. They are rarely mixed, treating them as equal needs the page count in the digest,
  and the strict rule only produces a clear `INVALID_ARGS`.
- **Q4. Add a drift test tying the `search` handler's defaults to the schema's `default` values?**
  Recommended: not in 908d. The digest follows the schema, so a drift would only make the handler
  disagree with the schema, which is its own bug; record it on #908 if wanted.
