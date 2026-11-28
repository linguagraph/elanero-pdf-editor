# WebKit comments tests: the Comments List button is in "More commands" (#718)

**Status: fix proposed in a test-only change, for owner approval; no production code changed.**

## The failure

Two tests in `web/app/e2e/features/comments.spec.ts` time out on WebKit (run 46131473638, shard
2/3): "a sticky note, a rectangle, a reply, a status and an edit" and "export the comments from the
panel, then import them". Both stall at `page.locator('.ribbon [data-command="comments-list"]').click()`.

## Cause (proved from the run's artifacts)

The button is not in the ribbon's row at all, so the locator matches nothing and the click waits
out the 300 s test timeout. All four `error-context.md` page snapshots of the failing tries (first
try and retry of each test) show the Comment tab's row with Text Markup, Comments and Drawing, then
`button "More commands"`, and no Manage group. No "Elanero is still working" dialog is in any of them.

- `web/app/src/ribbon/Ribbon.tsx:209-237`: the current tab renders `entry.groups.slice(0, fitting)`
  and puts the rest in the `MoreCommands` popover.
- `web/app/src/ribbon/useGroupOverflow.ts` and `overflow.ts:7-24`: `fitting` is computed from the
  measured group widths and the toolbar's width. Manage (`catalog.ts:364-368`) is the tab's last
  group, so it is the first to move.
- At 1920 px Chromium fits all four groups (`e2e/ribbon.spec.ts:90`, Chromium only), but WebKit's
  text is wider and Manage moves to the menu. The overflow logic is doing its job; this is not an
  engine-readiness problem. `comments-list` uses `NEEDS_DOCUMENT` (`commands/registry.ts:147`),
  which does not depend on the engine.

The slow `hello` RPC and tiles from the probes are real but not the cause: the third test (line
~179) passed on the same run because it opens the panel from the rail, not from the ribbon.

## Fix (test-side)

A helper `runCommentsList(page)` in the spec opens the Comment tab, then waits (bounded, 30 s) for
either the Comments List button in the row or the ribbon's "More commands" button. It clicks the row
button when it is there, otherwise it opens "More commands" and clicks the same command
(`[data-command="comments-list"]`) in its dialog. Both failing tests and the fresh page in the
export test use it. This is the path a WebKit user at this width takes too, and the same pattern
the links and navigate specs use for the Home tab's Navigate group.

## Why the tests are not weakened

Every assertion is unchanged. The panel is still opened by the Comment tab's Comments List command
(the same `RibbonCommand` button and handler, `App.tsx:361`), and the tests still check that the
panel's list or its Import button shows. The bounded wait turns a silent 300 s stall into a clear
failure if the button is missing from both places.

## Not changed, and why

- The `hello` deadline is not raised: nothing shows the app needs it.
- `pressWaitIfStillWorking` stays. These snapshots show no dialog, but other points of the flow
  were not checked, so removing it is not proven safe here.
- Whether the Comment tab should fit at 1920 px in Safari is a product question (a narrower label or
  icon-only Manage group), not a bug in the overflow logic; left for the owner.

## Not verified here

Playwright cannot run in this environment. The change was checked with `tsc --noEmit`, ESLint,
Prettier and `playwright test --list` (WebKit project). A WebKit `web-e2e` run on the branch is
needed to confirm the two tests pass. Test code written by the architect (Opus), as the task allowed.
