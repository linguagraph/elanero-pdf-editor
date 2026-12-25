import { afterEach, describe, expect, it } from 'vitest';
import { type PageRpc, setTabSession } from '../engine/engineConnection';
import type { DocumentTab, TabState } from '../tabs/tabState';
import { type ModelContextLike, type WebMcpTool } from './detect';
import { encodeCursor } from './cursor';
import { UNTRUSTED } from './readTools';
import { startWebMcp } from './register';

type Answer = (params: Record<string, unknown>) => unknown;

// Engine handles as the registry issues them: 32 hex characters. The tools show them as doc_<handle>.
const HA = '0123456789abcdef0123456789abcdef';
const HB = 'fedcba9876543210fedcba9876543210';
const HZ = 'a1b2c3d4e5f60718293a4b5c6d7e8f90';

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
      tabs: [tabOf(1, HA, 3, { dirty: true }), tabOf(2, HB, 7)],
      activeId: 2,
      nextId: 3,
    };
    const { call } = harness();
    const reply = await call('list_documents', {});
    expect(reply).toEqual({
      ok: true,
      documents: [
        { doc: `doc_${HA}`, file_name: 'file1.pdf', pages: 3, dirty: true, active: false },
        { doc: `doc_${HB}`, file_name: 'file2.pdf', pages: 7, dirty: false, active: true },
      ],
    });
  });
});

describe('document resolution', () => {
  it('refuses an unknown handle with UNKNOWN_HANDLE', async () => {
    tabs = { tabs: [tabOf(1, HA, 1)], activeId: 1, nextId: 2 };
    const { call } = harness();
    const reply = await call('get_metadata', { doc: `doc_${HZ}` });
    expect(reply).toEqual({
      ok: false,
      error: { code: 'UNKNOWN_HANDLE', message: 'no open document has this doc handle' },
    });
  });

  it('refuses a bare handle without the doc_ prefix with INVALID_ARGS', async () => {
    tabs = { tabs: [tabOf(1, HA, 1)], activeId: 1, nextId: 2 };
    openSession(1, HA, fakeRpc({ 'session.info': () => ({}) }));
    const { call } = harness();
    const reply = await call('get_metadata', { doc: HA });
    expect(reply.error).toMatchObject({ code: 'INVALID_ARGS', message: 'doc' });
  });

  it('refuses a tab with no engine session with ENGINE_NOT_READY', async () => {
    tabs = { tabs: [tabOf(2, HB, 1)], activeId: 2, nextId: 3 };
    const { call } = harness();
    const reply = await call('get_metadata', { doc: `doc_${HB}` });
    expect(reply.error).toMatchObject({ code: 'ENGINE_NOT_READY' });
  });
});

