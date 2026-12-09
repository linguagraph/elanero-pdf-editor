// A long action that changes the document, run as a mutating job (W7.4, W1.2 section 13). jobs.prepare
// begins the task and copies the document; the job worker runs the action on the copy (job.run with
// job "action"); jobs.apply ends the task and applies the result as one undoable step. Cancel calls
// jobs.abort and stops the job worker, and the document is left alone. Progress goes to the app's
// job bar. The action's own name and arguments are sent unchanged, as the actions layer takes them.
import type { CallResult } from '../engine/loader';
import { type JobProgressStore, jobProgress } from '../feedback/jobRun';
import { memoryWarner } from '../feedback/memoryWarning';
import { RpcError, type RpcErrorCode } from '../rpc/client';
import { type ChangedDto, ERROR_CODES, type Methods, PROTOCOL_VERSION } from '../rpc/generated';
import {
  checkKeys,
  expectBoolean,
  expectInteger,
  expectObject,
  expectOneOf,
  expectString,
  field,
  ReplyShapeError,
} from '../rpc/shape';

// The engine calls the flow makes. The RPC client satisfies it; tests pass a fake.
export interface ActionJobEngine {
  call<M extends 'jobs.prepare' | 'jobs.apply' | 'jobs.abort' | 'system.memory'>(
    method: M,
    params: Methods[M]['params'],
  ): Promise<Methods[M]['result']>;
}

// One job worker. call() sends one request with its binary values, as the engine channel does.
export interface ActionJobWorker {
  call(request: string, buffers?: readonly ArrayBuffer[]): Promise<CallResult>;
  terminate(): void;
}

export interface ActionJobDeps {
  readonly engine: ActionJobEngine;
  readonly startWorker: () => ActionJobWorker;
  readonly progress?: JobProgressStore;
}

// Thrown when the user cancelled. The caller treats it as a normal end, not an error.
export class ActionJobCancelled extends Error {
  constructor() {
    super('the action was cancelled');
    this.name = 'ActionJobCancelled';
  }
}

export interface ActionJobOutcome {
  // The undo label of the step the job applied.
  readonly label: string;
  // The pages and parts that changed, for redrawing (W1.2 section 7); null when nothing moved.
  readonly changed: ChangedDto | null;
  // The action's own result, as the job reported it (W1.3 ActionResult.value).
  readonly value: unknown;
  // The document's undo history after the apply (DocStateDto.history), for an Undo offer.
  readonly history: number;
}

interface ActionJobReply {
  readonly label: string;
  readonly requireFullSave: boolean;
  readonly document: ArrayBuffer;
  readonly value: unknown;
}

// Reads the job worker's reply to job.run. A failure comes back as an error reply; a mutating job
// returns kind "document" with the result document as its one binary value.
export function readActionReply(result: CallResult): ActionJobReply {
  let parsed: unknown;
  try {
    parsed = JSON.parse(result.reply);
  } catch {
    throw new ReplyShapeError('reply', 'not valid JSON');
  }
  const reply = expectObject(parsed, 'reply');
  const version = expectInteger(field(reply, 'v', 'reply'), 'reply.v');
  if (version !== PROTOCOL_VERSION) {
    throw new RpcError('PROTOCOL_MISMATCH', 'the job worker speaks another protocol version', {
      engine: version,
      app: PROTOCOL_VERSION,
    });
  }
  if (field(reply, 'ok', 'reply') !== true) {
    const error = expectObject(field(reply, 'error', 'reply'), 'reply.error');
    const code = expectOneOf(field(error, 'code', 'reply.error'), ERROR_CODES, 'reply.error.code');
    const message = expectString(field(error, 'message', 'reply.error'), 'reply.error.message');
    const details = error['details'];
    throw new RpcError(
      code as RpcErrorCode,
      message,
      details !== null && typeof details === 'object' ? (details as Record<string, unknown>) : {},
    );
  }
  checkKeys(reply, ['v', 'id', 'ok', 'result', 'events'], 'reply');
  const value = expectObject(field(reply, 'result', 'reply'), 'result');
  if (field(value, 'kind', 'result') !== 'document') {
    throw new ReplyShapeError('result.kind', 'an action job returns a document');
  }
  const ref = expectObject(field(value, 'document', 'result'), 'result.document');
  if (result.buffer === undefined || expectInteger(field(ref, '$bin', 'document'), '$bin') !== 0) {
    throw new ReplyShapeError('result.document', 'no buffer for the document');
  }
  return {
    label: expectString(field(value, 'label', 'result'), 'result.label'),
    requireFullSave: expectBoolean(
      field(value, 'require_full_save', 'result'),
      'result.require_full_save',
    ),
    document: result.buffer,
    value: value['value'],
  };
}

