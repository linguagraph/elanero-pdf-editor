// The confirmation for an agent's destructive call (M5.2c, design section 7 and E9). It names the
// action, the pages and the tab, and asks once. Cancel comes first and takes the initial focus, so
// Enter does not allow the change; Escape and a tap outside cancel too. The answer goes back to the
// call that asked (agentConfirm.ts); the dialog never runs the call itself.
import { useSyncExternalStore } from 'react';
import { Button } from 'react-aria-components';
import { t } from '../i18n/t';
import { Overlay } from '../layout/Overlay';
import { pendingConfirm, subscribeConfirm } from './agentConfirm';

// The page numbers as the user reads them (1-based), joined for the line.
function pageLabel(pages: readonly number[]): string {
  return pages.map((index) => String(index + 1)).join(', ');
}

export function AgentConfirmDialog() {
  const pending = useSyncExternalStore(subscribeConfirm, pendingConfirm, pendingConfirm);
  return (
    <Overlay
      isOpen={pending !== null}
      onClose={() => pending?.answer(false)}
      title={t('webmcp.confirm.title')}
      showCloseButton={false}
    >
      {pending === null ? null : (
        <>
          <p>{t('webmcp.confirm.action', { action: pending.action })}</p>
          {pending.pages !== null && pending.pages.length > 0 ? (
            <p>{t('webmcp.confirm.pages', { pages: pageLabel(pending.pages) })}</p>
          ) : null}
          {pending.tabIsActive ? null : <p>{t('webmcp.confirm.tab', { tab: pending.tab })}</p>}
          <div className="overlay-actions">
            <Button className="overlay-close" autoFocus onPress={() => pending.answer(false)}>
              {t('webmcp.confirm.cancel')}
            </Button>
            <Button className="overlay-close" onPress={() => pending.answer(true)}>
              {t('webmcp.confirm.allow')}
            </Button>
          </div>
        </>
      )}
    </Overlay>
  );
}
