import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createEngineLoadStore, type LoadState } from '../feedback/engineLoad';
import type { CallResult } from './loader';
import {
  createEngineConnection,
  type EngineSession,
  getTabSession,
  setTabSession,
} from './engineConnection';
import { LOAD_TIMEOUT_MS } from './loadTimeout';
import type { Stage } from './protocol';
import type { StartOptions, WorkerClient } from './start';

interface PendingCall {
  readonly request: string;
  resolve(result: CallResult): void;
  reject(error: Error): void;
}

// A worker stand-in: the test emits stage events and answers or fails each call.
class FakeWorker implements WorkerClient {
  private listener: ((stage: Stage) => void) | undefined;
  readonly pending: PendingCall[] = [];
  readonly terminate = vi.fn<() => void>();

  call(request: string): Promise<CallResult> {
    return new Promise<CallResult>((resolve, reject) => {
      this.pending.push({ request, resolve, reject });
    });
  }

  onStage(listener: (stage: Stage) => void): () => void {
    this.listener = listener;
    return () => {
      this.listener = undefined;
    };
  }

  stage(stage: Stage): void {
    this.listener?.(stage);
  }

  // Answers the next call with an empty result and the given change events, as a call that
  // changed a document does.
  answerWithEvents(events: unknown[]): void {
    const call = this.pending.shift();
    if (call === undefined) throw new Error('no call to answer');
    const id = (JSON.parse(call.request) as { id: number }).id;
    call.resolve({ reply: JSON.stringify({ v: 1, id, ok: true, result: {}, events }) });
  }

  // Answers the hello call the way the loaded engine does.
  answerHello(): void {
    const call = this.pending.shift();
    if (call === undefined) throw new Error('no call to answer');
    const id = (JSON.parse(call.request) as { id: number }).id;
    const reply = {
      v: 1,
      id,
      ok: true,
      result: { protocol: 1, engine: 'test', platform: 'web' },
      events: [],
    };
    call.resolve({ reply: JSON.stringify(reply) });
  }
}

const BOOT: StartOptions = {
  workerUrl: 'https://app.example/engine.js',
  assetBaseUrl: 'https://app.example/engine-assets/',
};

// Lets the promise chain of a settled call run.
const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

