// W8.1 helpers for the feature round trips. A flow opens a generated fixture through the file
// input, saves it through the Save command, and reopens the download in a fresh page. The bytes of
// each saved file go into test-results/host-checks.json (manifest v1), which
// scripts/web_host_verify.py replays with pikepdf and pypdfium2 (W1.7 section 4.2).
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, type Page, type TestInfo } from '@playwright/test';

// Copied from comments.spec.ts, where the same helpers are still local. Once that spec moves to
// this file, its local copy can go. On WebKit the first engine calls after a file opens can pass their 3 to 5 s deadline. The app then
// shows "Elanero is still working", a modal, until Wait is pressed.
async function pressWaitIfStillWorking(page: Page): Promise<void> {
  const dialog = page.getByRole('dialog', { name: 'Elanero is still working' });
  await dialog.waitFor({ state: 'visible', timeout: 2_000 }).catch(() => undefined);
  if (await dialog.isVisible()) {
    await dialog.getByRole('button', { name: 'Wait', exact: true }).click();
  }
}

async function openCommentTab(page: Page): Promise<void> {
  await pressWaitIfStillWorking(page);
  await page.locator('.ribbon [role="tab"]', { hasText: /^Comment$/ }).click();
}

// Runs the Comment tab's Comments List command. The ribbon keeps the groups that fit in its row and
// moves the rest to "More commands"; WebKit's wider text moves the button into that menu (#718).
export async function runCommentsList(page: Page): Promise<void> {
  await openCommentTab(page);
  const inRow = page.locator('.ribbon [data-command="comments-list"]');
  const more = page.locator('.ribbon').getByRole('button', { name: 'More commands', exact: true });
  await expect(inRow.or(more).first()).toBeVisible({ timeout: 30_000 });
  if (await inRow.isVisible()) {
    await inRow.click({ timeout: 30_000 });
    return;
  }
  await more.click();
  await page
    .getByRole('dialog', { name: 'More commands', exact: true })
    .locator('[data-command="comments-list"]')
    .click({ timeout: 30_000 });
}

// The engine needs the staged assets (scripts/stage_engine_assets.mjs). Without them a flow cannot
// run, so the specs skip with that reason, as the existing engine specs do.
export const STAGED = existsSync(
  fileURLToPath(new URL('../../public/engine-assets/pyodide.mjs', import.meta.url)),
);

const GENERATED = fileURLToPath(new URL('../../../../tests/fixtures/generated', import.meta.url));
// One manifest per parallel slot: workers run in parallel, so each writes its own file, and the
// verify step replays all of them (host-checks-*.json).
const MANIFEST_DIR = fileURLToPath(new URL('../../test-results/', import.meta.url));

// A generated fixture (scripts/make_fixtures.py). A missing one fails the test: a skip would hide a
// broken setup, so the message names the script.
export function fixture(name: string): Buffer {
  const path = join(GENERATED, name);
  if (!existsSync(path))
    throw new Error(`fixture ${name} is missing: run scripts/make_fixtures.py`);
  return readFileSync(path);
}

// Collects CSP violations and page errors. The production CSP reports a blocked worker or script to
// the console, so a flow asserts the list is empty at its end.
export function watchPage(page: Page): string[] {
  const problems: string[] = [];
  page.on('console', (message) => {
    if (/content security policy|violates the following/i.test(message.text())) {
      problems.push(message.text());
    }
  });
  page.on('pageerror', (error) => problems.push(`pageerror: ${error.message}`));
  // A blocked resource fires securitypolicyviolation in the page, whatever the browser prints to the
  // console. The init script forwards each one, so a failure names the directive and what was blocked.
  const report = (text: string) => problems.push(text);
  page
    .exposeFunction('__reportCsp', report)
    .catch((error: unknown) => problems.push(`exposeFunction: ${String(error)}`));
  page
    .addInitScript(() => {
      document.addEventListener('securitypolicyviolation', (event) => {
        const forward = (window as Window & { __reportCsp?: (text: string) => void }).__reportCsp;
        const blocked = event.blockedURI || '(inline)';
        forward?.(`csp: ${event.violatedDirective} blocked ${blocked} sample "${event.sample}"`);
      });
    })
    .catch((error: unknown) => problems.push(`addInitScript: ${String(error)}`));
  return problems;
}

