# Issue #1119: the Agent access page's buttons are cut off

**Status: proposed, for owner approval; no production code in this change.**

Issue: [#1119](https://github.com/linguagraph/elanero-pdf-editor/issues/1119). "Agent access preferences
page has unreadable buttons. The three buttons at the bottom of the page are with cutout text and too
squished one to another." The page is the M4.1b Preferences page designed in [m4.md](m4.md), so this note
sits with the other Agent access notes in `docs/mcp/design/` (as `issue-1025.md` to `issue-1027.md` do).
It is a bug, not a Phase M task, so the implementation branch is `fix-1119-agent-buttons` and nothing is
ticked in `docs/mcp/plan.md` or `PLAN.md`.

Verified on `origin/main` at ff62321c (2027-01-02). Production line counts exclude tests, as AGENTS.md
says.

## 1. Verified status

### 1.1 The code

- `src/pdfeditor/ui/dialogs/preferences.py:357-373`: `copy_button` ("Copy configuration for…", with a
  host menu), `guide_button` ("Agent access guide") and `activity_button` ("Activity log…") go into one
  `QHBoxLayout` `row`, with a trailing `addStretch()`.
- `preferences.py:374-391`: that row, the copy status caption and the one-file caption go into
  `copy_column`, added with `add_row(form, "", copy_column, "Paste the copied configuration…")`. So the
  help text under the row is about the copy button only, while the guide and the activity log share its
  row.
- `preferences.py:339-342`: the Add… and Remove folder buttons sit in a row built the same way.
- `src/pdfeditor/ui/style/qss.py:79-83`: the app style sheet gives every `QPushButton`
  `min-width: 56px`. A style sheet `min-width` sets the widget's `minimumWidth()` (about 90 px with the
  padding), and Qt's layouts use an explicit `minimumWidth()` in place of `minimumSizeHint()`. So a
  layout may shrink a button to about 90 px, below the width its text needs.
- `preferences.py:590-594`: the same bug was fixed once, for the PDF-file buttons on the General page:
  `button.ensurePolished(); button.setMinimumWidth(button.sizeHint().width())`, with the comment "The
  style sheet's min-width would otherwise let the layout clip the text", then `_fit_width()`.
- `preferences.py:597-617`: `_fit_width` brings the layouts from `association_row` (General page only) up
  to the dialog up to date and widens the dialog to its `minimumSizeHint()`. It runs from
  `_sync_association` and from `showEvent` (`:619-621`). Nothing does this for the Agent access page's
  buttons, so that page's minimum width is computed with each button at about 90 px.
- `src/pdfeditor/ui/dialogs/base.py:53-63` (`form_layout`): `AllNonFixedFieldsGrow`, `DontWrapRows`;
  `base.py:66-83` (`add_row`): `form.addRow(label, field)` plus a caption row for the help text.
- Tests: `tests/ui/test_agent_access_preferences.py` (markers `gui`, `desktop_only`) covers the page's
  behaviour but not its layout. `tests/ui/test_dialog_base.py:425-460` has the layout check for the
  General page's buttons (`b.width() >= b.sizeHint().width()`, no overlap).
- The web app has no Agent access page (no match for "Activity log" or "Agent access guide" in
  `web/app/src`), so the bug is desktop-only.

### 1.2 Reproduced

Throwaway scripts in the session scratchpad (not in the repo) built `PreferencesDialog` with the app
style sheet, showed the Agent access page and measured the buttons.

**Real Windows metrics** (platform `windows`, `WA_DontShowOnScreen`, Segoe UI Variable Text 9 pt, light
theme via `theme_manager().apply(Theme.LIGHT)`): the dialog opens at 675 px, its minimum. The Agent
access page's own minimum width is 323 px while the General page's is 457 px, so the General page sets
the dialog width and the three-button row gets less than it needs:

| Button | width | sizeHint |
| --- | --- | --- |
| Copy configuration for… | 172 | 175 |
| Agent access guide | 132 | 136 |
| Activity log… | 100 | 103 |

All three are cut by 3 to 4 px; the trailing stretch is at zero, so the buttons sit at the default
spacing with no slack, and the text touches the borders (grab checked by eye). The issue's screenshot is
873 px wide, which matches this at 125 % to 150 % display scaling. Add… (90/90) and Remove are not cut in
English.

