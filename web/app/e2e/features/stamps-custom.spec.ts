// W7.3b S2 round trip: a custom PNG stamp is added from the Stamp menu, placed on a page, undone and
// redone, saved, and checked outside the browser. The saved file holds a /Stamp annotation with an
// image appearance (pikepdf) and dark ink where it was placed (pypdfium2). Reopened, the comments
// panel lists it; after a reload the library (OPFS) still offers it in the menu.
// Firefox is tracked in #420; WebKit is tracked in #718 (its failures are not CSP-related).
import { expect, type Page, test } from '@playwright/test';
import {
  STAGED,
  fixture,
  openApp,
  openPdf,
  pageSize,
  recordHostCheck,
  runCommentsList,
  saveDownload,
  watchPage,
} from './support';

// Whether this browser keeps a file in private storage the way the stamp library needs: a probe
// file that can be written, then removed. The library also lists the folder to find kept stamps
// again, and a browser whose directory handles cannot be listed (WebKit) keeps nothing, so that is
// checked too. The library then holds the stamp for this tab only, and the app says so.
async function canKeepStamps(page: Page): Promise<boolean> {
  return page.evaluate(async () => {
    try {
      const root = await navigator.storage.getDirectory();
      if (typeof root.keys !== 'function') return false;
      const handle = await root.getFileHandle('elanero-probe.tmp', { create: true });
      const writable = await handle.createWritable();
      await writable.close();
      await root.removeEntry('elanero-probe.tmp');
      return true;
    } catch {
      return false;
    }
  });
}

// A 40 by 20 solid blue PNG, as fixed base64 bytes (the file the picker is given).
const STAMP_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAACgAAAAUCAIAAABwJOjsAAAAI0lEQVR4nGNgYFgwQGjU4lGLRy0etXjU4lGLRy0etXjEWAwA58v0EBa4E0YAAAAASUVORK5CYII=',
  'base64',
);
// The library label is the file name without its extension, with _ as spaces (stampLabel).
const FILE_NAME = 'Test_Mark.png';
const LABEL = 'Test Mark';
const ADD_LABEL = 'Add Custom Stamp…';
// A4 in points (text_multipage.pdf is A4): the page box's CSS width maps to this many points.
const A4_WIDTH = 595.28;

// The Stamp menu sits in the view bar; its button and menu are confirmed in stampTool.tsx. The
// menu's aria-label is "Stamps", but react-aria also labels it by its trigger ("Stamp"), so the
// accessible name is "Stamp" (or "Stamps Stamp"); matching "Stamp" finds it either way.
async function openStampMenu(page: Page): Promise<void> {
  await page.locator('.ribbon [role="tab"]', { hasText: /^Comment$/ }).click();
  await page.locator('.stamp-menu-button').click();
  await expect(page.getByRole('menu', { name: 'Stamp' })).toBeVisible();
}

// Adds the PNG through Add Custom Stamp: the menu item opens the browser's picker (a file chooser).
// Where the browser cannot keep files (WebKit), the library holds the stamp for this tab only and
// shows the warning instead of the added message; the stamp is still placed.
async function addCustomStamp(page: Page, keep: boolean): Promise<void> {
  await openStampMenu(page);
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    page.getByRole('menuitem', { name: ADD_LABEL, exact: true }).click(),
  ]);
  await chooser.setFiles({ name: FILE_NAME, mimeType: 'image/png', buffer: STAMP_PNG });
  const message = keep
    ? page.getByText(`Custom stamp “${LABEL}” added.`, { exact: true })
    : page.getByText('Custom stamps are kept for this tab only and go when it closes.', {
        exact: true,
      });
  await expect(message).toBeVisible();
}

