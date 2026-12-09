import { describe, expect, it, vi } from 'vitest';
import type { JobProgressStore } from '../feedback/jobRun';
import {
  type ActionJobDeps,
  type ActionJobEngine,
  ActionJobCancelled,
  type ActionJobWorker,
  runActionJob,
} from './actionJob';

// The signal an agent's call passes (M5.2c): an abort before the job starts never prepares it, and
// an abort while it runs aborts the prepared job the way the job bar's Cancel does.
function fakeDeps(): {
  deps: ActionJobDeps;
  engine: ActionJobEngine;
  abort: ReturnType<typeof vi.fn>;
} {
  const abort = vi.fn(async () => ({}));
  const engine = {
    call: vi.fn(async (method: string) => {
      if (method === 'jobs.prepare') {
        return { token: 'token-1', label: 'Sanitize', document: new ArrayBuffer(4) };
      }
      if (method === 'jobs.abort') return abort();
      return {};
    }),
  } as unknown as ActionJobEngine;
  const worker: ActionJobWorker = {
    call: () => new Promise(() => undefined),
    terminate: vi.fn(),
  };
  const progress = {
    begin: () => true,
    finish: vi.fn(),
  } as unknown as JobProgressStore;
  return {
    engine,
    abort,
    deps: { engine, startWorker: () => worker, progress },
  };
}

describe('runActionJob with a signal', () => {
  it('a signal aborted before the start cancels without preparing the job', async () => {
    const { deps, engine } = fakeDeps();
    const controller = new AbortController();
    controller.abort();
    await expect(
      runActionJob(deps, 'h', 'document.sanitize', {}, [], controller.signal),
    ).rejects.toBeInstanceOf(ActionJobCancelled);
    expect(engine.call).not.toHaveBeenCalled();
  });

  it('an abort while the job runs calls jobs.abort, as the bar Cancel does', async () => {
    const { deps, abort } = fakeDeps();
    const controller = new AbortController();
    const pending = runActionJob(deps, 'h', 'document.sanitize', {}, [], controller.signal);
    await new Promise((resolve) => setTimeout(resolve, 0));
    controller.abort();
    await expect(pending).rejects.toBeInstanceOf(ActionJobCancelled);
    expect(abort).toHaveBeenCalledTimes(1);
  });
});
