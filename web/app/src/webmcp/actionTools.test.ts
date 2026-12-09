import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { type ActionJobDeps, ActionJobCancelled, runActionJob } from '../actionJob/actionJob';
import { offerUndo } from '../feedback/undoToast';
import { type PageRpc, setTabSession } from '../engine/engineConnection';
import { RpcError } from '../rpc/client';
import type { DocumentTab, TabState } from '../tabs/tabState';
import { pendingConfirm } from './agentConfirm';
import { type EditChange, type EditHooks } from './actionTools';
import { type ModelContextLike, type WebMcpTool } from './detect';
import { startWebMcp } from './register';

vi.mock('../actionJob/actionJob', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../actionJob/actionJob')>()),
  runActionJob: vi.fn(),
}));
vi.mock('../feedback/undoToast', () => ({ offerUndo: vi.fn() }));

const HA = '0123456789abcdef0123456789abcdef';

type Answer = (params: Record<string, unknown>) => unknown;

// A fake engine RPC: each method answers from a table, and every call is logged in order.
function fakeRpc(answers: Record<string, Answer>, log: string[]): PageRpc {
  const rpc = {
    async call(method: string, params: Record<string, unknown>) {
      log.push(method);
      const answer = answers[method];
      if (answer === undefined) throw new Error(`no fake answer for ${method}`);
      return answer(params);
    },
  };
  return rpc as unknown as PageRpc;
}

const RUN_OK = {
  label: 'Rotate pages',
  executed: true,
  value: null,
  changed: { revisions: { 0: 2 }, changes: [{ kind: 'content', pages: [0] }] },
  state: { history: 5 },
};

function tab(extra: Partial<DocumentTab> = {}): DocumentTab {
  return {
    id: 1,
    name: 'report.pdf',
    dirty: false,
    handle: HA,
    pages: 3,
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

let tabs: TabState = { tabs: [], activeId: null, nextId: 2 };
let log: string[] = [];
let hooks: EditHooks;
let jobDeps: ActionJobDeps;
let afterEdit: (tabId: number, change: EditChange) => void;

// Registers the tools on a fake model context. Returns the tools by name.
function harness(answers: Record<string, Answer>): {
  tools: Map<string, WebMcpTool>;
  call: (
    name: string,
    args: Record<string, unknown>,
    signal?: AbortSignal,
  ) => Promise<Record<string, unknown>>;
} {
  setTabSession(1, { rpc: fakeRpc(answers, log), handle: HA });
  const tools = new Map<string, WebMcpTool>();
  const context: ModelContextLike = {
    registerTool(tool) {
      tools.set(tool.name, tool);
    },
  };
  startWebMcp({ tabs: () => tabs, edits: () => hooks }, {
    modelContext: context,
  } as unknown as Document);
  return {
    tools,
    async call(name, args, signal = new AbortController().signal) {
      const tool = tools.get(name);
      if (tool === undefined) throw new Error(`no tool ${name}`);
      return JSON.parse(await tool.execute({ doc: `doc_${HA}`, ...args }, { signal })) as Record<
        string,
        unknown
      >;
    },
  };
}

const AVAILABLE = {
  names: [
    'pages.rotate',
    'pages.delete',
    'document.sanitize',
    'annotations.create',
    'redaction.mark',
  ],
};

beforeEach(() => {
  log = [];
  tabs = { tabs: [tab()], activeId: 1, nextId: 2 };
  jobDeps = { engine: { call: vi.fn() }, startWorker: vi.fn() } as unknown as ActionJobDeps;
  afterEdit = vi.fn();
  hooks = { jobs: () => jobDeps, afterEdit: (tabId, change) => afterEdit(tabId, change) };
  vi.mocked(offerUndo).mockClear();
  vi.mocked(runActionJob).mockReset();
});

afterEach(() => {
  setTabSession(1, null);
  delete (document as unknown as { visibilityState?: string }).visibilityState;
});

describe('action tools', () => {
  it('runs the action with its fixed defaults and the agent arguments, without doc', async () => {
    const { call } = harness({
      'actions.available': () => AVAILABLE,
      'actions.run': () => RUN_OK,
    });
    const reply = await call('pages_rotate', { pages: [0], angle: 90 });
    expect(reply).toMatchObject({ ok: true, executed: true, label: 'Rotate pages' });
    expect(log).toEqual(['actions.available', 'actions.run']);
  });

  it('sends the action name and the arguments, with the defaults overridden by the agent', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    await call('pages_rotate', { pages: [1], angle: 90 });
    expect(run).toHaveBeenCalledWith({
      handle: HA,
      name: 'pages.rotate',
      args: { pages: [1], angle: 90 },
    });
  });

  it('sends the fixed fields of a tool as defaults', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    await call('redaction_mark', { pages: [0] });
    const [params] = run.mock.calls[0] as unknown as [{ args: Record<string, unknown> }];
    expect(params.args).toMatchObject({ pages: [0], label: 'Mark for Redaction' });
  });

  it('refuses NOT_SUPPORTED when the action is not available on the document', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => ({ names: [] }), 'actions.run': run });
    const reply = await call('pages_rotate', { pages: [0] });
    expect(reply).toEqual({
      ok: false,
      error: { code: 'NOT_SUPPORTED', message: 'this action does not apply to this document' },
    });
    expect(run).not.toHaveBeenCalled();
  });

  it('offers one undo toast and redraws once per edit', async () => {
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': () => RUN_OK });
    await call('pages_rotate', { pages: [0] });
    expect(offerUndo).toHaveBeenCalledTimes(1);
    expect(vi.mocked(offerUndo).mock.calls[0]?.[0]).toBe('info');
    expect(vi.mocked(offerUndo).mock.calls[0]?.[1]).toBe('Agent: Rotate pages');
    expect(afterEdit).toHaveBeenCalledTimes(1);
    expect(afterEdit).toHaveBeenCalledWith(1, { changed: RUN_OK.changed, done: true });
  });

  it('shows no toast and changes nothing when the action found nothing to do', async () => {
    const { call } = harness({
      'actions.available': () => AVAILABLE,
      'actions.run': () => ({ ...RUN_OK, executed: false }),
    });
    expect(await call('pages_rotate', { pages: [0] })).toEqual({ ok: true, executed: false });
    expect(offerUndo).not.toHaveBeenCalled();
    expect(afterEdit).not.toHaveBeenCalled();
  });

  it('keeps the engine refusal code, with a fixed message', async () => {
    const { call } = harness({
      'actions.available': () => AVAILABLE,
      'actions.run': () => {
        throw new RpcError('BUSY', 'a secret detail from the engine');
      },
    });
    expect(await call('pages_rotate', { pages: [0] })).toEqual({
      ok: false,
      error: { code: 'BUSY', message: 'the engine refused the action' },
    });
  });

  it('refuses BUSY while a task holds the document', async () => {
    tabs = { tabs: [tab({ busy: true })], activeId: 1, nextId: 2 };
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    expect((await call('pages_rotate', { pages: [0] })).error).toMatchObject({ code: 'BUSY' });
    expect(run).not.toHaveBeenCalled();
  });

  it('does not register the edit tools without hooks', () => {
    setTabSession(1, { rpc: fakeRpc({}, log), handle: HA });
    const tools = new Map<string, WebMcpTool>();
    const context: ModelContextLike = {
      registerTool(tool) {
        tools.set(tool.name, tool);
      },
    };
    startWebMcp({ tabs: () => tabs }, { modelContext: context } as unknown as Document);
    expect(tools.has('pages_rotate')).toBe(false);
  });
});