test.describe('engine staged', () => {
  test.skip(!STAGED, 'engine assets are not staged (scripts/stage_engine_assets.mjs); not run');
  test.skip(({ browserName }) => browserName === 'firefox', 'Firefox: tracked in #420');
  // At 1280 px the Comment tab's Manage group overflows into "More commands", so the Comments List
  // button (used after the reopen) is not on the ribbon. The comment specs use the same viewport.
  test.use({ viewport: { width: 1920, height: 1080 } });

  // The Stamp button (issue 801) is one split button: its main part places the stamp last chosen from
  // the arrow's menu, and its hidden description names that stamp. Approved at first.
  test('the Stamp button names Approved first, then the stamp chosen from its arrow', async ({
    page,
  }) => {
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    await page.locator('.ribbon [role="tab"]', { hasText: /^Comment$/ }).click();
    const stampButton = page.getByRole('button', { name: 'Stamp', exact: true });
    await expect(stampButton).toHaveAccessibleDescription('Places the Approved stamp');
    await openStampMenu(page);
    await page.getByRole('menuitem', { name: 'Draft', exact: true }).click();
    await expect(stampButton).toHaveAccessibleDescription('Places the Draft stamp');
  });

  test('a custom stamp: added, placed, undone, redone, saved; kept after a reload', async ({
    page,
    context,
  }, testInfo) => {
    const problems = watchPage(page);
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    const keep = await canKeepStamps(page);
    await addCustomStamp(page, keep);

    // The stamp tool is now the active tool: a click on page 1 places the stamp, centred on it.
    const box = await page.locator('[data-page="0"]').boundingBox();
    if (box === null) throw new Error('page 1 is not laid out');
    await page.mouse.click(box.x + 150, box.y + 200);
    const size = await pageSize(page, 0);
    const k = A4_WIDTH / size.width; // points per CSS pixel
    const [cx, cy] = [150 * k, 200 * k];
    await expect(page.getByRole('button', { name: 'Undo', exact: true }).first()).toBeEnabled();

    // Undo removes the stamp, Redo puts it back.
    await page.getByRole('button', { name: 'Undo', exact: true }).first().click();
    await expect(page.getByRole('button', { name: 'Redo', exact: true }).first()).toBeEnabled();
    await page.getByRole('button', { name: 'Redo', exact: true }).first().click();

    const saved = await saveDownload(page);
    expect(saved.bytes.subarray(0, 5).toString('latin1')).toBe('%PDF-');

    // pikepdf: a /Stamp annotation with /Name, whose appearance draws an image. pypdfium2: dark
    // ink in the 50 by 50 point box round the click (the stamp is 40 by 20 pixels, centred).
    recordHostCheck(testInfo, 'stamp_image_pikepdf', saved.bytes, { page: 0 });
    recordHostCheck(testInfo, 'annot_keys_pikepdf', saved.bytes, {
      subtype: '/Stamp',
      page: 0,
      present: ['/Name'],
    });
    recordHostCheck(testInfo, 'ink_region_pdfium', saved.bytes, {
      page: 0,
      clip: [cx - 25, cy - 25, cx + 25, cy + 25],
    });

    // Reopened in a fresh page, the comments panel lists the stamp's thread.
    const reopened = await context.newPage();
    const reopenedProblems = watchPage(reopened);
    await openApp(reopened);
    await openPdf(reopened, saved.name, saved.bytes);
    await reopened.locator('.ribbon [role="tab"]', { hasText: /^Comment$/ }).click();
    await runCommentsList(reopened);
    const list = reopened.getByRole('list', { name: 'Comment threads' });
    await expect(list).toBeVisible();
    await expect(list.locator('.comments-thread')).toHaveCount(1);

    // A reload keeps the library where files can be kept: the custom stamp is still in the menu
    // (OPFS). Where they cannot, the stamp was for this tab only, so the reload removes it.
    await page.reload();
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    await openStampMenu(page);
    const stampItem = page.getByRole('menuitem', { name: LABEL, exact: true });
    if (keep) await expect(stampItem).toBeVisible();
    else {
      // The note renders only once the library has loaded its list, so a count of 0 before that
      // would pass for a stamp that was wrongly kept.
      await expect(
        page.getByText('Custom stamps are kept for this tab only and go when it closes.', {
          exact: true,
        }),
      ).toBeVisible();
      await expect(stampItem).toHaveCount(0);
    }

    expect(problems).toEqual([]);
    expect(reopenedProblems).toEqual([]);
  });
});