describe('engine connection', () => {
  let workers: FakeWorker[];
  let startWorker: ReturnType<typeof vi.fn<(options: StartOptions) => WorkerClient>>;

  beforeEach(() => {
    workers = [];
    startWorker = vi.fn(() => {
      const worker = new FakeWorker();
      workers.push(worker);
      return worker;
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('starts the engine with the boot options and passes each stage to the loading store', async () => {
    const store = createEngineLoadStore();
    const states: LoadState[] = [];
    store.subscribe(() => states.push(store.getState()));
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });

    engine.start();
    expect(startWorker).toHaveBeenCalledWith(BOOT);
    const worker = workers[0]!;
    worker.stage('packages');
    worker.stage('engine');
    worker.stage('ready');
    worker.answerHello();
    await settle();

    expect(states).toEqual([
      { status: 'loading', stage: 'pyodide' },
      { status: 'loading', stage: 'packages' },
      { status: 'loading', stage: 'engine' },
      { status: 'ready' },
    ]);
    expect(engine.client()).toBeDefined();
  });

  // The readiness hello waits for the whole load, so it keeps LOAD_TIMEOUT_MS, not the short
  // default deadline: it must still be pending long after the default, and fail only at the load
  // deadline (a worker that never answers at all).
  it('keeps the load deadline on the readiness hello', async () => {
    vi.useFakeTimers();
    try {
      const store = createEngineLoadStore();
      const engine = createEngineConnection({ boot: BOOT, store, startWorker, report: vi.fn() });
      engine.start();
      await vi.advanceTimersByTimeAsync(LOAD_TIMEOUT_MS - 1);
      expect(store.getState()).toEqual({ status: 'loading', stage: 'pyodide' });
      await vi.advanceTimersByTimeAsync(1);
      expect(store.getState()).toEqual({ status: 'failed', stage: 'pyodide' });
    } finally {
      vi.useRealTimers();
    }
  });

  it('has no client until the engine answers hello, and sends hello first', () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    workers[0]!.stage('pyodide');
    expect(engine.client()).toBeUndefined();
    expect(workers[0]!.pending).toHaveLength(1);
    expect(workers[0]!.pending[0]!.request).toContain('"method":"hello"');
  });

  it('shows the stage that failed and gives no client', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    workers[0]!.stage('pyodide');
    workers[0]!.stage('packages');
    workers[0]!.pending[0]!.reject(new Error('wheel blocked'));
    await settle();

    expect(store.getState()).toEqual({ status: 'failed', stage: 'packages' });
    expect(engine.client()).toBeUndefined();
  });

  it('counts a failure before any stage event as the first stage', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    workers[0]!.pending[0]!.reject(new Error('the worker script did not load'));
    await settle();
    expect(store.getState()).toEqual({ status: 'failed', stage: 'pyodide' });
    expect(engine.client()).toBeUndefined();
  });

  it('reports a worker the browser refuses to start as a pyodide failure', () => {
    const store = createEngineLoadStore();
    const refused = vi.fn((): WorkerClient => {
      throw new Error('Worker is not defined');
    });
    const engine = createEngineConnection({ boot: BOOT, store, startWorker: refused });
    engine.start();
    expect(store.getState()).toEqual({ status: 'failed', stage: 'pyodide' });
    expect(engine.client()).toBeUndefined();
  });

  it('retry starts the engine again and terminates the failed worker', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    workers[0]!.stage('pyodide');
    workers[0]!.pending[0]!.reject(new Error('down'));
    await settle();
    expect(store.getState()).toEqual({ status: 'failed', stage: 'pyodide' });

    store.retry();
    expect(startWorker).toHaveBeenCalledTimes(2);
    expect(workers[0]!.terminate).toHaveBeenCalledTimes(1);
    expect(store.getState()).toEqual({ status: 'loading', stage: 'pyodide' });

    workers[1]!.stage('ready');
    workers[1]!.answerHello();
    await settle();
    expect(store.getState()).toEqual({ status: 'ready' });
    expect(engine.client()).toBeDefined();
  });

  it('ignores events from a worker that a restart has replaced', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    const old = workers[0]!;
    engine.start();
    old.stage('ready');
    old.pending[0]?.reject(new Error('late failure'));
    await settle();
    expect(store.getState()).toEqual({ status: 'loading', stage: 'pyodide' });
    expect(engine.client()).toBeUndefined();
  });

  it('lets retry work again after a dispose and a new start (StrictMode remount)', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    engine.dispose();
    engine.start();
    workers[1]!.pending[0]!.reject(new Error('down'));
    await settle();
    expect(store.getState()).toEqual({ status: 'failed', stage: 'pyodide' });
    store.retry();
    expect(startWorker).toHaveBeenCalledTimes(3);
  });

  it('stops the worker on dispose, and retry then does nothing', () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    engine.dispose();
    expect(workers[0]!.terminate).toHaveBeenCalledTimes(1);
    expect(engine.client()).toBeUndefined();
    store.retry();
    expect(startWorker).toHaveBeenCalledTimes(1);
  });
});