describe('get_page_info', () => {
  it('pages through 250 pages in windows of 200, and resumes from the cursor', async () => {
    const sizes = Array.from({ length: 250 }, () => ({ width: 612, height: 792, rotation: 0 }));
    const rpc = fakeRpc({ 'session.pages': () => ({ pages: sizes, labels: [] }) });
    tabs = { tabs: [tabOf(1, HA, 250)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const first = await call('get_page_info', { doc: `doc_${HA}` });
    expect(first.pages).toHaveLength(200);
    expect(first.untrusted).toBe(UNTRUSTED);
    const second = await call('get_page_info', { doc: `doc_${HA}`, cursor: first.nextCursor });
    expect(second.pages).toHaveLength(50);
    expect(second).not.toHaveProperty('nextCursor');
  });

  it('refuses a page index outside the document with INVALID_ARGS', async () => {
    const rpc = fakeRpc({
      'session.pages': () => ({ pages: [{ width: 1, height: 1, rotation: 0 }], labels: [] }),
    });
    tabs = { tabs: [tabOf(1, HA, 1)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const reply = await call('get_page_info', { doc: `doc_${HA}`, pages: [4] });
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
    tabs = { tabs: [tabOf(1, HA, 3)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const first = await call('get_text', { doc: `doc_${HA}` });
    const firstBlocks = first.document_text as { index: number; text: string }[];
    expect(firstBlocks.map((block) => block.text.length)).toEqual([30_000, 20_000]);
    expect(first.truncated).toBe(true);
    const second = await call('get_text', { doc: `doc_${HA}`, cursor: first.nextCursor });
    const secondBlocks = second.document_text as { index: number; text: string }[];
    expect(secondBlocks.map((block) => [block.index, block.text.length])).toEqual([
      [1, 10_000],
      [2, 30_000],
    ]);
    expect(second).not.toHaveProperty('nextCursor');
  });

  it('refuses a cursor from before an edit with STALE_CURSOR', async () => {
    const rpc = fakeRpc({ 'text.layer': () => ({ text: 'x'.repeat(60_000) }) });
    tabs = { tabs: [tabOf(1, HA, 2, { history: 4 })], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const first = await call('get_text', { doc: `doc_${HA}` });
    expect(first.nextCursor).toBeTypeOf('string');
    tabs = { tabs: [tabOf(1, HA, 2, { history: 5 })], activeId: 1, nextId: 2 };
    const reply = await call('get_text', { doc: `doc_${HA}`, cursor: first.nextCursor });
    expect(reply.error).toMatchObject({ code: 'STALE_CURSOR' });
  });

  it('refuses a cursor that belongs to another tool with INVALID_ARGS', async () => {
    const rpc = fakeRpc({ 'text.layer': () => ({ text: 'x'.repeat(60_000) }) });
    tabs = { tabs: [tabOf(1, HA, 2)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const foreign = encodeCursor({ tool: 'search', handle: HA, history: 0 }, { i: 1, o: 0 });
    const reply = await call('get_text', { doc: `doc_${HA}`, cursor: foreign });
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
            skipped_pages: [],
          },
          {
            hits: [{ page: 2, text: 'cat', context: 'cat', quads: [] }],
            cursor: null,
            done: true,
            skipped_pages: [],
          },
        ],
      },
      log,
    );
    tabs = { tabs: [tabOf(1, HA, 3)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const reply = await call('search', { doc: `doc_${HA}`, query: 'cat', pages: [0, 2] });
    expect(reply.hits).toEqual([
      { index: 0, text: 'cat', context: 'a cat', quads: [] },
      { index: 2, text: 'cat', context: 'cat', quads: [] },
    ]);
    expect(log).toEqual(['text.search']);
  });

  it('passes the pages it did not search through, for the pages the call covers', async () => {
    const rpc = fakeRpc(
      {
        'text.search': () => [
          { hits: [], cursor: 'k', done: false, skipped_pages: [0, 1] },
          { hits: [], cursor: null, done: true, skipped_pages: [3] },
        ],
      },
      [],
    );
    tabs = { tabs: [tabOf(1, HA, 4)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const reply = await call('search', { doc: `doc_${HA}`, query: 'cat', pages: [1, 2, 3] });
    expect(reply.hits).toEqual([]);
    expect(reply.skipped_pages).toEqual([1, 3]);
  });

  it('stops the walk once it holds the cursor window plus one hit, and pages on from there', async () => {
    // 1000 slices of 50 hits. A walk that reads the whole document pulls all 1000.
    let pulled = 0;
    const rpc = {
      async *chunked() {
        for (let slice = 0; slice < 1000; slice += 1) {
          pulled += 1;
          yield {
            hits: Array.from({ length: 50 }, (_, n) => ({
              page: 0,
              text: 'cat',
              context: `cat ${slice * 50 + n}`,
              quads: [],
            })),
            cursor: null,
            done: slice === 999,
            skipped_pages: [],
          };
        }
      },
    } as unknown as PageRpc;
    tabs = { tabs: [tabOf(1, HA, 1)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const first = await call('search', { doc: `doc_${HA}`, query: 'cat' });
    expect(first.hits).toHaveLength(200);
    expect(first.nextCursor).toBeDefined();
    expect(pulled).toBe(5); // 250 hits: the window of 200 plus one, in five slices
    pulled = 0;
    const second = await call('search', {
      doc: `doc_${HA}`,
      query: 'cat',
      cursor: first.nextCursor,
    });
    expect(second.hits).toHaveLength(200);
    expect((second.hits as { context: string }[])[0]).toMatchObject({ context: 'cat 200' });
    expect(second.nextCursor).toBeDefined();
    expect(pulled).toBe(9); // 401 hits needed, in nine slices of 50
  });

  it('refuses an empty query with INVALID_ARGS', async () => {
    tabs = { tabs: [tabOf(1, HA, 1)], activeId: 1, nextId: 2 };
    openSession(1, HA, fakeRpc({}));
    const { call } = harness();
    const reply = await call('search', { doc: `doc_${HA}`, query: '' });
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
      has_forms: true,
      encrypted: false,
    };
    tabs = { tabs: [tabOf(1, HA, 2)], activeId: 1, nextId: 2 };
    openSession(1, HA, fakeRpc({ 'session.info': () => info }));
    const { call } = harness();
    const reply = await call('get_metadata', { doc: `doc_${HA}` });
    expect(reply).toMatchObject({
      ok: true,
      untrusted: UNTRUSTED,
      document_metadata: { title: 'T', created: 'd1', modified: 'd2' },
      pages: 2,
      has_forms: true,
      is_tagged: true,
    });
  });

  it('list_page_objects refuses a page the document does not have', async () => {
    tabs = { tabs: [tabOf(1, HA, 2)], activeId: 1, nextId: 2 };
    openSession(1, HA, fakeRpc({}));
    const { call } = harness();
    const reply = await call('list_page_objects', { doc: `doc_${HA}`, page: 5 });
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
    tabs = { tabs: [tabOf(1, HA, 1)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    const { call } = harness();
    const first = call('get_metadata', { doc: `doc_${HA}` });
    const second = call('get_metadata', { doc: `doc_${HA}` });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(order).toEqual(['start']);
    release();
    await Promise.all([first, second]);
    expect(order).toEqual(['start', 'end', 'start', 'end']);
  });
});

describe('the per-call result budget', () => {
  const entry = (title: string, page: number) => ({ level: 0, title, page });
  const outlineRpc = (entries: unknown[]) => fakeRpc({ 'session.outline': () => ({ entries }) });
  const walk = async (call: Harness['call'], first: Record<string, unknown>) => {
    const replies: Record<string, unknown>[] = [first];
    let reply = first;
    while (typeof reply.nextCursor === 'string') {
      reply = await call('get_outline', { doc: `doc_${HA}`, cursor: reply.nextCursor });
      replies.push(reply);
    }
    return replies;
  };

  it('keeps each call within 50,000 characters of compact JSON and walks every row once', async () => {
    const entries = Array.from({ length: 300 }, (_, n) => entry(`${n}`.padEnd(2_000, 'x'), n));
    tabs = { tabs: [tabOf(1, HA, 300)], activeId: 1, nextId: 2 };
    openSession(1, HA, outlineRpc(entries));
    const { call } = harness();
    const replies = await walk(call, await call('get_outline', { doc: `doc_${HA}` }));
    for (const reply of replies) {
      expect(JSON.stringify(reply.outline).length).toBeLessThanOrEqual(50_000);
    }
    const rows = replies.flatMap((reply) => reply.outline as { index: number }[]);
    expect(rows.map((row) => row.index)).toEqual(entries.map((_, n) => n));
    expect(replies.length).toBeGreaterThan(1);
  });

  it('cuts a title too long for the budget, so the rows of one call still fit', async () => {
    // A string is cut to 1,024 characters before the budget measures it (B2b), so no one title can
    // take a call on its own; the first-row rule still guards a row that is larger some other way.
    const huge = entry('h'.repeat(60_000), 0);
    tabs = { tabs: [tabOf(1, HA, 2)], activeId: 1, nextId: 2 };
    openSession(1, HA, outlineRpc([huge, entry('after', 1)]));
    const { call } = harness();
    const first = await call('get_outline', { doc: `doc_${HA}` });
    expect(first.outline).toHaveLength(2);
    expect(first).not.toHaveProperty('nextCursor');
    expect((first.outline as { title: string }[])[0]?.title).toHaveLength(1_024);
  });

  it('sets nextCursor only when rows were cut, and keeps the row cap for short rows', async () => {
    const entries = Array.from({ length: 500 }, (_, n) => entry('short', n));
    tabs = { tabs: [tabOf(1, HA, 500)], activeId: 1, nextId: 2 };
    openSession(1, HA, outlineRpc(entries));
    const { call } = harness();
    const first = await call('get_outline', { doc: `doc_${HA}` });
    expect(first.outline).toHaveLength(200);
    const second = await call('get_outline', { doc: `doc_${HA}`, cursor: first.nextCursor });
    expect(second.outline).toHaveLength(200);
    const third = await call('get_outline', { doc: `doc_${HA}`, cursor: second.nextCursor });
    expect(third.outline).toHaveLength(100);
    expect(third).not.toHaveProperty('nextCursor');
  });

  it('counts the escaped size of control characters', async () => {
    const controls = '\u0001'.repeat(1_024);
    tabs = { tabs: [tabOf(1, HA, 100)], activeId: 1, nextId: 2 };
    const entries = Array.from({ length: 100 }, (_, n) => entry(controls, n));
    openSession(1, HA, outlineRpc(entries));
    const { call } = harness();
    const first = await call('get_outline', { doc: `doc_${HA}` });
    // Each row serialises to about 6,200 characters, so eight rows fit within 50,000.
    expect(JSON.stringify(first.outline).length).toBeLessThanOrEqual(50_000);
    expect(first.outline).toHaveLength(8);
  });
});

describe('the document strings cut at 1,024 characters', () => {
  const FIELD_LIMIT = 1_024;
  const rect = { x0: 0, y0: 0, x1: 1, y1: 1 };
  const comment = (name: string, contents: string, extra: Record<string, unknown> = {}) => ({
    page: 0,
    name,
    type: 'Text',
    author: 'Author',
    contents,
    subject: '',
    created: null,
    modified: null,
    state: 'None',
    locked: false,
    rect,
    ...extra,
  });
  const thread = (name: string, contents: string, replies: unknown[] = []) => ({
    comment: comment(name, contents),
    replies,
    status: 'None',
  });
  const oneDoc = (rpc: PageRpc, pages = 1) => {
    tabs = { tabs: [tabOf(1, HA, pages)], activeId: 1, nextId: 2 };
    openSession(1, HA, rpc);
    return harness().call;
  };

  it('cuts a page label, flags it, and leaves a string of exactly the limit alone', async () => {
    const pages = [
      { width: 1, height: 1, rotation: 0 },
      { width: 1, height: 1, rotation: 0 },
    ];
    const labels = ['L'.repeat(5_000), 'L'.repeat(FIELD_LIMIT)];
    const call = oneDoc(fakeRpc({ 'session.pages': () => ({ pages, labels }) }), 2);
    const reply = await call('get_page_info', { doc: `doc_${HA}` });
    const [cut, exact] = reply.pages as Record<string, unknown>[];
    expect(cut?.label).toBe('L'.repeat(FIELD_LIMIT));
    expect(cut?.truncated).toEqual(['label']);
    expect(exact?.label).toBe('L'.repeat(FIELD_LIMIT));
    expect(exact).not.toHaveProperty('truncated');
  });

  it('counts code points, so a surrogate pair is never split', async () => {
    const emoji = '\u{1F600}'.repeat(FIELD_LIMIT + 1);
    const call = oneDoc(
      fakeRpc({ 'session.outline': () => ({ entries: [{ level: 0, title: emoji, page: 0 }] }) }),
    );
    const reply = await call('get_outline', { doc: `doc_${HA}` });
    const [row] = reply.outline as { title: string; truncated: string[] }[];
    expect(Array.from(row?.title ?? '')).toHaveLength(FIELD_LIMIT);
    expect(row?.title).toBe('\u{1F600}'.repeat(FIELD_LIMIT));
    expect(row?.truncated).toEqual(['title']);
  });

  it('cuts the search hit text and context and names both', async () => {
    const big = 'c'.repeat(3_000);
    const rpc = fakeRpc({
      'text.search': () => [
        {
          hits: [{ page: 0, text: big, context: big, quads: [] }],
          cursor: null,
          done: true,
          skipped_pages: [],
        },
      ],
    });
    const call = oneDoc(rpc);
    const reply = await call('search', { doc: `doc_${HA}`, query: 'c' });
    expect(reply.hits).toEqual([
      {
        index: 0,
        text: 'c'.repeat(FIELD_LIMIT),
        context: 'c'.repeat(FIELD_LIMIT),
        quads: [],
        truncated: ['text', 'context'],
      },
    ]);
  });

  it('cuts the comment and reply strings in a thread, and names them on the object that holds them', async () => {
    const long = 'a'.repeat(5_000);
    const rpc = fakeRpc({
      'comments.list': () => ({
        threads: [
          {
            comment: comment('root', long, { subject: long }),
            replies: [comment('r1', 'short'), comment('r2', long, { author: long })],
            status: 'None',
          },
        ],
        truncated: false,
      }),
    });
    const call = oneDoc(rpc);
    const reply = await call('list_annotations', { doc: `doc_${HA}` });
    const [row] = reply.annotations as {
      comment: Record<string, unknown>;
      replies: Record<string, unknown>[];
      replies_truncated?: boolean;
    }[];
    expect(row?.comment.contents).toBe('a'.repeat(FIELD_LIMIT));
    expect(row?.comment.subject).toBe('a'.repeat(FIELD_LIMIT));
    expect(row?.comment.truncated).toEqual(['subject', 'contents']);
    expect(row?.replies[0]).not.toHaveProperty('truncated');
    expect(row?.replies[1]).toMatchObject({ truncated: ['author', 'contents'] });
    expect(row?.replies[1]?.contents).toBe('a'.repeat(FIELD_LIMIT));
    expect(row).not.toHaveProperty('replies_truncated');
  });

  it('keeps a cut value as the prefix of the full one, so a host can match it back', async () => {
    const full = Array.from({ length: 1_500 }, (_, n) => String.fromCharCode(0x41 + (n % 26))).join(
      '',
    );
    const call = oneDoc(
      fakeRpc({
        'comments.list': () => ({ threads: [thread('root', full)], truncated: false }),
      }),
    );
    const reply = await call('list_annotations', { doc: `doc_${HA}` });
    const [row] = reply.annotations as { comment: { contents: string } }[];
    expect(full.startsWith(row?.comment.contents ?? '')).toBe(true);
    expect(row?.comment.contents).toHaveLength(FIELD_LIMIT);
  });

  it('caps a thread with 2,000 replies within the budget, keeps the oldest, and says so', async () => {
    const replies = Array.from({ length: 2_000 }, (_, n) =>
      comment(`r${n}`, `reply ${n} `.padEnd(120, 'r')),
    );
    const call = oneDoc(
      fakeRpc({
        'comments.list': () => ({ threads: [thread('root', 'hi', replies)], truncated: false }),
      }),
    );
    const reply = await call('list_annotations', { doc: `doc_${HA}` });
    const [row] = reply.annotations as {
      replies: { contents: string }[];
      replies_truncated: boolean;
    }[];
    expect(row?.replies_truncated).toBe(true);
    expect(row?.replies.length).toBeGreaterThan(0);
    expect(row?.replies.length).toBeLessThan(2_000);
    expect(row?.replies[0]?.contents.startsWith('reply 0 ')).toBe(true);
    expect(JSON.stringify(reply.annotations).length).toBeLessThanOrEqual(50_000);
    expect(reply).not.toHaveProperty('nextCursor');
  });

  it('keeps every reply of a thread that is exactly at the budget, and cuts one a character over', async () => {
    // Fillers of 100 characters, then a last reply whose contents set the exact size of the row.
    const fillers = (n: number) =>
      Array.from({ length: n }, (_, k) => comment(`f${k}`, 'x'.repeat(100)));
    const rowSize = (replies: unknown[]) =>
      JSON.stringify({ comment: comment('root', 'hi'), replies, status: 'None' }).length;
    const last = (k: number) => comment('last', 'x'.repeat(k));
    let n = 0;
    while (rowSize([...fillers(n + 1), last(0)]) <= 50_000) n += 1;
    const exact = 50_000 - rowSize([...fillers(n), last(0)]);
    expect(exact).toBeLessThan(FIELD_LIMIT);
    const replyTruncated = async (k: number) => {
      const call = oneDoc(
        fakeRpc({
          'comments.list': () => ({
            threads: [thread('root', 'hi', [...fillers(n), last(k)])],
            truncated: false,
          }),
        }),
      );
      return call('list_annotations', { doc: `doc_${HA}` });
    };
    const fits = await replyTruncated(exact);
    const [row] = fits.annotations as Record<string, unknown>[];
    expect(JSON.stringify(row).length).toBe(50_000);
    expect(row).not.toHaveProperty('replies_truncated');
    expect((row?.replies as unknown[]).length).toBe(n + 1);
    const over = await replyTruncated(exact + 1);
    const [cut] = over.annotations as { replies: unknown[]; replies_truncated?: boolean }[];
    expect(cut?.replies_truncated).toBe(true);
    expect(cut?.replies).toHaveLength(n);
  });

  it('pins the list_annotations top-level truncated flag as a boolean beside the annotations', async () => {
    const replies = [thread('root', 'a')];
    const reply = async (truncated: boolean) =>
      oneDoc(fakeRpc({ 'comments.list': () => ({ threads: replies, truncated }) }))(
        'list_annotations',
        { doc: `doc_${HA}` },
      );
    const clear = await reply(false);
    expect(clear.truncated).toBe(false);
    expect(Array.isArray(clear.annotations)).toBe(true);
    const cut = await reply(true);
    expect(cut.truncated).toBe(true);
    expect(cut).not.toHaveProperty('nextCursor');
  });

  it('walks 300 long-comment threads in calls within the budget, each thread once, in order', async () => {
    const threads = Array.from({ length: 300 }, (_, n) =>
      thread(`t${n}`, 'x'.repeat(2_000) + `${n}`),
    );
    const call = oneDoc(fakeRpc({ 'comments.list': () => ({ threads, truncated: false }) }));
    const seen: string[] = [];
    let reply = await call('list_annotations', { doc: `doc_${HA}` });
    for (;;) {
      expect(JSON.stringify(reply.annotations).length).toBeLessThanOrEqual(50_000);
      const rows = reply.annotations as { comment: { name: string } }[];
      seen.push(...rows.map((row) => row.comment.name));
      if (typeof reply.nextCursor !== 'string') break;
      reply = await call('list_annotations', { doc: `doc_${HA}`, cursor: reply.nextCursor });
    }
    expect(seen).toEqual(threads.map((_, n) => `t${n}`));
  });

  it('cuts the redaction mark, object, attachment and metadata strings', async () => {
    const big = 'm'.repeat(3_000);
    const rpc = fakeRpc({
      'redaction.list': () => ({
        marks: [{ page: 0, name: big, overlay_text: big, contents: big, author: big, rect }],
        truncated: false,
      }),
      'content.objects': () => ({
        revision: 1,
        objects: [{ type: 'text', key: 'k', bbox: rect, text: big }],
        truncated: false,
      }),
      'attachments.list': () => ({
        entries: [{ name: big, filename: big, size: 1, description: big }],
      }),
      'session.info': () => ({
        title: big,
        author: 'short',
        subject: '',
        keywords: '',
        creator: '',
        producer: '',
        creation_date: '',
        mod_date: '',
        pdf_version: '1.7',
        page_count: 1,
        has_signatures: false,
        is_tagged: false,
        has_forms: false,
        encrypted: false,
      }),
    });
    const call = oneDoc(rpc);
    const marks = await call('list_redaction_marks', { doc: `doc_${HA}` });
    expect(marks.marks).toEqual([
      {
        page: 0,
        name: 'm'.repeat(FIELD_LIMIT),
        overlay_text: 'm'.repeat(FIELD_LIMIT),
        contents: 'm'.repeat(FIELD_LIMIT),
        author: 'm'.repeat(FIELD_LIMIT),
        rect,
        truncated: ['name', 'overlay_text', 'contents', 'author'],
      },
    ]);
    const objects = await call('list_page_objects', { doc: `doc_${HA}`, page: 0 });
    expect(objects.objects).toEqual([
      {
        type: 'text',
        key: 'k',
        bbox: rect,
        text: 'm'.repeat(FIELD_LIMIT),
        truncated: ['text'],
      },
    ]);
    const attachments = await call('list_attachments', { doc: `doc_${HA}` });
    expect(attachments.attachments).toEqual([
      {
        name: 'm'.repeat(FIELD_LIMIT),
        filename: 'm'.repeat(FIELD_LIMIT),
        size: 1,
        description: 'm'.repeat(FIELD_LIMIT),
        truncated: ['name', 'filename', 'description'],
      },
    ]);
    const info = await call('get_metadata', { doc: `doc_${HA}` });
    expect(info.document_metadata).toMatchObject({
      title: 'm'.repeat(FIELD_LIMIT),
      author: 'short',
    });
    expect(info.truncated).toEqual(['title']);
  });

  it('leaves get_metadata with an empty truncated list when nothing was cut', async () => {
    const call = oneDoc(
      fakeRpc({
        'session.info': () => ({
          title: 'T',
          author: '',
          subject: '',
          keywords: '',
          creator: '',
          producer: '',
          creation_date: '',
          mod_date: '',
          pdf_version: '1.7',
          page_count: 1,
          has_signatures: false,
          is_tagged: false,
          has_forms: false,
          encrypted: false,
        }),
      }),
    );
    const info = await call('get_metadata', { doc: `doc_${HA}` });
    expect(info.truncated).toEqual([]);
  });
});
