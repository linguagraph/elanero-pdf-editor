// W5.1a S5 browser check of the virtualised page list, with the engine (W1.4 section 7, plan W5.1a).
// A 300-page document with mixed sizes and rotated pages opens through the file input. The check
// asserts the scroll height matches the page boxes, that only a bounded run of pages is mounted at
// the top, middle and end, that the last page renders, and that the reader's place survives a zoom.
// It logs the time to a sharp last page and the long tasks for W8.3; the budgets are not enforced
// here. It runs against the production build (vite preview) and skips when the engine assets are
// not staged, as open-during-load.spec.ts does.
import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect, type Page, test } from '@playwright/test';
import { computeColumn, PAGE_GAP_PT } from '../src/view/layout';
import { CSS_PX_PER_POINT } from '../src/view/zoom';
import { buildPdf, pageSpecs, visibleSize } from './long-document-pdf';

test.use({ baseURL: process.env.E2E_APP_URL ?? 'http://localhost:4174' });

const STAGED = existsSync(
  fileURLToPath(new URL('../public/engine-assets/pyodide.mjs', import.meta.url)),
);

const PAGE_COUNT = 300;
// A generous bound on mounted pages: one viewport above and below, plus the focused page.
const MOUNT_MAX = 10;
const SHARP_CEILING_MS = 5_000;
const LAST = `Page ${PAGE_COUNT} of ${PAGE_COUNT}`;

const PDF_SPECS = pageSpecs(PAGE_COUNT);
const VISIBLE = PDF_SPECS.map(visibleSize);

async function setZoom(page: Page, percent: number): Promise<void> {
  const input = page.locator('.doc-status-zoom-input');
  await input.fill(String(percent));
  await input.press('Enter');
  await expect(input).toHaveValue(`${percent}%`);
}

// Scrolls the pages to a fraction of their extent (1 is the last page). Resolves once the view has
// caught up: the scroll event (when scrollTop moved) and two frames, so React's re-render from the
// scroll measure is in the DOM before the caller asserts. Without the wait the assertion races the
// render (#910).
async function scrollTo(page: Page, fraction: number): Promise<void> {
  await page.locator('.doc-view-scroll').evaluate(async (el, f) => {
    const scroller = el as HTMLElement;
    const before = scroller.scrollTop;
    scroller.scrollTop = f >= 1 ? scroller.scrollHeight : scroller.scrollHeight * f;
    if (scroller.scrollTop !== before) {
      // A scroll event is dispatched at the next frame, so the listener added here catches it.
      await new Promise<void>((resolve) => {
        scroller.addEventListener('scroll', () => resolve(), { once: true });
      });
    }
    await new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
    });
  }, fraction);
}

// The bottom gap below the last page, in CSS px: the visible bottom of the scroller minus the
// page's bottom edge. The scroller's clientHeight excludes a horizontal scrollbar at high zoom.
function gapBelow(page: Page, label: string): Promise<number> {
  return page.evaluate((text) => {
    const scroller = document.querySelector('.doc-view-scroll') as HTMLElement;
    const box = document.querySelector(`.doc-page[aria-label="${text}"]`);
    if (box === null) return Number.NaN;
    const view = scroller.getBoundingClientRect();
    const visibleBottom = view.top + scroller.clientTop + scroller.clientHeight;
    return visibleBottom - box.getBoundingClientRect().bottom;
  }, label);
}

// True when the page has a canvas with a pixel that is not white.
function hasInk(page: Page, pageNumber: number): Promise<boolean> {
  return page.evaluate((n) => {
    const host = document.querySelector(`.doc-page[data-page="${n - 1}"]`);
    if (host === null) return false;
    for (const canvas of host.querySelectorAll('canvas')) {
      if (canvas.width === 0 || canvas.height === 0) continue;
      const ctx = canvas.getContext('2d');
      if (ctx === null) continue;
      const { data } = ctx.getImageData(0, 0, canvas.width, canvas.height);
      for (let i = 0; i < data.length; i += 4) {
        const r = data[i] ?? 255;
        const g = data[i + 1] ?? 255;
        const b = data[i + 2] ?? 255;
        const a = data[i + 3] ?? 0;
        if (a > 0 && (r < 250 || g < 250 || b < 250)) return true;
      }
    }
    return false;
  }, pageNumber);
}

// True when the page's box overlaps the visible part of the scroller.
function isInView(page: Page, label: string): Promise<boolean> {
  return page.evaluate((text) => {
    const scroller = document.querySelector('.doc-view-scroll');
    const box = document.querySelector(`.doc-page[aria-label="${text}"]`);
    if (scroller === null || box === null) return false;
    const view = scroller.getBoundingClientRect();
    const rect = box.getBoundingClientRect();
    return rect.bottom > view.top && rect.top < view.bottom;
  }, label);
}

