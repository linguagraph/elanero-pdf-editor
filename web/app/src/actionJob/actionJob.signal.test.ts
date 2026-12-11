import { describe, expect, it, vi } from 'vitest';
import { createJobProgressStore } from '../feedback/jobRun';
import type { ToastStore } from '../feedback/toasts';
import {
  type ActionJobDeps,
  type ActionJobEngine,
  ActionJobCancelled,
  type ActionJobWorker,
  runActionJob,
} from './actionJob';

// The signal an agent's call passes (M5.2c). These tests use the real job progress store, so the
// bar's state is what the tests check.
const PREPARED = { token: 'token-1', label: 'Sanitize', document: new ArrayBuffer(4) };

function fakeToasts(): ToastStore {
  return { push: vi.fn(() => 1) } as unknown as ToastStore;
}

function fakeDeps(prepare: () => Promise<unknown> = async () => PREPARED) {
  const abort = vi.fn(async () => ({}));
  const engine = {
    call: vi.fn(async (method: string) => {
      if (method === 'jobs.prepare') return prepare();
      if (method === 'jobs.abort') return abort();
      return {};
    }),
  } as unknown as ActionJobEngine;
  const worker: ActionJobWorker = {
    call: () => new Promise(() => undefined),
    terminate: vi.fn(),
  };
  const startWorker = vi.fn(() => worker);
  const progress = createJobProgressStore({ toasts: fakeToasts() });
  const deps: ActionJobDeps = { engine, startWorker, progress };
  return { deps, engine, abort, startWorker, progress };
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

  it('an abort while the job runs clears the bar, so a later job can begin', async () => {
    const { deps, abort, progress } = fakeDeps();
    const controller = new AbortController();
    const pending = runActionJob(deps, 'h', 'document.sanitize', {}, [], controller.signal);
    await vi.waitFor(() => expect(progress.getState().job).toBeDefined());
    controller.abort();
    await expect(pending).rejects.toBeInstanceOf(ActionJobCancelled);
    await vi.waitFor(() => expect(progress.getState().job).toBeUndefined());
    expect(abort).toHaveBeenCalledTimes(1);
    expect(progress.begin({ token: 'next', label: 'Next' })).toBe(true);
  });

  it('an abort during prepare frees the prepared job and never starts the worker', async () => {
    let finishPrepare: (value: unknown) => void = () => undefined;
    const { deps, abort, startWorker, progress } = fakeDeps(
      () => new Promise((resolve) => (finishPrepare = resolve)),
    );
    const controller = new AbortController();
    const pending = runActionJob(deps, 'h', 'document.sanitize', {}, [], controller.signal);
    controller.abort();
    finishPrepare(PREPARED);
    await expect(pending).rejects.toBeInstanceOf(ActionJobCancelled);
    expect(startWorker).not.toHaveBeenCalled();
    expect(abort).toHaveBeenCalledWith();
    expect(progress.getState().job).toBeUndefined();
  });
});