// Opens the app and waits for the engine to report ready (the loading screen goes away).
export async function openApp(page: Page): Promise<void> {
  await page.goto('/');
  await expect(page.locator('.loading-screen')).toBeHidden({ timeout: 180_000 });
}

// Picks a file through the app's file input and waits for its tab, so the document is open.
export async function openPdf(page: Page, name: string, buffer: Buffer): Promise<void> {
  await page.locator('input[type="file"]').setInputFiles({
    name,
    mimeType: 'application/pdf',
    buffer,
  });
  // The file waits for the engine to start (the start-up budget in openApp, 180 s). WebKit's cold
  // start can run past a 60 s wait with four workers loading Pyodide at once, so the wait is the
  // same length as the start-up's.
  await expect(page.getByRole('tab', { name })).toBeVisible({ timeout: 180_000 });
}

// On WebKit the first engine calls after a file opens can pass their 3 to 5 s deadline. The app then
// shows "Elanero is still working", a modal that makes the rest of the page inert until Wait is
// pressed. Wait only closes it and leaves the engine running (engine.notResponding), so a flow
// presses it and carries on; the flow's own assertions still check the result.
async function pressWaitIfStillWorking(page: Page): Promise<void> {
  const dialog = page.getByRole('dialog', { name: 'Elanero is still working' });
  await dialog.waitFor({ state: 'visible', timeout: 2_000 }).catch(() => undefined);
  if (await dialog.isVisible()) {
    await dialog.getByRole('button', { name: 'Wait', exact: true }).click();
  }
}

// The Comment tab of the ribbon holds the sticky note, the rectangle tool and the markup commands.
export async function openCommentTab(page: Page): Promise<void> {
  await pressWaitIfStillWorking(page);
  await page.locator('.ribbon [role="tab"]', { hasText: /^Comment$/ }).click();
}

// Runs the Comment tab's Comments List command (W7.1b S1). The ribbon keeps the groups that fit in
// its row and moves the rest to "More commands" (W4.3a S3). At 1920 px Chromium fits the Manage
// group, but WebKit's wider text does not, so the button is only in the menu there (#718). Either
// place runs the same command button; the wait is bounded, so a missing button fails with a message
// instead of the click waiting out the test.
export async function runCommentsList(page: Page): Promise<void> {
  await openCommentTab(page);
  const inRow = page.locator('.ribbon [data-command="comments-list"]');
  const more = page.locator('.ribbon').getByRole('button', { name: 'More commands', exact: true });
  await expect(inRow.or(more).first()).toBeVisible({ timeout: 30_000 });
  if (await inRow.isVisible()) {
    await inRow.click({ timeout: 30_000 });
    return;
  }
  await more.click();
  await page
    .getByRole('dialog', { name: 'More commands', exact: true })
    .locator('[data-command="comments-list"]')
    .click({ timeout: 30_000 });
}

// Runs one command button of the Comment tab (the markup commands, W7.1a). Like runCommentsList, the
// button is in the row when it fits and in "More commands" when it does not (#830), so either place
// runs the same command; the wait is bounded so a missing button fails with a message.
export async function runCommentCommand(page: Page, command: string): Promise<void> {
  await openCommentTab(page);
  const inRow = page.locator(`.ribbon [data-command="${command}"]`);
  const more = page.locator('.ribbon').getByRole('button', { name: 'More commands', exact: true });
  await expect(inRow.or(more).first()).toBeVisible({ timeout: 30_000 });
  if (await inRow.isVisible()) {
    await inRow.click({ timeout: 30_000 });
    return;
  }
  await more.click();
  await page
    .getByRole('dialog', { name: 'More commands', exact: true })
    .locator(`[data-command="${command}"]`)
    .click({ timeout: 30_000 });
}

// Counts the dark pixels of one rendered page canvas. A blank canvas gives 0; a page with text
// gives more. The sample is every 17th pixel, which is enough to tell a painted page from a blank.
// Only opaque pixels count: the engine renders RGBA, so the unpainted background is transparent
// (red 0), and counting it would hide a change to the page's ink.
export async function inkPixels(page: Page, pageIndex: number): Promise<number> {
  return page.evaluate((index) => {
    const canvas = document.querySelector<HTMLCanvasElement>(
      `[data-page="${index}"] canvas.doc-page-canvas`,
    );
    const context = canvas?.getContext('2d');
    if (!canvas || !context || canvas.width === 0) return 0;
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
    let ink = 0;
    for (let offset = 0; offset < pixels.length; offset += 4 * 17) {
      if (pixels[offset]! < 128 && pixels[offset + 3]! >= 128) ink += 1;
    }
    return ink;
  }, pageIndex);
}

