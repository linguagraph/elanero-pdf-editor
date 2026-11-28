# Search panel: compact form with icon buttons (#832)

**Status: approved in the one-PR flow; implemented in this PR.**

Lines refer to 99403f12 (origin/main).

## Current form (`web/app/src/search/SearchPanel.tsx`)

- Query box `:244-251`, text `input type="search"`, `aria-label` "Search text". Stays text.
- Submit `:252`, text button "Search".
- Options `:254-279`: checkboxes with text labels. Match case `:255-262`, Whole words `:263-270`,
  Regular expression `:271-278`.
- Actions `:280-292`: Previous `:281-283`, Next `:284-286`, Stop `:287-291` (only while searching).
- No Replace control exists in this panel.
- `web/app/src/search/search.css:25-34` gives buttons 44 px min size; `:36-41` the option labels.

## Design

1. Icon buttons, 24 px on fine pointers and 44 px on `(pointer: coarse)` (`var(--size-touch-target)`).
   `aria-label` equals the old text, and a native `title` shows it, as the bookmarks toolbar does (#826).
   - Submit `search`; Previous `chevron-up`; Next `chevron-down`; Stop `square`.
   - Match case `a-large-small`; Whole words `text-cursor-input` (closest); Regular expression
     `slash` (closest; no brace or asterisk icon exists).
2. Options become `aria-pressed` toggle buttons, not checkboxes. The name is unchanged; the role
   changes (owner decision, recommended: keep). Forced colours show a pressed toggle with Highlight.
3. Stays text: query box, status line, hits list, empty hint.
4. No new strings, no inline style or script, no generated-file changes.

## Tests that pin them

- `web/app/src/search/SearchPanel.test.tsx:82-88` `buttonNamed` matches `textContent`; moves to
  `aria-label` (used at `:177`, `:180`, `:182`, `:218`, `:319`, `:347`).
- `SearchPanel.test.tsx:322-338` clicks `.search-options input`; moves to the toggle buttons.
- `web/app/src/a11y/touchAndForced.test.ts` gets rows for the new classes (44 px coarse).
- `web/app/e2e/features/search.spec.ts:43,54,82` use accessible names, which are unchanged.

## Docs and goldens

- `docs/guide/web.md:245-257` names the buttons by text; one sentence is added about icons and tooltips.
- Goldens: none. No file under `tests/golden/web/linux` shows the search panel.

## Risks

- 24 px targets are below 44 px on fine pointers; each keeps its tooltip and accessible name.
