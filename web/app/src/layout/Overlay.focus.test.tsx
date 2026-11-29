import { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { REGISTRY } from '../commands/catalog';
import type { CommandState } from '../commands/registry';
import { t } from '../i18n/t';
import { ShortcutsDialog } from '../palette/ShortcutsDialog';
import { PreferencesDialog } from '../prefs/PreferencesDialog';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// jsdom has no CSS.escape, and react-aria calls it when a modal opens.
if (typeof (globalThis as { CSS?: { escape?: unknown } }).CSS?.escape !== 'function') {
  Object.defineProperty(globalThis, 'CSS', {
    configurable: true,
    value: { escape: (value: string) => value.replace(/[^\w-]/g, (c) => `\\${c}`) },
  });
}

const STATE: CommandState = {
  hasDocument: false,
  hasRecentFiles: false,
  canUndo: false,
  canRedo: false,
  capabilities: new Set(),
  contentEdit: false,
  ribbonCompact: false,
  ribbonCollapsed: false,
  viewTool: 'select',
  commentTool: null,
  redacting: false,
  canApplyRedactions: false,
  canGoBack: false,
  canGoForward: false,
  view: null,
};

// The App's wiring: Preferences and the Keyboard Shortcuts dialog are siblings, and Shortcuts
// is opened from a button inside Preferences (#837).
function Host() {
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  return (
    <>
      <PreferencesDialog
        isOpen
        onClose={() => undefined}
        hasDocuments={false}
        onShowShortcuts={() => setShortcutsOpen(true)}
      />
      <ShortcutsDialog
        isOpen={shortcutsOpen}
        onClose={() => setShortcutsOpen(false)}
        registry={REGISTRY}
        state={STATE}
      />
    </>
  );
}

let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.useFakeTimers({
    toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'],
  });
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  vi.useRealTimers();
  act(() => {
    root.unmount();
  });
  host.remove();
});

function dialogs(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('[role="dialog"]')];
}

describe('Keyboard Shortcuts opened from Preferences (#837)', () => {
  it('Esc closes it and returns focus to its button, even when the react-aria timer fired', () => {
    act(() => {
      root.render(<Host />);
    });
    // Preferences mounted at t=0; react-aria's useDialog timer (500 ms) fires after Shortcuts closes.
    act(() => {
      vi.advanceTimersByTime(400);
    });
    const opener = [...document.querySelectorAll('button')].find(
      (b) => b.textContent?.trim() === t('prefs.shortcuts.open'),
    );
    if (opener === undefined) throw new Error('the Keyboard Shortcuts button is missing');
    act(() => {
      opener.focus();
      opener.click();
    });
    expect(dialogs()).toHaveLength(2);
    // The Shortcuts dialog's own timer fires (98 ms after open, before its restore frame).
    act(() => {
      vi.advanceTimersByTime(98);
    });

    act(() => {
      dialogs()[1]?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    act(() => {
      vi.advanceTimersByTime(100);
    });

    expect(dialogs()).toHaveLength(1);
    expect(document.activeElement).toBe(opener);
  });
});