test.describe('engine staged', () => {
  test.skip(!STAGED, 'engine assets are not staged (scripts/stage_engine_assets.mjs); not run');

  // Runs again (#567, #718): it was marked fixme after a flake on CI run 45023921190; it passed on Chromium in run 46307035994.
  test('a 300-page document renders its last page and keeps the place through a zoom', async ({
    page,
  }) => {
    test.setTimeout(10 * 60_000);
    await page.setViewportSize({ width: 1280, height: 800 });
    // Long tasks are logged for W8.3 (the budget is enforced there, not here).
    await page.addInitScript(() => {
      const w = window as unknown as { __longTasks: number[] };
      w.__longTasks = [];
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) w.__longTasks.push(entry.duration);
      }).observe({ type: 'longtask', buffered: true });
    });

    await page.goto('/');
    // The file input is on the start page once the engine has loaded (app-start.spec.ts does the same).
    await expect(page.locator('.loading-screen')).toBeHidden({ timeout: 180_000 });
    await page.locator('input[type="file"]').setInputFiles({
      name: 'long-document.pdf',
      mimeType: 'application/pdf',
      buffer: buildPdf(PDF_SPECS),
    });
    await expect(page.locator('.doc-view-scroll')).toBeVisible({ timeout: 180_000 });
    await expect(page.locator('.doc-page').first()).toBeAttached({ timeout: 60_000 });

    // At 100 % the content is the column of page boxes, and the scroller's extent matches it.
    await setZoom(page, 100);
    const expected = computeColumn(VISIBLE, 1).height;
    const contentHeight = await page
      .locator('.doc-view-content')
      .evaluate((el) => parseFloat((el as HTMLElement).style.height));
    expect(Math.abs(contentHeight - expected)).toBeLessThan(1);
    // The scroller's extent is the content: the floating pill's clearance spacer is gone (#808).
    const scrollHeight = await page.locator('.doc-view-scroll').evaluate((el) => el.scrollHeight);
    expect(Math.abs(scrollHeight - expected)).toBeLessThanOrEqual(1);

    // Only a bounded run of pages is mounted at the top, the middle and the end.
    const mountedAt = async (fraction: number) => {
      await scrollTo(page, fraction);
      await page.waitForTimeout(300);
      return page.locator('.doc-page').count();
    };
    expect(await mountedAt(0)).toBeLessThanOrEqual(MOUNT_MAX);
    expect(await mountedAt(0.5)).toBeLessThanOrEqual(MOUNT_MAX);

    // Scroll to the last page and time how long until it shows its ink.
    const started = Date.now();
    await scrollTo(page, 1);
    await expect(page.locator(`.doc-page[aria-label="${LAST}"]`)).toBeAttached();
    await expect.poll(() => hasInk(page, PAGE_COUNT), { timeout: SHARP_CEILING_MS }).toBe(true);
    const sharpMs = Date.now() - started;
    expect(await page.locator('.doc-page').count()).toBeLessThanOrEqual(MOUNT_MAX);
    expect(await isInView(page, LAST)).toBe(true);

    // The reader's place is kept through a zoom: the last page stays in view.
    await setZoom(page, 150);
    await expect.poll(() => isInView(page, LAST)).toBe(true);

    // The check ends at 6400 % on the last page: the scaled space keeps it mounted and in view.
    await setZoom(page, 6400);
    await expect.poll(() => isInView(page, LAST)).toBe(true);
    expect(await page.locator('.doc-page').count()).toBeLessThanOrEqual(MOUNT_MAX);

    // At the end of the scaled space the last page is still mounted, and exactly one zoomed page
    // gap shows below it: the layout keeps its bottom gap at every zoom, as the desktop does.
    await scrollTo(page, 1);
    await expect(page.locator(`.doc-page[aria-label="${LAST}"]`)).toBeAttached();
    expect(await page.locator('.doc-page').count()).toBeLessThanOrEqual(MOUNT_MAX);
    const zoomedGap = PAGE_GAP_PT * (6400 / 100) * CSS_PX_PER_POINT;
    expect(Math.abs((await gapBelow(page, LAST)) - zoomedGap)).toBeLessThanOrEqual(2);

    const longTasks = await page.evaluate(
      () => (window as unknown as { __longTasks: number[] }).__longTasks,
    );
    const worst = longTasks.length === 0 ? 0 : Math.max(...longTasks);
    console.log(
      `[W5.1a S5] time to sharp last page: ${sharpMs} ms (ceiling ${SHARP_CEILING_MS} ms); ` +
        `long tasks: ${longTasks.length}, worst ${Math.round(worst)} ms`,
    );
  });
});
