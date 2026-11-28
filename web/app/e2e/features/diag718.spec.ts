// DIAGNOSTIC ONLY (#718), never merged: which step crashes Firefox in the split flow, and the order
// of the file input's events on the attachments Add.
import { expect, test, type Page } from '@playwright/test';
import { STAGED, fixture, openApp, openPdf } from './support';

function log(page: Page, label: string): string[] {
  const lines: string[] = [];
  const start = Date.now();
  const note = (text: string) => {
    const line = `[${label} +${Date.now() - start}ms] ${text}`;
    lines.push(line);
    console.log(line);
  };
  page.on('console', (m) => {
    if (!m.text().includes('try_table')) note(`console ${m.type()}: ${m.text().slice(0, 200)}`);
    else note('wasm compile');
  });
  page.on('crash', () => note('CRASH'));
  page.on('pageerror', (e) => note(`pageerror ${e.message}`));
  page.on('worker', (w) => note(`worker ${w.url().slice(0, 80)}`));
  return lines;
}

async function alive(page: Page, note: string, ms: number): Promise<void> {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const t0 = Date.now();
    await page.evaluate(() => 1);
    const took = Date.now() - t0;
    if (took > 200) console.log(`[${note}] evaluate took ${took}ms`);
    await page.waitForTimeout(250);
  }
}

async function openSplit(page: Page) {
  await page.getByRole('searchbox', { name: 'Search tools' }).fill('Split');
  await page.getByRole('option', { name: /^Split/ }).click();
  const dialog = page.getByRole('dialog', { name: 'Split document' });
  await expect(dialog).toBeVisible();
  return dialog;
}

test.describe('diag', () => {
  test.skip(!STAGED, 'not staged');
  test.skip(({ browserName }) => browserName !== 'firefox', 'firefox only');

  test('V1 control: preview then 15 s alive', async ({ page }) => {
    log(page, 'V1');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    const dialog = await openSplit(page);
    await dialog.getByRole('spinbutton', { name: /Pages in each file/ }).fill('2');
    await expect(dialog.locator('.split-preview-summary')).toHaveText('3 files');
    await alive(page, 'V1', 15_000);
  });

  test('V2: wait for the job worker warm-up first, then the preview', async ({ page }) => {
    const lines = log(page, 'V2');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    await expect
      .poll(() => lines.filter((l) => l.includes('Loaded pymupdf')).length, { timeout: 60_000 })
      .toBe(2);
    const dialog = await openSplit(page);
    await dialog.getByRole('spinbutton', { name: /Pages in each file/ }).fill('2');
    await expect(dialog.locator('.split-preview-summary')).toHaveText('3 files');
    await alive(page, 'V2', 15_000);
  });

  test('V3: no dialog, 15 s alive after the open', async ({ page }) => {
    log(page, 'V3');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    await alive(page, 'V3', 15_000);
  });

  test('V4: dialog in size mode (no preview), 15 s alive', async ({ page }) => {
    log(page, 'V4');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    const dialog = await openSplit(page);
    await dialog.getByText('Largest file size', { exact: true }).click();
    await alive(page, 'V4', 15_000);
  });

  test('V5: dialog with the default preview (5 files), no fill, 15 s alive', async ({ page }) => {
    log(page, 'V5');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    const dialog = await openSplit(page);
    await expect(dialog.locator('.split-preview-summary')).toHaveText('5 files');
    await alive(page, 'V5', 15_000);
  });

  test('V6: preview, then 15 s with no evaluate, then one evaluate', async ({ page }) => {
    log(page, 'V6');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    const dialog = await openSplit(page);
    await dialog.getByRole('spinbutton', { name: /Pages in each file/ }).fill('2');
    await expect(dialog.locator('.split-preview-summary')).toHaveText('3 files');
    await page.waitForTimeout(15_000);
    await page.evaluate(() => 1);
  });

  test('V7: command palette Split opened and closed, 15 s alive', async ({ page }) => {
    log(page, 'V7');
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    await page.getByRole('searchbox', { name: 'Search tools' }).fill('Split');
    await alive(page, 'V7', 15_000);
  });

  test('V8: control flow with no job worker warm-up (deviceMemory 1)', async ({ page }) => {
    log(page, 'V8');
    await page.addInitScript(() => {
      Object.defineProperty(Navigator.prototype, 'deviceMemory', { get: () => 1 });
    });
    await openApp(page);
    await openPdf(page, 'text_multipage.pdf', fixture('text_multipage.pdf'));
    const dialog = await openSplit(page);
    await dialog.getByRole('spinbutton', { name: /Pages in each file/ }).fill('2');
    await expect(dialog.locator('.split-preview-summary')).toHaveText('3 files');
    await alive(page, 'V8', 15_000);
  });

  test('B: the file input events on Add', async ({ page }) => {
    log(page, 'B');
    await page.addInitScript(() => {
      for (const type of ['click', 'cancel', 'input', 'change']) {
        document.addEventListener(
          type,
          (event) => {
            const target = event.target as HTMLInputElement;
            if (target?.type === 'file')
              console.log(
                `file-input ${type} connected=${target.isConnected} files=${target.files?.length}`,
              );
          },
          true,
        );
      }
    });
    await openApp(page);
    await openPdf(page, 'attachments.pdf', fixture('attachments.pdf'));
    await page.getByRole('button', { name: 'Attachments', exact: true }).click();
    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: 'Add file…', exact: true }).click(),
    ]);
    await page.waitForTimeout(500);
    await chooser.setFiles({
      name: 'memo.txt',
      mimeType: 'text/plain',
      buffer: Buffer.from('memo\n'),
    });
    await expect(page.getByText('Added memo.txt.', { exact: true })).toBeVisible();
  });
});
