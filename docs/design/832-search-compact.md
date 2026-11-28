# Search panel: compact form with icon buttons (#832)

**Status: approved in the one-PR flow; implemented in this PR.**

## Current form (`web/app/src/search/SearchPanel.tsx`)

- Query box `:244-251`, text `input type="search"`, `aria-label` "Search text". Stays text.
- Submit `:252`, text button "Search".
- Options `:254-279`: checkboxes with text labels. Match case `:255-262`, Whole words `:263-270`,
  Regular expression `:271-278`.
- Actions `:280-292`: Previous `:281-283`, Next `:284-286`, Stop `:287-291` (only while searching).
- `web/app/src/search/search.css:25-34` gives buttons 44 px min size; `:36-41` the option labels.

## Design

1. Icon buttons, 24 px on fine pointers and 44 px on `(pointer: coarse)` (`var(--size-touch-target)`).
   `aria-label` equals the old text, and a native `title` shows it, as the bookmarks toolbar does (#826).
   - Submit `search`; Previous `chevron-up`; Next `chevron-down`; Stop `square`.
   - Match case `a-large-small`; Whole words `text-cursor-input` (closest); Regular expression
     `slash` (closest; no brace or asterisk icon exists).
2. Options stay checkboxes, not toggle buttons (owner decision, #842). Each is a native checkbox in a
   label with its icon: the input is visually hidden and focusable, the label holds the old text as its
   name and a `title`, and the focus ring and checked fill sit on the icon box. Forced colours show a
   checked box with Highlight.
3. No new strings, no inline style or script, no generated-file changes. Query box and hits stay text.

## Tests that pin them

- `web/app/src/search/SearchPanel.test.tsx:82-88` `buttonNamed` matches `textContent`; moves to
  `aria-label` (used at `:177`, `:180`, `:182`, `:218`, `:319`, `:347`).
- `SearchPanel.test.tsx` (`checkboxNamed`) clicks the three checkboxes and reads `checked`.
- `web/app/src/a11y/touchAndForced.test.ts` checks `.search-option` at 44 px under coarse pointers.
- `web/app/e2e/features/search.spec.ts:43,54,82` use accessible names, which are unchanged.

## Docs and goldens

- `docs/guide/web.md:245-257` names the buttons by text; one sentence is added about icons and tooltips.
- Goldens: none. No file under `tests/golden/web/linux` shows the search panel.

- Risk: 24 px targets are below 44 px on fine pointers; each keeps its tooltip and accessible name.