describe('destructive action tools', () => {
  it('runs after the user allows it', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    const pending = call('pages_delete', { pages: [2] });
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    expect(pendingConfirm()).toMatchObject({
      action: 'Delete pages',
      pages: [2],
      tabIsActive: true,
    });
    pendingConfirm()?.answer(true);
    expect(await pending).toMatchObject({ ok: true, executed: true });
    expect(run).toHaveBeenCalledTimes(1);
  });

  it('declines with no change when the user cancels', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    const pending = call('pages_delete', { pages: [2] });
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    pendingConfirm()?.answer(false);
    expect(await pending).toEqual({
      ok: false,
      error: { code: 'USER_DECLINED', message: 'the user did not allow the change' },
    });
    expect(run).not.toHaveBeenCalled();
    expect(offerUndo).not.toHaveBeenCalled();
  });

  it('declines at once when the tab is hidden', async () => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    expect(await call('pages_delete', { pages: [0] })).toEqual({
      ok: false,
      error: { code: 'USER_DECLINED', message: 'The tab is not visible.' },
    });
    expect(pendingConfirm()).toBeNull();
    expect(run).not.toHaveBeenCalled();
  });

  it('names the tab when it is not the active one', async () => {
    tabs = {
      tabs: [tab(), tab({ id: 2, name: 'other.pdf', handle: 'b'.repeat(32) })],
      activeId: 2,
      nextId: 3,
    };
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': () => RUN_OK });
    const pending = call('pages_delete', { pages: [0] });
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    expect(pendingConfirm()).toMatchObject({ tab: 'report.pdf', tabIsActive: false });
    pendingConfirm()?.answer(false);
    await pending;
  });

  it('declines when the call is aborted while the dialog is open', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    const controller = new AbortController();
    const pending = call('pages_delete', { pages: [0] }, controller.signal);
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    controller.abort();
    expect((await pending).error).toMatchObject({ code: 'USER_DECLINED' });
    expect(pendingConfirm()).toBeNull();
    expect(run).not.toHaveBeenCalled();
  });
});

