// The one pending confirmation for an agent's destructive call (M5.2c, design section 7 and E9). The
// call queue (register.ts) runs one call at a time, so at most one request is pending; a second one
// is declined rather than stacked. The dialog (AgentConfirmDialog.tsx) reads this store and answers
// it. Nothing here shows text: the dialog does, through t().

// The call's own facts the dialog names: the tool's title, the tab, and the pages it touches.
export interface ConfirmRequest {
  readonly action: string;
  readonly tab: string;
  readonly tabIsActive: boolean;
  readonly pages: readonly number[] | null;
}

export interface PendingConfirm extends ConfirmRequest {
  readonly answer: (allowed: boolean) => void;
}

// No answer in this time counts as Cancel (design section 7).
export const CONFIRM_TIMEOUT_MS = 120_000;

let pending: PendingConfirm | null = null;
const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

export function subscribeConfirm(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function pendingConfirm(): PendingConfirm | null {
  return pending;
}

// Asks the user. Resolves true only on Allow. Cancel, Escape (the dialog's close), the timeout and
// the call's own abort resolve false. A request made while another is pending resolves false.
export function askAgentConfirm(request: ConfirmRequest, signal: AbortSignal): Promise<boolean> {
  if (pending !== null || signal.aborted) return Promise.resolve(false);
  return new Promise<boolean>((resolve) => {
    const finish = (allowed: boolean): void => {
      if (pending === null || pending.answer !== finish) return;
      clearTimeout(timer);
      signal.removeEventListener('abort', onAbort);
      pending = null;
      emit();
      resolve(allowed);
    };
    const onAbort = (): void => finish(false);
    const timer = setTimeout(() => finish(false), CONFIRM_TIMEOUT_MS);
    signal.addEventListener('abort', onAbort, { once: true });
    pending = { ...request, answer: finish };
    emit();
  });
}
