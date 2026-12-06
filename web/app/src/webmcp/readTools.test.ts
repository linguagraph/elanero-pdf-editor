import { afterEach, describe, expect, it } from 'vitest';
import { type PageRpc, setTabSession } from '../engine/engineConnection';
import type { DocumentTab, TabState } from '../tabs/tabState';
import { type ModelContextLike, type WebMcpTool } from './detect';
import { encodeCursor } from './cursor';
import { UNTRUSTED } from './readTools';
import { startWebMcp } from './register';

type Answer = (params: Record<string, unknown>) => unknown;

// A fake page RPC: each method answers from a table and every call is logged in order.
function fakeRpc(answers: Record<string, Answer>, log: string[] = []): PageRpc {
  const rpc = {
    async call(method: string, params: Record<string, unknown>) {
      log.push(method);
      const answer = answers[method];
      if (answer === undefined) throw new Error(`no fake answer for ${method}`);
      return answer(params);
    },
    async *chunked(method: string, params: Record<string, unknown>) {
      log.push(method);
      const answer = answers[method];
      if (answer === undefined) throw new Error(`no fake answer for ${method}`);
      for (const slice of answer(params) as unknown[]) yield slice;
    },
  };
  return rpc as unknown as PageRpc;
}

function tabOf(
  id: number,
  handle: string,
  pages: number,
  extra: Partial<DocumentTab> = {},
): DocumentTab {
  return {
    id,
    name: `file${id}.pdf`,
    dirty: false,
    handle,
    pages,
    encrypted: false,
    signed: false,
    contentEdit: true,
    canUndo: false,
    canRedo: false,
    history: 0,
    busy: false,
    restored: false,
    ...extra,
  };
}

interface Harness {
  readonly call: (name: string, args: Record<string, unknown>) => Promise<Record<string, unknown>>;
  readonly tools: Map<string, WebMcpTool>;
}

let tabs: TabState = { tabs: [], activeId: null, nextId: 1 };

// Registers the tools on a fake model context, with the tab state the test sets up.
function harness(): Harness {
  const tools = new Map<string, WebMcpTool>();
  const context: ModelContextLike = {
    registerTool(tool) {
      tools.set(tool.name, tool);
    },
  };
  const doc = { modelContext: context } as unknown as Document;
  startWebMcp({ tabs: () => tabs }, doc);
  return {
    tools,
    async call(name, args) {
      const tool = tools.get(name);
      if (tool === undefined) throw new Error(`no tool ${name}`);
      const reply = await tool.execute(args, { signal: new AbortController().signal });
      return JSON.parse(reply) as Record<string, unknown>;
    },
  };
}

const openSession = (id: number, handle: string, rpc: PageRpc): void =>
  setTabSession(id, { rpc, handle });

afterEach(() => {
  setTabSession(1, null);
  setTabSession(2, null);
  setTabSession(3, null);
  tabs = { tabs: [], activeId: null, nextId: 1 };
});

describe('list_documents', () => {
  it('lists every open tab with its handle and the active flag', async () => {
    tabs = {
      tabs: [tabOf(1, 'doc_a', 3, { dirty: true }), tabOf(2, 'doc_b', 7)],
      activeId: 2,
      nextId: 3,
    };
    const { call } = harness();
    const reply = await call('list_documents', {});
    expect(reply).toEqual({
      ok: true,
      documents: [
        { doc: 'doc_a', file_name: 'file1.pdf', pages: 3, dirty: true, active: false },
        { doc: 'doc_b', file_name: 'file2.pdf', pages: 7, dirty: false, active: true },
      ],
    });
  });
});