**Offscreen** (`QT_QPA_PLATFORM=offscreen`, font "Sans Serif"): the offscreen font is much wider, so the
General page pushes the dialog to 1142 px and the buttons happen to fit (322/322, 250/250, 190/190). A
test that only looks at the dialog as opened would therefore pass on main under CI. Laying the Agent
access page out at its *own* minimum width (504 px) cuts the three buttons to 189/322, 117/250 and
90/190. With the buttons' minimum widths set from their `sizeHint()` (the fix below, simulated in the
script), the page's minimum becomes 870 px and no button is cut. That is the test in section 4.

## 2. Design

### 2.1 The fix

1. **Give the guide and the activity log their own row.** The copy row keeps the copy button, its
   status caption, the one-file caption and the "Paste the copied configuration…" help text. A new
   `add_row(form, "", links_row)` after it holds `guide_button` and `activity_button` and a trailing
   stretch. The help text then sits under the button it describes, and the widest row needs about
   245 px instead of about 420 px in English, so the dialog keeps its current width on Windows. The
   widgets are created in the same order, so the tab order (copy, guide, activity) does not change.
2. **Stop the style sheet's `min-width` from letting the layout cut the text**, the same way the General
   page's buttons do. Move the loop at `preferences.py:590-593` into a small helper (for example
   `_fit_button_text(buttons)`: `ensurePolished()`, then `setMinimumWidth(sizeHint().width())`) and keep
   the list of buttons it covers on the dialog: the two PDF-file buttons plus `copy_button`,
   `guide_button`, `activity_button`, `add_folder_button` and `remove_folder_button`. `_fit_width` calls
   the helper first, so the widths are measured again at `showEvent`, after the style sheet has polished
   the buttons, and then brings the layouts up to date from each covered button (not only from
   `association_row`) before widening the dialog to `minimumSizeHint()`. With a long translation the
   dialog grows instead of cutting a button.

No user-facing string changes. No behaviour changes: the same buttons do the same things, and
`_set_agent_enabled` still greys only the folders and the copy button.

### 2.2 Alternatives rejected

- **Minimum widths only, one row.** Fixes the clipping, but the dialog grows by about 100 px on English
  Windows for every page, and the help text still reads as if it described all three buttons.
- **Two rows only, no minimum widths.** Fixes English today, but a translation about 35 % longer (the
  pseudo-translation used by `test_a11y_u10.py`) or a larger font cuts the buttons again.
- **Drop `min-width` from the app style sheet for `QPushButton`.** Fixes every dialog at once, but changes
  the look of every short button (OK, Add…) in the app and needs its own review of all dialogs. Out of
  scope for this issue; see question Q1.
- **A flow layout that wraps buttons.** Qt has no stock one; a custom layout class is more code and more
  risk than the two fixed rows this page needs.
- **Setting `min-width: 0` on these buttons by object name.** Works, but the buttons then lose the
  app-wide minimum, and the General page already uses the minimum-width approach; two mechanisms for one
  bug is worse.

## 3. Slice plan

One slice, branch `fix-1119-agent-buttons` from an up-to-date `origin/main`.

- `src/pdfeditor/ui/dialogs/preferences.py`: split the row (about 10 lines changed), the helper and its
  button list (about 10), `_fit_width` walking from each covered button (about 10). Estimate **about 30
  to 40 production lines**, well under the 600-line cap.
- `tests/ui/test_agent_access_preferences.py`: the tests in section 4 (about 50 lines; not counted).
- `docs/guide/`: **no change.** `docs/guide/preferences.md:72-78` and `docs/guide/mcp.md:100` and `:200`
  name the buttons but not their arrangement, and the button text does not change.
- No `PLAN.md` or `docs/mcp/plan.md` tick (a bug fix, not a plan item). PR body: `Closes #1119`.

Checks to run: `uv run ruff check .`, `uv run ruff format --check .`, `uv run lint-imports`,
`uv run mypy`, and
`QT_QPA_PLATFORM=offscreen uv run pytest tests/ui/test_agent_access_preferences.py tests/ui/test_dialog_base.py tests/ui/test_activity_dialog.py tests/mcp/test_stdio_preferences.py tests/ui/test_a11y_u10.py`
(the last three also build or open this dialog), then the full offscreen suite before the PR.
Not run and not applicable: Pyodide web-pytest (the test file is `desktop_only`) and Playwright (no web
page).