describe('whenReady', () => {
  let workers: FakeWorker[];
  let startWorker: ReturnType<typeof vi.fn<(options: StartOptions) => WorkerClient>>;

  beforeEach(() => {
    workers = [];
    startWorker = vi.fn(() => {
      const worker = new FakeWorker();
      workers.push(worker);
      return worker;
    });
  });

  it('resolves with the client once hello succeeds', async () => {
    const engine = createEngineConnection({
      boot: BOOT,
      store: createEngineLoadStore(),
      startWorker,
    });
    engine.start();
    let ready: unknown;
    void engine.whenReady().then((client) => {
      ready = client;
    });
    await settle();
    expect(ready).toBeUndefined();

    workers[0]!.answerHello();
    await settle();
    expect(ready).toBe(engine.client());
    expect(ready).toBeDefined();
  });

  it('resolves at once when the engine is already ready', async () => {
    const engine = createEngineConnection({
      boot: BOOT,
      store: createEngineLoadStore(),
      startWorker,
    });
    engine.start();
    workers[0]!.answerHello();
    await settle();
    await expect(engine.whenReady()).resolves.toBe(engine.client());
  });

  it('stays pending through a failed load, then resolves after a retry', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    const ready = vi.fn();
    void engine.whenReady().then(ready);
    workers[0]!.pending[0]!.reject(new Error('down'));
    await settle();
    expect(store.getState()).toEqual({ status: 'failed', stage: 'pyodide' });
    expect(ready).not.toHaveBeenCalled();

    store.retry();
    workers[1]!.answerHello();
    await settle();
    expect(ready).toHaveBeenCalledWith(engine.client());
    expect(ready).toHaveBeenCalledTimes(1);
  });

  it('rejects on dispose, with the connection-disposed error', async () => {
    const engine = createEngineConnection({
      boot: BOOT,
      store: createEngineLoadStore(),
      startWorker,
    });
    engine.start();
    const waiting = engine.whenReady();
    engine.dispose();
    await expect(waiting).rejects.toThrow('the engine connection was disposed');
  });

  it('never resolves with the client of a worker a restart has replaced', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    engine.start();
    const ready = vi.fn();
    void engine.whenReady().then(ready);
    const old = workers[0]!;
    engine.start();
    old.answerHello();
    await settle();
    expect(ready).not.toHaveBeenCalled();
    expect(engine.client()).toBeUndefined();

    workers[1]!.answerHello();
    await settle();
    expect(ready).toHaveBeenCalledWith(engine.client());
  });

  it('calls onReady for each new engine, and never for a replaced one (W6.9 slice 3)', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker });
    const onReady = vi.fn();
    const stop = engine.onReady(onReady);
    engine.start();
    const old = workers[0]!;
    engine.start();
    old.answerHello();
    await settle();
    expect(onReady).not.toHaveBeenCalled();

    workers[1]!.answerHello();
    await settle();
    expect(onReady).toHaveBeenCalledTimes(1);
    expect(onReady).toHaveBeenCalledWith(engine.client());

    engine.restart();
    workers[2]!.answerHello();
    await settle();
    expect(onReady).toHaveBeenCalledTimes(2);

    stop();
    engine.restart();
    workers[3]!.answerHello();
    await settle();
    expect(onReady).toHaveBeenCalledTimes(2);
  });
});

const session: EngineSession = {
  rpc: { call: () => Promise.reject(new Error('not used')) } as unknown as EngineSession['rpc'],
  handle: 'doc-1',
};

describe('tab engine sessions', () => {
  it('gives no session to a tab until one is set', () => {
    expect(getTabSession(101)).toBeNull();
  });

  it('keeps the session per tab and forgets it when cleared', () => {
    setTabSession(101, session);
    expect(getTabSession(101)).toBe(session);
    expect(getTabSession(102)).toBeNull();
    setTabSession(101, null);
    expect(getTabSession(101)).toBeNull();
  });
});