// The copies a job's arguments take in the jobs.prepare call. A $bin marker names buffers[n - 1]
// (the document is the job worker's buffer 0). The engine call transfers what it is given, so
// prepare gets copies in the markers' place, and the originals stay for the job worker.
function bindBuffers(value: unknown, buffers: readonly ArrayBuffer[]): unknown {
  if (Array.isArray(value)) return value.map((item) => bindBuffers(item, buffers));
  if (value === null || typeof value !== 'object') return value;
  const keys = Object.keys(value);
  if (keys.length === 1 && keys[0] === '$bin') {
    const index = (value as { $bin: unknown }).$bin;
    const buffer = typeof index === 'number' ? buffers[index - 1] : undefined;
    if (buffer === undefined) {
      throw new RpcError('INVALID_ARGS', 'args: a $bin marker names no buffer');
    }
    return buffer.slice(0);
  }
  return Object.fromEntries(
    keys.map((key) => [key, bindBuffers((value as Record<string, unknown>)[key], buffers)]),
  );
}

// Runs one action job on the document. Resolves with the outcome; rejects with an RpcError (the
// prepare refusal, for one, keeps its details), or with ActionJobCancelled. `buffers` are binary
// arguments (a watermark's picture): args name them with $bin markers, the first one as $bin 1.
// `signal` (M5.2c, an agent's cancel) takes the job bar's Cancel path: jobs.abort, then the worker
// stops and the document is left alone. A signal that aborts before the job starts cancels it too.
export async function runActionJob(
  deps: ActionJobDeps,
  handle: string,
  name: string,
  args: Record<string, unknown>,
  buffers: readonly ArrayBuffer[] = [],
  signal?: AbortSignal,
): Promise<ActionJobOutcome> {
  if (signal?.aborted) throw new ActionJobCancelled();
  const progress = deps.progress ?? jobProgress;
  const { engine } = deps;
  const prepared = await engine.call('jobs.prepare', {
    handle,
    job: 'action',
    args: { name, args: bindBuffers(args, buffers) as Record<string, unknown> },
  });
  const { token } = prepared;
  // The job worker's copy counts against the heap warning (W3.9 D4). Read before the copy is sent.
  void memoryWarner.check(engine, 'job', prepared.document.byteLength);
  // An abort during prepare: the prepared job is freed and nothing runs or applies (M5.2c).
  if (signal?.aborted) {
    await engine.call('jobs.abort', { handle, token }).catch(() => undefined);
    throw new ActionJobCancelled();
  }

  const worker = deps.startWorker();
  let cancel: () => void = () => undefined;
  const cancelled = new Promise<never>((_resolve, reject) => {
    cancel = () => reject(new ActionJobCancelled());
  });
  // A rejection nobody awaits (a finished job) must not surface as an unhandled rejection.
  cancelled.catch(() => undefined);

  const client = {
    // The bar's Cancel: abort the prepared job, then stop the worker. A failed abort keeps both
    // running, and the bar with them, as the bar expects.
    call: async (method: 'jobs.abort', params: Methods['jobs.abort']['params']) => {
      const result = await engine.call(method, params);
      cancel();
      worker.terminate();
      return result;
    },
  };
  if (!progress.begin({ handle, token, label: prepared.label, client })) {
    worker.terminate();
    await engine.call('jobs.abort', { handle, token });
    throw new RpcError('BUSY', 'another job is running');
  }
  // The abort takes the bar's Cancel path (progress.cancel): jobs.abort, then the worker stops and
  // the bar clears. A failed abort keeps the job and the bar running, as the bar expects.
  const onAbort = (): void => {
    void progress.cancel(token);
  };
  signal?.addEventListener('abort', onAbort, { once: true });

  try {
    const request = JSON.stringify({
      v: PROTOCOL_VERSION,
      id: 1,
      method: 'job.run',
      params: { job: 'action', args: { name, args }, document: { $bin: 0 } },
    });
    // Copies: the transfer detaches a buffer, and the caller may still hold its own (a re-run).
    const pictures = buffers.map((buffer) => buffer.slice(0));
    const result = await Promise.race([
      worker.call(request, [prepared.document, ...pictures]),
      cancelled,
    ]);
    const reply = readActionReply(result);
    const applied = await engine.call('jobs.apply', {
      handle,
      token,
      document: reply.document,
      label: reply.label,
      require_full_save: reply.requireFullSave,
    });
    void memoryWarner.check(engine, 'job');
    progress.finish(token, { ok: true });
    return {
      label: reply.label,
      changed: applied.changed,
      value: reply.value,
      history: applied.state.history,
    };
  } catch (error) {
    if (error instanceof ActionJobCancelled) throw error;
    // Frees the prepared job. Best effort: the engine drops unused jobs on the next prepare.
    await engine.call('jobs.abort', { handle, token }).catch(() => undefined);
    progress.finish(token, { ok: false, error });
    throw error;
  } finally {
    signal?.removeEventListener('abort', onAbort);
    worker.terminate();
  }
}