describe('document resolution', () => {
  it('refuses an unknown handle with UNKNOWN_HANDLE', async () => {
    tabs = { tabs: [tabOf(1, 'doc_a', 1)], activeId: 1, nextId: 2 };
    const { call } = harness();
    const reply = await call('get_metadata', { doc: 'doc_zzz' });
    expect(reply).toEqual({
      ok: false,
      error: { code: 'UNKNOWN_HANDLE', message: 'no open document has this doc handle' },
    });
  });

  it('refuses a tab with no engine session with ENGINE_NOT_READY', async () => {
    tabs = { tabs: [tabOf(2, 'doc_b', 1)], activeId: 2, nextId: 3 };
    const { call } = harness();
    const reply = await call('get_metadata', { doc: 'doc_b' });
    expect(reply.error).toMatchObject({ code: 'ENGINE_NOT_READY' });
  });
});

describe('get_page_info', () => {
  it('pages through 250 pages in windows of 200, and resumes from the cursor', async () => {
    const sizes = Array.from({ length: 250 }, () => ({ width: 612, height: 792, rotation: 0 }));
    const rpc = fakeRpc({ 'session.pages': () => ({ pages: sizes, labels: [] }) });
    tabs = { tabs: [tabOf(1, 'doc_a', 250)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const first = await call('get_page_info', { doc: 'doc_a' });
    expect(first.pages).toHaveLength(200);
    expect(first.untrusted).toBe(UNTRUSTED);
    const second = await call('get_page_info', { doc: 'doc_a', cursor: first.nextCursor });
    expect(second.pages).toHaveLength(50);
    expect(second).not.toHaveProperty('nextCursor');
  });

  it('refuses a page index outside the document with INVALID_ARGS', async () => {
    const rpc = fakeRpc({
      'session.pages': () => ({ pages: [{ width: 1, height: 1, rotation: 0 }], labels: [] }),
    });
    tabs = { tabs: [tabOf(1, 'doc_a', 1)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const reply = await call('get_page_info', { doc: 'doc_a', pages: [4] });
    expect(reply.error).toMatchObject({ code: 'INVALID_ARGS' });
  });
});

describe('get_text', () => {
  it('cuts at 50,000 characters and resumes inside the cut page', async () => {
    const pageText: Record<number, string> = {
      0: 'a'.repeat(30_000),
      1: 'b'.repeat(30_000),
      2: 'c'.repeat(30_000),
    };
    const rpc = fakeRpc({ 'text.layer': (params) => ({ text: pageText[params.page as number] }) });
    tabs = { tabs: [tabOf(1, 'doc_a', 3)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const first = await call('get_text', { doc: 'doc_a' });
    const firstBlocks = first.document_text as { index: number; text: string }[];
    expect(firstBlocks.map((block) => block.text.length)).toEqual([30_000, 20_000]);
    expect(first.truncated).toBe(true);
    const second = await call('get_text', { doc: 'doc_a', cursor: first.nextCursor });
    const secondBlocks = second.document_text as { index: number; text: string }[];
    expect(secondBlocks.map((block) => [block.index, block.text.length])).toEqual([
      [1, 10_000],
      [2, 30_000],
    ]);
    expect(second).not.toHaveProperty('nextCursor');
  });

  it('refuses a cursor from before an edit with STALE_CURSOR', async () => {
    const rpc = fakeRpc({ 'text.layer': () => ({ text: 'x'.repeat(60_000) }) });
    tabs = { tabs: [tabOf(1, 'doc_a', 2, { history: 4 })], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const first = await call('get_text', { doc: 'doc_a' });
    expect(first.nextCursor).toBeTypeOf('string');
    tabs = { tabs: [tabOf(1, 'doc_a', 2, { history: 5 })], activeId: 1, nextId: 2 };
    const reply = await call('get_text', { doc: 'doc_a', cursor: first.nextCursor });
    expect(reply.error).toMatchObject({ code: 'STALE_CURSOR' });
  });

  it('refuses a cursor that belongs to another tool with INVALID_ARGS', async () => {
    const rpc = fakeRpc({ 'text.layer': () => ({ text: 'x'.repeat(60_000) }) });
    tabs = { tabs: [tabOf(1, 'doc_a', 2)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const foreign = encodeCursor({ tool: 'search', handle: 'doc_a', history: 0 }, { i: 1, o: 0 });
    const reply = await call('get_text', { doc: 'doc_a', cursor: foreign });
    expect(reply.error).toMatchObject({ code: 'INVALID_ARGS' });
  });
});

describe('search', () => {
  it('collects the hits of every slice, keeps the requested pages, and is literal', async () => {
    const log: string[] = [];
    const rpc = fakeRpc(
      {
        'text.search': () => [
          {
            hits: [{ page: 0, text: 'cat', context: 'a cat', quads: [] }],
            cursor: 'k',
            done: false,
          },
          { hits: [{ page: 2, text: 'cat', context: 'cat', quads: [] }], cursor: null, done: true },
        ],
      },
      log,
    );
    tabs = { tabs: [tabOf(1, 'doc_a', 3)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const reply = await call('search', { doc: 'doc_a', query: 'cat', pages: [0, 2] });
    expect(reply.hits).toEqual([
      { index: 0, text: 'cat', context: 'a cat', quads: [] },
      { index: 2, text: 'cat', context: 'cat', quads: [] },
    ]);
    expect(log).toEqual(['text.search']);
  });

  it('refuses an empty query with INVALID_ARGS', async () => {
    tabs = { tabs: [tabOf(1, 'doc_a', 1)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', fakeRpc({}));
    const { call } = harness();
    const reply = await call('search', { doc: 'doc_a', query: '' });
    expect(reply.error).toMatchObject({ code: 'INVALID_ARGS' });
  });
});

describe('the read tools', () => {
  it('get_metadata maps the document info and marks the reply as untrusted', async () => {
    const info = {
      title: 'T',
      author: 'A',
      subject: '',
      keywords: '',
      creator: 'C',
      producer: 'P',
      creation_date: 'd1',
      mod_date: 'd2',
      pdf_version: '1.7',
      page_count: 2,
      has_signatures: false,
      is_tagged: true,
      encrypted: false,
    };
    tabs = { tabs: [tabOf(1, 'doc_a', 2)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', fakeRpc({ 'session.info': () => info }));
    const { call } = harness();
    const reply = await call('get_metadata', { doc: 'doc_a' });
    expect(reply).toMatchObject({
      ok: true,
      untrusted: UNTRUSTED,
      document_metadata: { title: 'T', created: 'd1', modified: 'd2' },
      pages: 2,
      is_tagged: true,
    });
  });

  it('list_page_objects refuses a page the document does not have', async () => {
    tabs = { tabs: [tabOf(1, 'doc_a', 2)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', fakeRpc({}));
    const { call } = harness();
    const reply = await call('list_page_objects', { doc: 'doc_a', page: 5 });
    expect(reply.error).toMatchObject({ code: 'INVALID_ARGS' });
  });

  it('serves one call at a time: a second call starts after the first has settled', async () => {
    const order: string[] = [];
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const rpc = fakeRpc({
      'session.info': async () => {
        order.push('start');
        await gate;
        order.push('end');
        return {
          page_count: 1,
          title: '',
          author: '',
          subject: '',
          keywords: '',
          creator: '',
          producer: '',
          creation_date: '',
          mod_date: '',
          pdf_version: '',
          has_signatures: false,
          is_tagged: false,
          encrypted: false,
        };
      },
    });
    tabs = { tabs: [tabOf(1, 'doc_a', 1)], activeId: 1, nextId: 2 };
    openSession(1, 'doc_a', rpc);
    const { call } = harness();
    const first = call('get_metadata', { doc: 'doc_a' });
    const second = call('get_metadata', { doc: 'doc_a' });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(order).toEqual(['start']);
    release();
    await Promise.all([first, second]);
    expect(order).toEqual(['start', 'end', 'start', 'end']);
  });
});