describe('engine restart and reporting (W3.9)', () => {
  let workers: FakeWorker[];
  let startWorker: ReturnType<typeof vi.fn<(options: StartOptions) => WorkerClient>>;

  beforeEach(() => {
    workers = [];
    startWorker = vi.fn(() => {
      const worker = new FakeWorker();
      workers.push(worker);
      return worker;
    });
  });

  async function readyEngine(report = vi.fn()) {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker, report });
    engine.start();
    workers[0]!.answerHello();
    await settle();
    return { engine, store, report };
  }

  it('replaces the worker: the old one is terminated, the new one must answer hello', async () => {
    const { engine } = await readyEngine();
    const old = workers[0]!;

    expect(engine.restart()).toBe(true);

    expect(startWorker).toHaveBeenCalledTimes(2);
    expect(old.terminate).toHaveBeenCalledTimes(1);
    expect(engine.client()).toBeUndefined();
    const ready = vi.fn();
    void engine.whenReady().then(ready);
    await settle();
    expect(ready).not.toHaveBeenCalled();

    workers[1]!.answerHello();
    await settle();
    expect(ready).toHaveBeenCalledWith(engine.client());
  });

  it('keeps the old engine running when the browser refuses the new worker', async () => {
    const { engine } = await readyEngine();
    const client = engine.client();
    startWorker.mockImplementationOnce(() => {
      throw new Error('Workers are blocked by this page');
    });

    expect(engine.restart()).toBe(false);

    expect(workers[0]!.terminate).not.toHaveBeenCalled();
    expect(engine.client()).toBe(client);
  });

  it('ignores a late failure of the old worker after a restart', async () => {
    const store = createEngineLoadStore();
    const engine = createEngineConnection({ boot: BOOT, store, startWorker, report: vi.fn() });
    engine.start();
    // The old engine is still loading (its hello is pending) when the restart replaces it.
    expect(workers[0]!.pending).toHaveLength(1);
    engine.restart();
    // Terminating the old worker rejects its pending hello: that is not a failure of the new one.
    workers[0]!.pending[0]!.reject(new Error('the worker has been terminated'));
    await settle();
    expect(store.getState()).toEqual({ status: 'loading', stage: 'pyodide' });

    workers[1]!.stage('ready');
    workers[1]!.answerHello();
    await settle();
    expect(store.getState()).toEqual({ status: 'ready' });
  });

  describe('change events (W4.8 S1)', () => {
    const stateEvent = (handle: string, dirty: boolean) => ({
      kind: 'state',
      handle,
      state: {
        page_count: 1,
        structure_version: 1,
        dirty,
        busy: '',
        can_undo: dirty,
        can_redo: false,
        undo_label: '',
        redo_label: '',
        require_full_save: false,
        history: dirty ? 1 : 0,
      },
    });

    it('gives each reply events to the listeners', async () => {
      const { engine } = await readyEngine();
      const seen: unknown[] = [];
      engine.onEvents((events) => seen.push(...events));

      const call = engine.client()!.call('session.close', { handle: 'doc-1' });
      workers[0]!.answerWithEvents([stateEvent('doc-1', true)]);
      await call;

      expect(seen).toEqual([expect.objectContaining({ kind: 'state', handle: 'doc-1' })]);
    });

    it('stops a listener once it removes itself', async () => {
      const { engine } = await readyEngine();
      const seen: unknown[] = [];
      const remove = engine.onEvents((events) => seen.push(...events));
      remove();

      const call = engine.client()!.call('session.close', { handle: 'doc-1' });
      workers[0]!.answerWithEvents([stateEvent('doc-1', true)]);
      await call;

      expect(seen).toEqual([]);
    });

    it('keeps the listeners across a restart, and drops the events of the replaced worker', async () => {
      const { engine } = await readyEngine();
      const oldClient = engine.client()!;
      const seen: unknown[] = [];
      engine.onEvents((events) => seen.push(...events));

      expect(engine.restart()).toBe(true);
      workers[1]!.answerHello();
      await settle();
      // A late reply of the old worker carries an event for its handle; it must not arrive.
      const late = oldClient.call('session.close', { handle: 'doc-1' });
      workers[0]!.answerWithEvents([stateEvent('doc-1', true)]);
      await late;
      expect(seen).toEqual([]);

      const call = engine.client()!.call('session.close', { handle: 'doc-2' });
      workers[1]!.answerWithEvents([stateEvent('doc-2', false)]);
      await call;
      expect(seen).toEqual([expect.objectContaining({ kind: 'state', handle: 'doc-2' })]);
    });
  });

  it('reports an out-of-memory call to the report hook and still rejects it', async () => {
    const { engine, report } = await readyEngine();
    const pending = engine.client()!.call('system.memory', {});
    workers[0]!.pending[0]!.reject(new Error('Cannot enlarge memory arrays'));

    await expect(pending).rejects.toMatchObject({ code: 'OUT_OF_MEMORY' });
    expect(report).toHaveBeenCalledWith(expect.objectContaining({ code: 'OUT_OF_MEMORY' }));
  });

  it('a call of a replaced worker that times out after the restart is not reported', async () => {
    const { engine, report } = await readyEngine();
    // A short deadline, so the timer fires within the test.
    const pending = engine.client()!.call('system.memory', {}, { timeoutMs: 5 });
    const old = workers[0]!;
    expect(engine.restart()).toBe(true);
    workers[1]!.answerHello();
    await settle();

    await expect(pending).rejects.toMatchObject({ code: 'TIMEOUT' });
    expect(old.terminate).toHaveBeenCalled();
    expect(report).not.toHaveBeenCalled();
  });

  it('a timeout of the current worker is still reported', async () => {
    const { engine, report } = await readyEngine();
    const pending = engine.client()!.call('system.memory', {}, { timeoutMs: 5 });

    await expect(pending).rejects.toMatchObject({ code: 'TIMEOUT' });
    expect(report).toHaveBeenCalledWith(expect.objectContaining({ code: 'TIMEOUT' }));
  });
});