// Clicks Save and returns the download's name and bytes. Save writes the document as a download
// under its own name (W4.8), so the browser's download event is the file the user gets.
export async function saveDownload(page: Page): Promise<{ name: string; bytes: Buffer }> {
  const save = page.getByRole('button', { name: 'Save', exact: true }).first();
  const [download] = await Promise.all([page.waitForEvent('download'), save.click()]);
  const path = await download.path();
  if (!path) throw new Error(`download failed: ${await download.failure()}`);
  return { name: download.suggestedFilename(), bytes: readFileSync(path) };
}

interface ManifestEntry {
  name: string;
  args: string;
  data_b64: string;
  test: string;
}

// Adds one host check for the saved bytes to the manifest. The file is read and written whole, so
// the flows must run one at a time (the features config has one worker).
export function recordHostCheck(
  testInfo: TestInfo,
  name: string,
  data: Buffer,
  args: Record<string, unknown> = {},
): void {
  const manifestPath = join(MANIFEST_DIR, `host-checks-${testInfo.parallelIndex}.json`);
  const manifest: { version: number; checks: ManifestEntry[] } = existsSync(manifestPath)
    ? JSON.parse(readFileSync(manifestPath, 'utf8'))
    : { version: 1, checks: [] };
  manifest.checks.push({
    name,
    args: JSON.stringify(args),
    data_b64: data.toString('base64'),
    test: `${testInfo.project.name}: ${testInfo.title}`,
  });
  mkdirSync(dirname(manifestPath), { recursive: true });
  writeFileSync(manifestPath, JSON.stringify(manifest, null, 2));
}

// The visible width and height of a page, in CSS pixels, from the box the view sizes for it. A crop
// changes the visible space, so the box changes with it. The zoom is a fit mode (fit width keeps the
// width of the column), so a test compares the aspect ratio, which only the page's size can change.
export async function pageSize(
  page: Page,
  pageIndex: number,
): Promise<{ width: number; height: number }> {
  return page.evaluate((index) => {
    const box = document.querySelector<HTMLElement>(`[data-page="${index}"]`);
    return {
      width: parseFloat(box?.style.width ?? '0'),
      height: parseFloat(box?.style.height ?? '0'),
    };
  }, pageIndex);
}

// Crops every page by the same margin (points) through the Organize tab's Crop Pages dialog, then
// waits for the toast that names the crop (its Undo is the step's undo, W4.11).
export async function cropAllPages(page: Page, margin: number, pages: number): Promise<void> {
  await page.locator('.ribbon [role="tab"]', { hasText: 'Organize' }).click();
  await page.getByRole('button', { name: 'Crop', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Crop Pages' });
  await expect(dialog).toBeVisible();
  for (const side of ['Left', 'Top', 'Right', 'Bottom']) {
    await dialog.getByLabel(side, { exact: true }).fill(String(margin));
  }
  await dialog.getByRole('button', { name: 'Crop', exact: true }).click();
  await expect(dialog).toBeHidden();
  // A toast from an earlier crop may still show the same text, so the count is checked, not one match.
  await expect(page.getByText(`Cropped ${pages} pages`, { exact: true })).not.toHaveCount(0);
}

// Records what Copy writes. The clipboard permission is not granted in every browser the suite runs
// on, so the clipboard is replaced before the app loads: Copy still runs its own path, and the text it
// hands to the clipboard is kept in order for the test to read (copiedTexts). A large copy writes a
// ClipboardItem whose data is a promise (largeCopy.ts), so write reads that back too.
export async function captureClipboard(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const copied: string[] = [];
    Object.defineProperty(window, '__copied', { value: copied });
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: (text: string) => {
          copied.push(text);
          return Promise.resolve();
        },
        write: async (items: ClipboardItems) => {
          const blob = await items[0]?.getType('text/plain');
          if (blob !== undefined) copied.push(await blob.text());
        },
      },
    });
  });
}

// The texts the clipboard received, in order (captureClipboard must run before the app loads).
export async function copiedTexts(page: Page): Promise<string[]> {
  return page.evaluate(() => (window as unknown as { __copied: string[] }).__copied);
}
