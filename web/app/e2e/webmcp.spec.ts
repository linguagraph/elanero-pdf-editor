// The WebMCP browser check (M5.2d, docs/mcp/design/m5.md section 8 and E15). It probes
// document.modelContext first and skips with a reason when the Chromium build lacks it, so a skip is
// never read as a pass: the PR records the manual Chrome check instead. The launch argument is the
// one that exposed document.modelContext in the bundled Chromium 159 (checked by a probe, not a
// documented WebMCP switch; design section 2 found none confirmed). WEBMCP_CHROMIUM_ARGS
// (space-separated) replaces it. The app runs as it ships (the production build on port 4174), as
// the other app-level specs do.
import { expect, type Page, test } from '@playwright/test';
import { openApp, openPdf, STAGED } from './features/support';

const DEFAULT_WEBMCP_ARGS = '--enable-experimental-web-platform-features';
const WEBMCP_ARGS = (process.env.WEBMCP_CHROMIUM_ARGS ?? DEFAULT_WEBMCP_ARGS)
  .split(/\s+/)
  .filter(Boolean);
const SKIP_REASON = 'WebMCP is not available in this Chromium build';
const DIALOG_TITLE = 'An agent wants to change this document';

test.use({
  baseURL: process.env.E2E_APP_URL ?? 'http://localhost:4174',
  launchOptions: { args: WEBMCP_ARGS },
});

// A one-page PDF, 300 by 200 points (landscape), with one line of text the get_text call must return.
const PDF_BYTES = (() => {
  const stream = 'BT /F1 24 Tf 20 100 Td (WebMCP round trip) Tj ET';
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>',
    `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ];
  const body = objects.map((object, index) => `${index + 1} 0 obj\n${object}\nendobj\n`).join('');
  return Buffer.from(`%PDF-1.4\n${body}trailer\n<< /Root 1 0 R /Size 6 >>\n%%EOF\n`, 'latin1');
})();

interface Reply {
  ok: boolean;
  error?: { code: string; message: string };
  [key: string]: unknown;
}

// Whether the page offers the WebMCP surface: document.modelContext with registerTool, as detect.ts reads it.
async function hasModelContext(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const context = (document as unknown as { modelContext?: { registerTool?: unknown } })
      .modelContext;
    return (
      typeof context === 'object' && context !== null && typeof context.registerTool === 'function'
    );
  });
}

// Runs one registered tool by name and returns its JSON reply. The tool object comes from getTools(),
// since executeTool takes the tool (the spec's signature, design section 2).
async function callTool(page: Page, name: string, input: object): Promise<Reply> {
  const text = await page.evaluate(
    async ({ name, input }) => {
      type Context = {
        getTools(): Promise<{ name: string }[]>;
        executeTool(
          tool: unknown,
          input: unknown,
          options: { signal: AbortSignal },
        ): Promise<string>;
      };
      const context = (document as unknown as { modelContext: Context }).modelContext;
      const tool = (await context.getTools()).find((candidate) => candidate.name === name);
      if (tool === undefined) throw new Error(`tool ${name} is not registered`);
      return context.executeTool(tool, input, { signal: new AbortController().signal });
    },
    { name, input },
  );
  return JSON.parse(text) as Reply;
}

// The shape of the first page's canvas: the engine redraws it, so a 90 degree turn swaps the sides.
async function firstPageShape(page: Page): Promise<string> {
  return page.evaluate(() => {
    const canvas = document.querySelector<HTMLCanvasElement>(
      '[data-page="0"] canvas.doc-page-canvas',
    );
    if (!canvas || canvas.width === 0) return 'none';
    return canvas.width > canvas.height ? 'landscape' : 'portrait';
  });
}

// The tools this spec calls. The app registers them at start-up, so this check needs no engine assets.
const CALLED_TOOLS = ['list_documents', 'get_text', 'pages_rotate', 'undo', 'pages_delete'];

test('the page registers the WebMCP tools the spec calls', async ({ page }) => {
  await page.goto('/');
  test.skip(!(await hasModelContext(page)), SKIP_REASON);
  await expect
    .poll(
      () =>
        page.evaluate(async () => {
          const context = (
            document as unknown as { modelContext: { getTools(): Promise<{ name: string }[]> } }
          ).modelContext;
          return (await context.getTools()).map((tool) => tool.name);
        }),
      { timeout: 60_000 },
    )
    .toEqual(expect.arrayContaining(CALLED_TOOLS));
});

test('WebMCP tools read, rotate, undo, and decline a delete', async ({ page }) => {
  await page.goto('/');
  const available = await hasModelContext(page);
  test.skip(!available, SKIP_REASON);
  test.skip(!STAGED, 'the engine assets are not staged: run scripts/stage_engine_assets.mjs');

  await openApp(page);
  await openPdf(page, 'webmcp.pdf', PDF_BYTES);

  const listed = await callTool(page, 'list_documents', {});
  expect(listed.ok).toBe(true);
  const documents = listed.documents as { doc: string; file_name: string; pages: number }[];
  const doc = documents.find((entry) => entry.file_name === 'webmcp.pdf')?.doc;
  if (doc === undefined) throw new Error('list_documents does not list the opened PDF');

  const text = await callTool(page, 'get_text', { doc, pages: [0] });
  expect(text.ok).toBe(true);
  expect(JSON.stringify(text)).toContain('WebMCP round trip');

  await expect.poll(() => firstPageShape(page)).toBe('landscape');
  const rotated = await callTool(page, 'pages_rotate', { doc, pages: [0], delta: 90 });
  expect(rotated.ok).toBe(true);
  await expect.poll(() => firstPageShape(page)).toBe('portrait');

  const undone = await callTool(page, 'undo', { doc });
  expect(undone.ok).toBe(true);
  await expect.poll(() => firstPageShape(page)).toBe('landscape');

  // The delete asks the user first; Cancel gives USER_DECLINED and the page count stays the same.
  const declined = callTool(page, 'pages_delete', { doc, pages: [0] });
  const dialog = page.getByRole('dialog', { name: DIALOG_TITLE });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
  const reply = await declined;
  expect(reply.ok).toBe(false);
  expect(reply.error?.code).toBe('USER_DECLINED');

  const after = await callTool(page, 'list_documents', {});
  const pagesAfter = (after.documents as { file_name: string; pages: number }[]).find(
    (entry) => entry.file_name === 'webmcp.pdf',
  )?.pages;
  expect(pagesAfter).toBe(1);
});
