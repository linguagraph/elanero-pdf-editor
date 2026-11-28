# Search panel: compact form with icon buttons (#832)

**Status: approved in the one-PR flow; implemented in this PR.**

Line numbers refer to 99403f12 (origin/main when this note was written).

## Verified status

- Query box: `web/app/src/search/SearchPanel.tsx:244-251`, a text `input type="search"` with
  `aria-label` `search.query` ("Search text"). It stays text.
- Submit: `:252`, a text button "Search" (`search.submit`).
- Options: `:254-279`, three checkboxes with text labels: Match case `:255-262`, Whole words
  `:263-270`, Regular expression `:271-278` (`search.caseSensitive`, `search.wholeWord`, `search.regex`).
- Actions: `:280-292`. Previous `:281-283` ("Previous match"), Next `:284-286` ("Next match"),
  Stop `:287-291` (shown only while a search runs).
- There is no Replace control in this panel, so nothing to convert for it.
- Styles: `web/app/src/search/search.css:25-34` gives every form and action button `min-height` and
  `min-width` 44 px; `:36-41` gives the option labels 44 px.

## Design

1. Icon buttons (24 px on fine pointers, 44 px on `(pointer: coarse)` via `var(--size-touch-target)`),
   each with `aria-label` equal to the text it replaces and a native `title` tooltip, as the
   bookmarks toolbar does (#826):
   - Submit: `search`. Previous: `chevron-up`. Next: `chevron-down`. Stop: `square`.
   - Match case `a-large-small`; Whole words `text-cursor-input` (closest existing icon);
     Regular expression `slash` (closest existing icon; the set has no brace or asterisk).
2. The three options become `aria-pressed` toggle buttons instead of checkboxes. Recommended and
   recorded as the owner decision: the accessible name stays the same, and the role changes from
   checkbox to button, which is what an icon toggle needs. Forced colours mark a pressed toggle with
   Highlight and HighlightText.
3. Stays text: the query box, the status line, the hits list and the empty hint.
4. Strings: no new keys; the existing `search.*` labels are reused for `aria-label` and `title`.
   No inline style or script. No generated file changes.
5. Icons are all in `theme/icons.generated.ts`; none is missing.

## Tests that pin them

- `web/app/src/search/SearchPanel.test.tsx:82-88` (`buttonNamed`) matches `textContent`; it changes to
  `aria-label`. It is used at `:177`, `:180`, `:182`, `:218`, `:319` and `:347`.
- `SearchPanel.test.tsx:322-338` clicks `.search-options input`; it changes to the toggle buttons.
  A new assertion checks that each icon button renders an `svg.icon` and no visible text.
- `web/app/src/a11y/touchAndForced.test.ts` gets rows for the new icon-button classes (44 px coarse).
- E2E `web/app/e2e/features/search.spec.ts:43,54,82` finds the buttons by accessible name, which is
  unchanged, so no spec edit. A web-e2e run is still needed (not run here).

## Docs and goldens

- `docs/guide/web.md:245-257` names the buttons by text; one sentence is added that the buttons are
  icons whose names show as tooltips. `docs/guide/reading.md` describes the desktop app, which this
  change does not touch.
- Goldens: none. No file under `tests/golden/web/linux` shows the search panel (names: document,
  header-footer, night-reading, organizer, start).

## Risks and owner questions

- Targets of 24 px on fine pointers are below 44 px; each keeps its tooltip and accessible name.
- Options as toggle buttons instead of checkboxes (point 2). Recommended answer: keep it.
- Whole words and Regular expression use the closest existing icons. Recommended answer: keep them.