describe('long action tools', () => {
  it('runs the job with the tool signal, and reports its result with one undo toast', async () => {
    vi.mocked(runActionJob).mockResolvedValue({
      label: 'Sanitize document',
      changed: null,
      value: null,
      history: 7,
    });
    const { call } = harness({ 'actions.available': () => AVAILABLE });
    const controller = new AbortController();
    const pending = call('document_sanitize', {}, controller.signal);
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    pendingConfirm()?.answer(true);
    const reply = await pending;
    expect(reply).toMatchObject({ ok: true, executed: true, label: 'Sanitize document' });
    expect(runActionJob).toHaveBeenCalledWith(
      jobDeps,
      HA,
      'document.sanitize',
      {},
      [],
      controller.signal,
    );
    expect(offerUndo).toHaveBeenCalledTimes(1);
    expect(afterEdit).toHaveBeenCalledWith(1, { changed: null, done: true });
  });

  it('reports CANCELLED when its signal aborts the job', async () => {
    vi.mocked(runActionJob).mockImplementation(
      (_deps, _handle, _name, _args, _buffers, signal) =>
        new Promise((_resolve, reject) => {
          signal?.addEventListener('abort', () => reject(new Error('cancelled')));
        }),
    );
    const { call } = harness({ 'actions.available': () => AVAILABLE });
    const controller = new AbortController();
    const pending = call('document_sanitize', {}, controller.signal);
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    pendingConfirm()?.answer(true);
    await vi.waitFor(() => expect(runActionJob).toHaveBeenCalled());
    controller.abort();
    expect((await pending).error).toMatchObject({ code: 'CANCELLED' });
    expect(offerUndo).not.toHaveBeenCalled();
  });

  it('refuses ENGINE_NOT_READY when the engine has no client yet', async () => {
    hooks = { jobs: () => null, afterEdit };
    const { call } = harness({ 'actions.available': () => AVAILABLE });
    expect((await call('document_sanitize', {})).error).toMatchObject({
      code: 'ENGINE_NOT_READY',
    });
    expect(runActionJob).not.toHaveBeenCalled();
  });
});

describe('undo and redo', () => {
  it('undo reuses the engine history with no guard, and redraws the tab', async () => {
    const undo = vi.fn(() => ({
      done: true,
      label: 'Rotate pages',
      changed: null,
      state: { history: 4 },
    }));
    const { call } = harness({ 'actions.undo': undo });
    expect(await call('undo', {})).toEqual({ ok: true, done: true });
    expect(undo).toHaveBeenCalledWith({ handle: HA, expect_history: null });
    expect(afterEdit).toHaveBeenCalledWith(1, { changed: null, done: true });
  });

  it('redo runs the engine redo', async () => {
    const redo = vi.fn(() => ({ done: false, label: '', changed: null, state: { history: 4 } }));
    const { call } = harness({ 'actions.redo': redo });
    expect(await call('redo', {})).toEqual({ ok: true, done: false });
    expect(redo).toHaveBeenCalledWith({ handle: HA });
    expect(afterEdit).not.toHaveBeenCalled();
  });
});

describe('cancellation', () => {
  it('an abort between Allow and the run applies nothing', async () => {
    const run = vi.fn(() => RUN_OK);
    const { call } = harness({ 'actions.available': () => AVAILABLE, 'actions.run': run });
    const controller = new AbortController();
    const pending = call('pages_delete', { pages: [0] }, controller.signal);
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    pendingConfirm()?.answer(true);
    controller.abort();
    expect((await pending).error).toMatchObject({ code: 'CANCELLED' });
    expect(run).not.toHaveBeenCalled();
    expect(offerUndo).not.toHaveBeenCalled();
  });

  it('the job bar Cancel (no abort of the call) reports CANCELLED, not INTERNAL', async () => {
    vi.mocked(runActionJob).mockRejectedValue(new ActionJobCancelled());
    const { call } = harness({ 'actions.available': () => AVAILABLE });
    const pending = call('document_sanitize', {});
    await vi.waitFor(() => expect(pendingConfirm()).not.toBeNull());
    pendingConfirm()?.answer(true);
    expect((await pending).error).toMatchObject({ code: 'CANCELLED' });
    expect(offerUndo).not.toHaveBeenCalled();
  });
});