## 4. Tests and where each runs

All in `tests/ui/test_agent_access_preferences.py` (already `gui` and `desktop_only`); desktop pytest
only, offscreen in CI on Windows.

1. **`test_the_agent_buttons_are_not_cut_at_the_page_minimum_width`.** Build the dialog, give it the app
   style sheet with `dialog.setStyleSheet(stylesheet(build_colors("light")))` (local to the dialog, so
   nothing leaks to other tests), show it and pick Agent access. Take the page widget
   (`dialog.pages.widget(CATEGORIES.index("Agent access"))`), activate its layout and call
   `layout.setGeometry(QRect(0, 0, page.minimumSizeHint().width(), page.height()))`. Assert that
   each of the five buttons has `width() >= sizeHint().width()`, and that no two of copy, guide and
   activity intersect. This does not depend on the platform's font, so it fails on main under offscreen
   (measured above: 189/322, 117/250, 90/190) and passes with the fix.
2. **`test_the_guide_and_activity_log_have_their_own_row`.** `copy_button` and `guide_button` have
   different `y()`; `guide_button` and `activity_button` the same `y()`, with `activity_button` to the
   right. Pins the layout decision.
3. **Longer strings.** Repeat test 1 with the buttons' texts made about 35 % longer (the `_pseudo` rule
   from `test_a11y_u10.py`, applied with `setText` before show): the dialog's width after `show()` is
   at least its `minimumSizeHint()` and no button is cut. Checks that the dialog grows instead of
   cutting.
4. Optional, for the reviewer: when `PDFEDITOR_GRAB_DIR` is set, test 1 saves `dialog.grab()` there as
   `agent-access.png`. Off by default, so CI writes nothing.

The existing tests in that file, `test_dialog_base.py::test_preferences_registers_as_pdf_editor` (the
General page's buttons, now through the shared helper) and `test_activity_dialog.py` (clicks
`activity_button`) must still pass unchanged.

## 5. Risks

- **A later repolish resets the minimum widths.** A style sheet `min-width` is applied again on every
  polish, which overwrites `setMinimumWidth`. Measuring again in `_fit_width` at `showEvent` covers the
  first show; a theme change while Preferences is open would not re-measure. Today the theme is applied
  when the dialog is accepted and closed, so this does not occur; the General page's buttons have the
  same limit on main.
- **`_fit_width` touching more layouts.** Walking up from seven buttons instead of one row is a few more
  `invalidate()`/`activate()` calls at show time; negligible.
- **The dialog width.** With two rows the Agent access page stays narrower than the General page in
  English, so the dialog should not change width; a longer translation may widen it, which is the point.
- **Tab order and accessible names.** Unchanged: same creation order, and the buttons are named by their
  text (`_name_fields` skips buttons with text).

## 6. Questions for the owner

- **Q1. The app-wide cause** (every `QPushButton` can be cut by a layout, because of the style sheet's
  `min-width`): fix it here, or separately? **Recommended:** separately. Open a follow-up issue to audit
  the dialogs (or change the style sheet rule) with its own design, and keep this PR to the page the
  issue names.
- **Q2. Where the guide and activity row goes:** under the copy row's help text, or above the copy row?
  **Recommended:** under it, so the copy button keeps its help text directly below and the links read as
  the page's last row.

## Owner decisions

Made by the design agent, under the owner's delegation for this issue:

1. **Two rows plus minimum widths** (section 2.1), not either alone: two rows keep the dialog's width in
   English and put the help text under the button it describes; minimum widths keep longer translations
   readable.
2. **Cover Add… and Remove too.** Same page, same cause, two more entries in a list; they are not cut in
   English but are at the 90 px floor, so a longer translation would cut them.
3. **Reuse the General page's approach** (extract its loop into the helper) instead of a second
   mechanism, so both pages behave alike and `test_preferences_registers_as_pdf_editor` keeps guarding
   the shared code.
4. **No string or user guide change**, since the button text and behaviour stay the same.
5. **The test measures the page at its own minimum width**, not the dialog as opened, because the
   offscreen font hides the bug at the dialog's natural width (section 1.2).
