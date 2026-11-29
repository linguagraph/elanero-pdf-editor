import { existsSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
// W4.2a browser check: the region frame at a phone width and a desktop width (W1.6 section 8).
// The page is the production build of the app, served by `vite preview` (see playwright.config.ts),
// so the strict CSP applies to its real stylesheet. No horizontal page scroll at any width, and the
// left rail shows or hides as the breakpoint table says.
import { expect, test } from '@playwright/test';

test.use({ baseURL: process.env.E2E_APP_URL ?? 'http://localhost:4174' });

async function openAtWidth(page: import('@playwright/test').Page, width: number, height: number) {
  await page.setViewportSize({ width, height });
  await page.goto('/');
  await expect(page.locator('.app-frame')).toBeVisible();
}

async function horizontalOverflow(page: import('@playwright/test').Page): Promise<number> {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

// The page area (#app-page-area) is the scroller in the app frame (overflow: auto), so content that
// is too wide scrolls inside it and leaves the document's own scroll width at 0.
async function pageAreaOverflow(page: import('@playwright/test').Page): Promise<number> {
  return page.evaluate(() => {
    const area = document.querySelector('.app-page-area');
    if (area === null) throw new Error('no page area');
    return area.scrollWidth - area.clientWidth;
  });
}

// The start page replaces the rails too (W1.6 section 1), so both rails are hidden there. No document
// can be opened in these checks, so the rails are shown by setting the frame's data-rails, the way
// the app sets it once a document is open.
async function showRails(page: import('@playwright/test').Page) {
  await page.locator('.app-frame').evaluate((el) => el.setAttribute('data-rails', 'shown'));
}

// The start page widths of the #626 design (section 6): 1366, 1100, 800 and 390 px, the 200 %, 150 %
// and 125 % zoom widths of a 1366 px screen (683, 911, 1093), and the WCAG reflow width (320 px).
for (const [width, height] of [
  [1366, 768],
  [1100, 700],
  [1093, 614],
  [911, 512],
  [800, 1024],
  [683, 384],
  [390, 844],
  [320, 640],
] as const) {
  test(`start page at ${width} px: both rails hidden, no horizontal scroll`, async ({ page }) => {
    await openAtWidth(page, width, height);
    await expect(page.locator('.app-frame')).toHaveAttribute('data-rails', 'hidden');
    await expect(page.getByRole('toolbar', { name: 'Left panels' })).toBeHidden();
    // No right rail is rendered at any width (issue #827), so none is in the DOM.
    await expect(page.getByRole('toolbar', { name: 'Right panels' })).toHaveCount(0);
    expect(await horizontalOverflow(page)).toBe(0);
    expect(await pageAreaOverflow(page)).toBe(0);
  });
}

// Design section 6: at 768 px and wider the start column is centred in the window (its left and
// right gaps differ by less than a pixel), and it is the 45rem column (720 px at 16 px root size).
// Checking the width too means a collapsed column that happens to be centred does not pass.
for (const [width, height] of [
  [1366, 768],
  [1093, 614],
  [911, 512],
  [800, 1024],
] as const) {
  test(`start page at ${width} px: the column is centred in the window and 720 px wide`, async ({
    page,
  }) => {
    await openAtWidth(page, width, height);
    const column = await page.locator('.start-page').boundingBox();
    const windowWidth = await page.evaluate(() => document.documentElement.clientWidth);
    if (column === null) throw new Error('no start column');
    const leftGap = column.x;
    const rightGap = windowWidth - (column.x + column.width);
    expect(Math.abs(leftGap - rightGap)).toBeLessThan(1);
    expect(Math.abs(column.width - 720)).toBeLessThan(3);
  });
}

// Design section 6: below 768 px the Open file button fills the card's content width.
for (const [width, height] of [
  [683, 384],
  [390, 844],
  [320, 640],
] as const) {
  test(`start page at ${width} px: the Open file button is full width`, async ({ page }) => {
    await openAtWidth(page, width, height);
    const fill = await page.locator('.start-drop').evaluate((el) => {
      const style = getComputedStyle(el);
      return el.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    });
    const button = await page.locator('.start-open').boundingBox();
    expect(Math.abs((button?.width ?? 0) - fill)).toBeLessThan(1);
  });
}

// Design section 6: the hero logo is drawn from the 256 px image, so it stays sharp at 2x. The
// natural width must cover the 64 CSS px logo at device pixel ratio 2 (128 device px).
test.describe('start page logo at 2x', () => {
  test.use({ deviceScaleFactor: 2 });

  // naturalWidth alone does not depend on the device pixel ratio, so the rendered width is checked too:
  // 64 CSS px from 768 px, 48 CSS px below (the narrow rule in start.css).
  for (const [width, height, cssWidth] of [
    [1366, 768, 64],
    [390, 844, 48],
  ] as const) {
    test(`the hero logo has at least 128 px of image and renders ${cssWidth} CSS px at ${width} px`, async ({
      page,
    }) => {
      await openAtWidth(page, width, height);
      const logo = page.locator('.start-logo');
      await expect(logo).toBeVisible();
      const naturalWidth = await logo.evaluate(async (el) => {
        const image = el as HTMLImageElement;
        await image.decode();
        return image.naturalWidth;
      });
      expect(naturalWidth).toBeGreaterThanOrEqual(128);
      const box = await logo.boundingBox();
      expect(Math.abs((box?.width ?? 0) - cssWidth)).toBeLessThan(1);
    });
  }
});

test('phone width (390 px): no horizontal scroll, left panels rail hidden by the tier', async ({
  page,
}) => {
  await openAtWidth(page, 390, 844);
  await expect(page.locator('.app-frame')).toHaveAttribute('data-tier', 'phone');
  expect(await horizontalOverflow(page)).toBe(0);
  await showRails(page);
  await expect(page.getByRole('toolbar', { name: 'Left panels' })).toBeHidden();
  await expect(page.getByRole('toolbar', { name: 'Right panels' })).toHaveCount(0);
});

test('desktop width (1366 px): the left rail at its edge, no right rail, panels docked', async ({
  page,
}) => {
  await openAtWidth(page, 1366, 768);
  await expect(page.locator('.app-frame')).toHaveAttribute('data-tier', 'wide');
  await showRails(page);
  expect(await horizontalOverflow(page)).toBe(0);
  const left = page.getByRole('toolbar', { name: 'Left panels' });
  await expect(left).toBeVisible();
  await expect(page.getByRole('toolbar', { name: 'Right panels' })).toHaveCount(0);
  await expect(page.locator('.app-frame')).toHaveAttribute('data-left-rail', 'shown');
  // The left rail sits at the window's left edge, 48 px plus its 1 px border.
  const leftBox = await left.boundingBox();
  expect(leftBox?.x).toBeCloseTo(0, 0);
  expect(leftBox?.width).toBeCloseTo(49, 0);
  // The organizer (issue #827) is a button of the left rail.
  await expect(left.locator('button[data-panel="organizer"]')).toBeVisible();
});

test('medium width (1100 px): the left rail shows and no right rail is rendered', async ({
  page,
}) => {
  await openAtWidth(page, 1100, 700);
  await showRails(page);
  expect(await horizontalOverflow(page)).toBe(0);
  await expect(page.getByRole('toolbar', { name: 'Left panels' })).toBeVisible();
  await expect(page.getByRole('toolbar', { name: 'Right panels' })).toHaveCount(0);
});

// The left rail's panels, top to bottom (App.tsx renders them in this order).
const LEFT_RAIL_PANELS = [
  'pages',
  'bookmarks',
  'attachments',
  'layers',
  'redactions',
  'search',
  'comments',
  'organizer',
];

test('desktop width: the left rail holds eight panels, in order', async ({ page }) => {
  await openAtWidth(page, 1366, 768);
  await showRails(page);
  const buttons = page.getByRole('toolbar', { name: 'Left panels' }).locator('button');
  await expect(buttons).toHaveCount(LEFT_RAIL_PANELS.length);
  for (const [index, panel] of LEFT_RAIL_PANELS.entries()) {
    await expect(buttons.nth(index)).toHaveAttribute('data-panel', panel);
  }
});

test('tablet width (800 px): left rail shown, no horizontal scroll', async ({ page }) => {
  await openAtWidth(page, 800, 1024);
  await expect(page.locator('.app-frame')).toHaveAttribute('data-tier', 'tablet');
  await showRails(page);
  expect(await horizontalOverflow(page)).toBe(0);
  await expect(page.getByRole('toolbar', { name: 'Left panels' })).toBeVisible();
});

// The rail buttons show icons, with the name as the tooltip and for screen readers. At the real rail
// width each icon must sit inside its button and inside the rail, so no label is cut off.
test('desktop width: every left rail button fits its rail and shows its icon', async ({ page }) => {
  await openAtWidth(page, 1366, 768);
  await showRails(page);
  const rail = page.getByRole('toolbar', { name: 'Left panels' });
  const buttons = rail.locator('button');
  await expect(buttons).toHaveCount(LEFT_RAIL_PANELS.length);
  const railBox = await rail.boundingBox();
  // 48 px of rail plus its 1 px border.
  expect(railBox?.width).toBeCloseTo(49, 0);
  for (let i = 0; i < LEFT_RAIL_PANELS.length; i += 1) {
    const button = buttons.nth(i);
    const box = await button.boundingBox();
    expect(
      box && railBox && box.x >= railBox.x && box.x + box.width <= railBox.x + railBox.width,
    ).toBe(true);
    const icon = await button.locator('.rail-icon').boundingBox();
    expect(icon && box && icon.x >= box.x && icon.x + icon.width <= box.x + box.width).toBe(true);
    await expect(button.locator('.rail-icon')).toBeVisible();
    await expect(button).toHaveAttribute('title', /.+/);
  }
});

// W4.3c: the ribbon is full width; its tab row holds the app menu and the logo (#795). Above the tablet breakpoint it shows the
// tab list; below it, the collapsed form (one row of tabs, groups in popovers).
test('desktop width (1366 px): the ribbon is mounted with its tabs', async ({ page }) => {
  await openAtWidth(page, 1366, 768);
  const ribbon = page.locator('.app-frame-header .ribbon');
  await expect(ribbon).toBeVisible();
  await expect(ribbon.getByRole('tablist').getByRole('tab')).toHaveCount(7);
  await expect(ribbon.getByRole('tab', { name: 'Home' })).toBeVisible();
  expect(await horizontalOverflow(page)).toBe(0);
});

test('phone width (390 px): the ribbon shows the collapsed form, no horizontal page scroll', async ({
  page,
}) => {
  await openAtWidth(page, 390, 844);
  await expect(page.locator('.app-frame-header .ribbon-collapsed')).toBeVisible();
  await expect(page.getByRole('tablist', { name: 'Open documents' })).toHaveCount(0);
  await expect(
    page.locator('.app-frame-header .ribbon-collapsed > .ribbon-tabs > button'),
  ).toHaveCount(7);
  expect(await horizontalOverflow(page)).toBe(0);
});

// The phone header under a touch pointer (#849): the icons sit on one line, and the app menu scrolls
// in a short window instead of running off the bottom of it.
test.describe('mobile header under a touch pointer (#849)', () => {
  test.use({ hasTouch: true, isMobile: true });

  test('the menu, quick-access, search and Help icons share one centre line at 390 px', async ({
    page,
  }) => {
    await openAtWidth(page, 390, 844);
    const icons = page.locator(
      '.app-frame-header .app-menu-button svg, .app-frame-header .quick-access [data-command] svg, .app-frame-header .ribbon-search-button svg, .app-frame-header .ribbon-help svg',
    );
    const centres = await icons.evaluateAll((els) =>
      els
        .map((el) => el.getBoundingClientRect())
        .filter((r) => r.width > 0 && r.height > 0)
        .map((r) => r.y + r.height / 2),
    );
    expect(centres.length).toBeGreaterThanOrEqual(4);
    expect(Math.max(...centres) - Math.min(...centres)).toBeLessThanOrEqual(2);
  });

  test('the app menu scrolls in a 390 by 480 window and its bottom stays inside the window', async ({
    page,
  }) => {
    await openAtWidth(page, 390, 480);
    await page.getByRole('button', { name: 'Main menu' }).click();
    const popover = page.locator('.app-menu-popover');
    await expect(popover).toBeVisible();
    expect(await popover.evaluate((el) => getComputedStyle(el).overflowY)).toBe('auto');

    const metrics = await popover.evaluate((el) => ({
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      bottom: el.getBoundingClientRect().bottom,
    }));
    expect(metrics.scrollHeight).toBeGreaterThan(metrics.clientHeight);
    expect(metrics.bottom).toBeLessThanOrEqual(480);

    const before = await popover.evaluate((el) => el.scrollTop);
    await popover.evaluate((el) => {
      el.scrollTop = 40;
    });
    const after = await popover.evaluate((el) => el.scrollTop);
    expect(after).toBeGreaterThan(before);
  });
});

// An open right panel fills the full height of its region, and its list scrolls inside it. No
// document can be opened here (the engine assets are not staged), so the panel markup of the real
// components is put into the frame, and the real stylesheet measures it. This checks the CSS chain
// from the frame down to the list, which is what the panels depend on.
// `tallBlock` adds a block that is taller than the panel and is not the list (a status or form
// block in a real panel), to check that the panel body scrolls it.
async function mountPanel(page: import('@playwright/test').Page, tallBlock = false) {
  await page.evaluate((tall) => {
    // Built with createElement: the page enforces Trusted Types, so innerHTML is not allowed.
    const make = (tag: string, className = '', text = '') => {
      const el = document.createElement(tag);
      if (className !== '') el.className = className;
      if (text !== '') el.textContent = text;
      return el;
    };
    const body = document.querySelector('.app-frame-body');
    if (body === null) throw new Error('no frame');
    const panel = make('aside', 'app-panel app-panel-right');
    panel.setAttribute('aria-label', 'Test panel');
    const section = make('section', 'panel');
    const header = make('header', 'panel-header');
    header.append(make('button', 'panel-toggle', 'Pages'), make('button', 'panel-close', 'x'));
    const panelBody = make('div', 'panel-body');
    const list = make('div', 'thumbs-scroll panel-fill');
    const status = make('p', 'thumbs-status', 'Status');
    if (tall) {
      status.style.height = '1200px';
      panelBody.append(status, make('p', 'thumbs-status', 'Last line'));
    } else {
      panelBody.append(status, list);
      for (let i = 0; i < 200; i += 1) {
        const row = make('div');
        row.style.height = '120px';
        list.append(row);
      }
    }
    section.append(header, panelBody);
    panel.append(section);
    // The right panel sits after the page area in the body row (AppFrame), where the rail was.
    body.append(panel);
  }, tallBlock);
}

// The window cases: docked at the wide tier, docked at a short window, and the overlay state of the
// medium tier (the frame sets data-right-panel='overlay', and the panel floats over the page area).
const PANEL_CASES: readonly { name: string; width: number; height: number; overlay: boolean }[] = [
  { name: 'docked, 1366x768', width: 1366, height: 768, overlay: false },
  { name: 'docked, short window 1280x500', width: 1280, height: 500, overlay: false },
  { name: 'overlay, 1100x600', width: 1100, height: 600, overlay: true },
];

for (const { name, width, height, overlay } of PANEL_CASES) {
  test(`panel fills the window height and its list scrolls (${name})`, async ({ page }) => {
    await openAtWidth(page, width, height);
    await mountPanel(page);
    if (overlay) {
      await page
        .locator('.app-frame')
        .evaluate((el) => el.setAttribute('data-right-panel', 'overlay'));
    }
    const panel = page.locator('.app-panel-right');
    const list = page.locator('.app-panel-right .panel-fill');
    const viewport = page.viewportSize();
    const panelBox = await panel.boundingBox();
    const listBox = await list.boundingBox();
    if (panelBox === null || listBox === null || viewport === null) throw new Error('no boxes');
    // Without a document there is no status bar, so the window's bottom edge is the panel's.
    expect(Math.abs(panelBox.y + panelBox.height - viewport.height)).toBeLessThan(1);
    // The list reaches the panel's bottom edge less the body's bottom padding.
    const padding = await page
      .locator('.app-panel-right .panel-body')
      .evaluate((el) => parseFloat(getComputedStyle(el).paddingBottom));
    expect(
      Math.abs(listBox.y + listBox.height - (panelBox.y + panelBox.height - padding)),
    ).toBeLessThan(1.5);
    // The list is the scroller: it holds more than it shows.
    expect(await list.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  });
}

test('a tall block that is not the list scrolls in the panel body at 1280x500', async ({
  page,
}) => {
  await openAtWidth(page, 1280, 500);
  await mountPanel(page, true);
  const body = page.locator('.app-panel-right .panel-body');
  expect(await body.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  await body.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect(page.getByText('Last line')).toBeInViewport();
});

// W4.3a S2: the ribbon's form follows the width (W1.6 section 8). Collapsed at the tablet tier
// (768 to 1023 px), compact at the medium tier (1024 to 1279 px), full from 1280 px.
const RIBBON_FORMS: ReadonlyArray<[number, string]> = [
  [800, 'collapsed'],
  [1023, 'collapsed'],
  [1024, 'compact'],
  [1279, 'compact'],
  [1280, 'full'],
  [1366, 'full'],
];

for (const [width, form] of RIBBON_FORMS) {
  test(`ribbon at ${width} px takes the ${form} form`, async ({ page }) => {
    await openAtWidth(page, width, 768);
    await expect(page.locator('.app-frame-header .ribbon')).toHaveAttribute('data-form', form);
  });
}

for (const width of [390, 800, 1023, 1024, 1279, 1280]) {
  test(`ribbon forms at ${width} px: no horizontal page scroll`, async ({ page }) => {
    await openAtWidth(page, width, 768);
    expect(await horizontalOverflow(page)).toBe(0);
  });
}

// #795 slices 2a and 2b: the tab row holds the app menu, the logo and quick access, and the document
// strip sits under the ribbon panel. The targets are the design's (docs/design/795-top-chrome.md S2.2).
const CHROME_WIDTHS = [1366, 1280, 1100, 1024, 800, 390, 320];

// The app frame is overflow: hidden, so content wider than the frame never moves the document's
// scroll width. The frame's own scrollWidth still reports that content width, and the tab row is
// checked against the frame's right edge as well.
async function frameFit(
  page: import('@playwright/test').Page,
): Promise<{ frame: number; row: number }> {
  return page.evaluate(() => {
    const frame = document.querySelector<HTMLElement>('.app-frame');
    const row = document.querySelector<HTMLElement>(
      '.app-frame-header .ribbon-tabrow, .app-frame-header .ribbon-collapsed',
    );
    if (frame === null || row === null) throw new Error('no frame or tab row');
    return {
      frame: frame.scrollWidth - frame.clientWidth,
      row: row.getBoundingClientRect().right - frame.getBoundingClientRect().right,
    };
  });
}

// At phone width the tab buttons scroll inside their row (overflow-x auto), and the page does not.
async function expectPhoneTabsScrollInRow(page: import('@playwright/test').Page) {
  const tabs = await page
    .locator('.app-frame-header .ribbon-collapsed > .ribbon-tabs')
    .evaluate((el) => ({
      scrolls: el.scrollWidth > el.clientWidth,
      overflowX: getComputedStyle(el).overflowX,
    }));
  expect(tabs.scrolls || tabs.overflowX === 'auto').toBe(true);
  expect(await page.evaluate(() => window.scrollX)).toBe(0);
}

for (const width of CHROME_WIDTHS) {
  test(`tab row at ${width} px: the frame and the tab row fit, no horizontal page scroll on the start page`, async ({
    page,
  }) => {
    await openAtWidth(page, width, 768);
    expect(await horizontalOverflow(page)).toBe(0);
    const fit = await frameFit(page);
    expect(fit.frame).toBeLessThanOrEqual(0);
    expect(fit.row).toBeLessThanOrEqual(0.5);
    if (width === 390) await expectPhoneTabsScrollInRow(page);
  });
}

// The vertical centre of a box, for checking that controls share one row.
async function centreY(locator: import('@playwright/test').Locator): Promise<number> {
  const box = await locator.boundingBox();
  if (box === null) throw new Error('no box');
  return box.y + box.height / 2;
}

test('tab row at 1366 px: the menu button, the tabs and the caret share one row', async ({
  page,
}) => {
  await openAtWidth(page, 1366, 768);
  const tabs = page.locator('.app-frame-header .ribbon-tabrow .ribbon-tabs');
  const menu = page.locator('.app-frame-header .ribbon-tabrow .app-menu-button');
  const caret = page.locator('.app-frame-header .ribbon-chevron');
  const row = await centreY(tabs);
  expect(Math.abs((await centreY(menu)) - row)).toBeLessThanOrEqual(4);
  expect(Math.abs((await centreY(caret)) - row)).toBeLessThanOrEqual(4);
});

test('tab row: the logo shows at 1366 px and is hidden at 1100 px', async ({ page }) => {
  await openAtWidth(page, 1366, 768);
  const logo = page.locator('.app-frame-header .ribbon-start .brand-logo');
  await expect(logo).toBeVisible();
  await expect(logo).toHaveAttribute('alt', 'Elanero logo');
  await page.setViewportSize({ width: 1100, height: 768 });
  await expect(logo).toBeHidden();
});

test('tab row: at 390 px the tabs take a second line below the app menu', async ({ page }) => {
  await openAtWidth(page, 390, 844);
  const menu = page.locator('.app-frame-header .ribbon-collapsed .app-menu-button');
  const tabs = page.locator('.app-frame-header .ribbon-collapsed > .ribbon-tabs');
  const menuBox = await menu.boundingBox();
  const tabsBox = await tabs.boundingBox();
  if (menuBox === null || tabsBox === null) throw new Error('no box');
  expect(tabsBox.y).toBeGreaterThanOrEqual(menuBox.y + menuBox.height - 1);
});

test('tab row at a fine pointer: the controls are at least 24 px square', async ({ page }) => {
  await openAtWidth(page, 1366, 768);
  const controls = page.locator(
    '.app-frame-header .ribbon-tabrow :is(.app-menu-button, .ribbon-chevron, .ribbon-help, .quick-access [data-command])',
  );
  const count = await controls.count();
  expect(count).toBeGreaterThan(0);
  for (let i = 0; i < count; i++) {
    const box = await controls.nth(i).boundingBox();
    expect(box?.width ?? 0).toBeGreaterThanOrEqual(24);
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(24);
  }
});

// The header's height on the start page (no strip): the full ribbon at most 108 px, and 32 px once
// Ctrl+F1 collapses it. The strip is not checked here: it needs a document.
test('header height on the start page: full ribbon at most 108 px, collapsed at most 32 px', async ({
  page,
}) => {
  await openAtWidth(page, 1366, 768);
  const header = page.locator('.app-frame-header');
  expect((await header.boundingBox())?.height ?? 999).toBeLessThanOrEqual(108);
  await page.keyboard.press('Control+F1');
  await expect(page.locator('.app-frame-header .ribbon-tabrow')).toBeVisible();
  await expect(page.locator('.app-frame-header .ribbon-panel')).toHaveCount(0);
  expect((await header.boundingBox())?.height ?? 999).toBeLessThanOrEqual(32);
});

// W4.2a S7a: the document tabs sit in the strip under the ribbon, and below 1024 px they are a drop-down
// (#795). Opening
// a document needs the staged engine (scripts/stage_engine_assets.mjs), so the check skips without it.
const ENGINE_STAGED = existsSync(
  fileURLToPath(new URL('../public/engine-assets/pyodide.mjs', import.meta.url)),
);

const ONE_PAGE_PDF =
  '%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n' +
  '2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n' +
  '3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >> endobj\n' +
  'trailer << /Root 1 0 R >>\n%%EOF\n';

test.describe('document tabs in the document strip', () => {
  test.skip(
    !ENGINE_STAGED,
    'engine assets are not staged (scripts/stage_engine_assets.mjs); not run',
  );

  test('tabs are in the strip at 1366 px, and a drop-down at 800 px with no horizontal scroll', async ({
    page,
  }) => {
    await openAtWidth(page, 1366, 768);
    await page
      .locator('input[type="file"]')
      .first()
      .setInputFiles({
        name: 'layout.pdf',
        mimeType: 'application/pdf',
        buffer: Buffer.from(ONE_PAGE_PDF),
      });
    await expect(page.getByRole('tab', { name: /layout\.pdf/ })).toBeVisible({ timeout: 180_000 });
    const tablist = page.getByRole('tablist', { name: 'Open documents' });
    await expect(tablist).toHaveCount(1);
    // The strip is under the ribbon panel: the tabs start at or below the ribbon's tab row.
    const row = (await page.locator('.app-frame-header .ribbon-tabrow').boundingBox())!;
    const rowBottom = row.y + row.height;
    expect((await tablist.boundingBox())!.y).toBeGreaterThanOrEqual(rowBottom);

    await page.setViewportSize({ width: 800, height: 1024 });
    await expect(page.locator('.app-frame')).toHaveAttribute('data-tier', 'tablet');
    await expect(page.getByRole('tablist', { name: 'Open documents' })).toHaveCount(0);
    await expect(page.locator('.app-frame-header .doc-tabs-menu-button')).toContainText(
      'layout.pdf',
    );
    expect(await horizontalOverflow(page)).toBe(0);
  });

  // The design's height targets with one document open (S2.2): the frame's header is the tab row,
  // the ribbon panel and the strip. Estimated from the CSS; the web-e2e run measures them for real.
  test('header height with a document: at most 136 px full, 110 px compact, 60 px collapsed', async ({
    page,
  }) => {
    await openAtWidth(page, 1366, 768);
    await page
      .locator('input[type="file"]')
      .first()
      .setInputFiles({
        name: 'height.pdf',
        mimeType: 'application/pdf',
        buffer: Buffer.from(ONE_PAGE_PDF),
      });
    await expect(page.getByRole('tab', { name: /height\.pdf/ })).toBeVisible({ timeout: 180_000 });
    const header = page.locator('.app-frame-header');
    const height = async () => (await header.boundingBox())?.height ?? 999;
    // expect.poll retries: a resize re-renders the ribbon after setViewportSize resolves, so a
    // single read can still see the previous form's height.
    await expect.poll(height).toBeLessThanOrEqual(136);
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect.poll(height).toBeLessThanOrEqual(136);
    await page.setViewportSize({ width: 1100, height: 768 });
    await expect.poll(height).toBeLessThanOrEqual(110);
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.keyboard.press('Control+F1');
    await expect.poll(height).toBeLessThanOrEqual(60);
  });
});

// S2.4: the same width loop with one document open, so the document's controls are in the row too.
// The pill shows once the page is drawn, which is when the engine has opened the file.
test.describe('tab row with a document open (#795)', () => {
  test.skip(
    !ENGINE_STAGED,
    'engine assets are not staged (scripts/stage_engine_assets.mjs); not run',
  );

  for (const width of CHROME_WIDTHS) {
    test(`tab row at ${width} px with a document open: the frame and the tab row fit, no horizontal page scroll`, async ({
      page,
    }) => {
      await openAtWidth(page, width, 768);
      await page
        .locator('input[type="file"]')
        .first()
        .setInputFiles({
          name: `chrome-${width}.pdf`,
          mimeType: 'application/pdf',
          buffer: Buffer.from(ONE_PAGE_PDF),
        });
      await expect(page.locator('.doc-status-jump input')).toBeVisible({ timeout: 180_000 });
      const fit = await frameFit(page);
      expect(fit.frame).toBeLessThanOrEqual(0);
      expect(fit.row).toBeLessThanOrEqual(0.5);
      expect(await horizontalOverflow(page)).toBe(0);
      if (width === 390) await expectPhoneTabsScrollInRow(page);
    });
  }
});

// The status bar holds the page and zoom controls (#808 slice 1). At a fine pointer it is 29 px
// tall, with every control at least 24 px square on one row. Under a touch pointer its controls are
// 44 px. At a phone width it wraps, and nothing scrolls.
test.describe('status bar size (#808)', () => {
  test.skip(
    !ENGINE_STAGED,
    'engine assets are not staged (scripts/stage_engine_assets.mjs); not run',
  );

  async function openOneDocument(
    page: import('@playwright/test').Page,
    width: number,
    height: number,
  ): Promise<void> {
    await openAtWidth(page, width, height);
    await page
      .locator('input[type="file"]')
      .first()
      .setInputFiles({
        name: 'status.pdf',
        mimeType: 'application/pdf',
        buffer: Buffer.from(ONE_PAGE_PDF),
      });
    await expect(page.locator('.doc-status-jump input')).toBeVisible({ timeout: 180_000 });
  }

  async function controlBoxes(page: import('@playwright/test').Page) {
    return page
      .locator('.doc-status-controls button, .doc-status-controls input')
      .evaluateAll((els) =>
        els.map((el) => {
          const r = el.getBoundingClientRect();
          return { x: r.x, y: r.y, w: r.width, h: r.height };
        }),
      );
  }

  for (const [width, height] of [
    [1366, 768],
    [390, 844],
  ] as const) {
    test(`status bar at ${width} px: visible, no horizontal page scroll`, async ({ page }) => {
      await openOneDocument(page, width, height);
      expect(await horizontalOverflow(page)).toBe(0);
      if (width !== 1366) return;

      const bar = await page.locator('.app-frame-status').boundingBox();
      if (bar === null) throw new Error('no status bar');
      expect(Math.abs(bar.height - 29)).toBeLessThanOrEqual(1);

      const controls = await controlBoxes(page);
      const first = controls[0];
      if (first === undefined) throw new Error('no status bar controls');
      for (const box of controls) {
        expect(box.w).toBeGreaterThanOrEqual(24);
        expect(box.h).toBeGreaterThanOrEqual(24);
        expect(Math.abs(box.y - first.y)).toBeLessThanOrEqual(1);
      }
    });
  }

  // WCAG reflow width: the bar stays inside the viewport, and the zoom group does not run past the
  // frame's right edge (the page error and the zoom error are kept inside the frame too).
  test('status bar at 320 px with a document open: inside the viewport, zoom group inside the frame', async ({
    page,
  }) => {
    await openOneDocument(page, 320, 768);
    expect(await horizontalOverflow(page)).toBe(0);

    const bar = await page.locator('.app-frame-status').boundingBox();
    if (bar === null) throw new Error('no status bar');
    expect(bar.x).toBeGreaterThanOrEqual(0);
    expect(bar.x + bar.width).toBeLessThanOrEqual(320);

    const frame = await page.locator('.app-frame').boundingBox();
    if (frame === null) throw new Error('no app frame');
    const zoomGroup = await page.locator('.doc-status-group').last().boundingBox();
    if (zoomGroup === null) throw new Error('no zoom group');
    expect(zoomGroup.x + zoomGroup.width).toBeLessThanOrEqual(frame.x + frame.width);
  });

  test.describe('under a touch pointer', () => {
    test.use({ hasTouch: true, isMobile: true });

    test('status bar at 1366 by 768: one row of 44 px controls, the bar at most 50 px', async ({
      page,
    }) => {
      await openOneDocument(page, 1366, 768);
      const bar = await page.locator('.app-frame-status').boundingBox();
      if (bar === null) throw new Error('no status bar');
      expect(bar.height).toBeLessThanOrEqual(50);
      for (const box of await controlBoxes(page)) {
        expect(box.w).toBeGreaterThanOrEqual(44);
        expect(box.h).toBeGreaterThanOrEqual(44);
      }
    });

    test('status bar at 390 by 844: one row, the bar at most 50 px, fit and presets hidden, no horizontal scroll', async ({
      page,
    }) => {
      await openOneDocument(page, 390, 844);
      expect(await horizontalOverflow(page)).toBe(0);
      const bar = await page.locator('.app-frame-status').boundingBox();
      if (bar === null) throw new Error('no status bar');
      expect(bar.height).toBeLessThanOrEqual(50);

      // The two fit buttons and the presets toggle are hidden at phone width (they stay in View).
      await expect(page.locator('.doc-status-fit')).toHaveCount(2);
      for (const fit of await page.locator('.doc-status-fit').all()) {
        await expect(fit).toBeHidden();
      }
      await expect(page.locator('.doc-status-presets-toggle')).toHaveCount(1);
      await expect(page.locator('.doc-status-presets-toggle')).toBeHidden();

      // The hidden buttons have no box, so only the visible controls are in the row. The minimum
      // makes a missing bar fail instead of passing with a single visible control.
      const controls = (await controlBoxes(page)).filter((box) => box.w > 0);
      expect(controls.length).toBeGreaterThanOrEqual(5);
      const first = controls[0];
      if (first === undefined) throw new Error('no status bar controls');
      for (const box of controls) {
        expect(Math.abs(box.y - first.y)).toBeLessThanOrEqual(2);
      }
    });
  });
});
