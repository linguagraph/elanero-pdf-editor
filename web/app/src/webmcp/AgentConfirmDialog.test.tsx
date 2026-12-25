import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { t } from '../i18n/t';
import {
  askAgentConfirm,
  CONFIRM_TIMEOUT_MS,
  type ConfirmRequest,
  pendingConfirm,
} from './agentConfirm';
import { AgentConfirmDialog } from './AgentConfirmDialog';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// jsdom has no CSS.escape, and react-aria calls it when a modal opens (see layout.test.tsx).
if (typeof (globalThis as { CSS?: { escape?: unknown } }).CSS?.escape !== 'function') {
  Object.defineProperty(globalThis, 'CSS', {
    configurable: true,
    value: { escape: (value: string) => value.replace(/[^\w-]/g, (c) => `\\${c}`) },
  });
}

const REQUEST: ConfirmRequest = {
  action: 'Delete pages',
  tab: 'report.pdf',
  tabIsActive: true,
  pages: [0, 2],
};

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => {
    root.render(<AgentConfirmDialog />);
  });
});

afterEach(() => {
  // A test that leaves a request open must not leak it: the next request would be declined.
  pendingConfirm()?.answer(false);
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[role="dialog"]');
}

function button(label: string): HTMLButtonElement {
  const found = [...(dialog()?.querySelectorAll('button') ?? [])].find(
    (b) => b.textContent === label,
  );
  if (found === undefined) throw new Error(`no button ${label}`);
  return found;
}

// Opens a request and lets the dialog open and take its focus. The answer is boxed, so this
// resolves once the dialog is up, not once the user has answered.
async function ask(
  request: ConfirmRequest = REQUEST,
  signal?: AbortSignal,
): Promise<{ answer: Promise<boolean> }> {
  let answer: Promise<boolean> = Promise.resolve(false);
  await act(async () => {
    answer = askAgentConfirm(request, signal ?? new AbortController().signal);
    await Promise.resolve();
  });
  return { answer };
}

describe('AgentConfirmDialog', () => {
  it('names the action, the pages and the title, through t()', async () => {
    await ask();
    expect(dialog()?.textContent).toContain(t('webmcp.confirm.title'));
    expect(dialog()?.textContent).toContain(t('webmcp.confirm.action', { action: 'Delete pages' }));
    expect(dialog()?.textContent).toContain(t('webmcp.confirm.pages', { pages: '1, 3' }));
    expect(dialog()?.textContent).not.toContain(t('webmcp.confirm.tab', { tab: 'report.pdf' }));
  });

  it('names the tab when it is not the active one', async () => {
    const { answer } = await ask({ ...REQUEST, tabIsActive: false });
    expect(dialog()?.textContent).toContain(t('webmcp.confirm.tab', { tab: 'report.pdf' }));
    act(() => {
      button(t('webmcp.confirm.cancel')).click();
    });
    expect(await answer).toBe(false);
  });

  it('takes Cancel as the initial focus, so Enter does not allow the change', async () => {
    await ask();
    // react-aria moves focus on a short timer after mount; wait for it rather than assume it ran.
    await vi.waitFor(() => {
      expect(document.activeElement).toBe(button(t('webmcp.confirm.cancel')));
    });
  });

  it('Allow resolves true', async () => {
    const { answer } = await ask();
    act(() => {
      button(t('webmcp.confirm.allow')).click();
    });
    expect(await answer).toBe(true);
    expect(dialog()).toBeNull();
  });

  it('Cancel resolves false', async () => {
    const { answer } = await ask();
    act(() => {
      button(t('webmcp.confirm.cancel')).click();
    });
    expect(await answer).toBe(false);
  });

  it('Escape resolves false', async () => {
    const { answer } = await ask();
    act(() => {
      dialog()?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(await answer).toBe(false);
  });

  it('no answer in 120 seconds resolves false', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const { answer } = await ask();
    act(() => {
      vi.advanceTimersByTime(CONFIRM_TIMEOUT_MS);
    });
    expect(await answer).toBe(false);
    expect(dialog()).toBeNull();
  });

  it('an abort of the call closes the dialog and resolves false', async () => {
    const controller = new AbortController();
    const { answer } = await ask(REQUEST, controller.signal);
    act(() => {
      controller.abort();
    });
    expect(await answer).toBe(false);
    expect(dialog()).toBeNull();
  });
});
