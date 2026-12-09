// The edit tools for the web (M5.2c, design sections 4, 5, 7 and E9 to E12): the action tools, the
// long action tools and undo/redo. Each handler resolves the document, asks the engine over RPC, and
// reports the result. A short action is one actions.run call; a long one runs as an action job with
// the tool's AbortSignal (runActionJob); undo and redo reuse runHistoryStep. Every edit that went
// through offers Undo as an info toast ("Agent: {label}"), and calls the app's afterEdit so the tab
// redraws. A destructive call asks the user first (agentConfirm.ts).
import { type ActionJobDeps, ActionJobCancelled, runActionJob } from '../actionJob/actionJob';
import { t } from '../i18n/t';
import { offerUndo } from '../feedback/undoToast';
import { runHistoryStep } from '../history/runHistory';
import { RpcError } from '../rpc/client';
import type { ChangedDto } from '../rpc/generated';
import { askAgentConfirm } from './agentConfirm';
import {
  documentFor,
  type OpenDocument,
  type ToolCall,
  type ToolHandler,
  ToolRefusal,
} from './documents';

// What the app needs to know after an edit or a step that went through (or changed nothing).
export interface EditChange {
  readonly changed: ChangedDto | null;
  readonly done: boolean;
}

// The app's side of the edit tools: the job deps for long actions (null while the engine is not up),
// and the redraw after a change to a tab. Read at call time, so the app's latest state is used.
export interface EditHooks {
  readonly jobs: () => ActionJobDeps | null;
  readonly afterEdit: (tabId: number, change: EditChange) => void;
}

// The part of a generated tool entry these handlers read.
export interface EditTool {
  readonly name: string;
  readonly route: string;
  readonly title: string;
  readonly action?: string | null;
  readonly fixed?: Readonly<Record<string, unknown>>;
  readonly annotations: { readonly consequentialHint: boolean };
}

// The engine's refusal keeps its code; the message is fixed text, with no document content.
const REFUSED_MESSAGE = 'the engine refused the action';

// The page numbers an action names (0-based indices in its arguments), or null when it names none.
function pagesOf(args: Readonly<Record<string, unknown>>): readonly number[] | null {
  const raw = args.pages;
  return Array.isArray(raw) ? raw.filter((page): page is number => typeof page === 'number') : null;
}

// A destructive call waits for the user's Allow. A hidden tab cannot ask, so it declines.
async function confirmed(tool: EditTool, doc: OpenDocument, call: ToolCall): Promise<void> {
  if (document.visibilityState === 'hidden') {
    throw new ToolRefusal('USER_DECLINED', 'The tab is not visible.');
  }
  const allowed = await askAgentConfirm(
    {
      action: tool.title,
      tab: doc.tab.name,
      tabIsActive: doc.tab.id === call.tabs.activeId,
      pages: pagesOf(call.args),
    },
    call.signal,
  );
  if (!allowed) throw new ToolRefusal('USER_DECLINED', 'the user did not allow the change');
}

// Offers Undo for one step an agent made. Its Undo redraws the tab the same way.
function offerAgentUndo(doc: OpenDocument, label: string, history: number, hooks: EditHooks): void {
  offerUndo('info', t('webmcp.agentEdit', { label }), {
    rpc: doc.session.rpc,
    handle: doc.tab.handle,
    history,
    onUndone: (undone) =>
      hooks.afterEdit(doc.tab.id, { changed: undone.changed, done: undone.done }),
  });
}

// One action or long action. The action must be available on this document (NOT_SUPPORTED
// otherwise); a destructive one is confirmed first. The result is {executed, label, value}.
async function runEdit(
  tool: EditTool,
  doc: OpenDocument,
  call: ToolCall,
  hooks: () => EditHooks,
): Promise<Record<string, unknown>> {
  const action = typeof tool.action === 'string' ? tool.action : '';
  const current = hooks();
  // The tool's fixed fields are defaults: an argument the agent sends wins.
  const args: Record<string, unknown> = { ...tool.fixed, ...call.args };
  delete args.doc;
  try {
    const available = await doc.session.rpc.call('actions.available', {
      handle: doc.tab.handle,
    });
    if (!available.names.includes(action)) {
      throw new ToolRefusal('NOT_SUPPORTED', 'this action does not apply to this document');
    }
    // A job that cannot start is refused before the user is asked about it.
    const jobs = tool.route === 'job' ? current.jobs() : null;
    if (tool.route === 'job' && jobs === null) {
      throw new ToolRefusal('ENGINE_NOT_READY', 'the document engine is not ready yet');
    }
    if (tool.annotations.consequentialHint) await confirmed(tool, doc, call);
    // An abort between the Allow (or the availability check) and the run applies nothing.
    if (call.signal.aborted) throw new ToolRefusal('CANCELLED', 'the call was cancelled');
    if (jobs !== null) {
      const outcome = await runActionJob(jobs, doc.tab.handle, action, args, [], call.signal);
      current.afterEdit(doc.tab.id, { changed: outcome.changed, done: true });
      offerAgentUndo(doc, outcome.label, outcome.history, current);
      return { executed: true, label: outcome.label, value: outcome.value };
    }
    const reply = await doc.session.rpc.call('actions.run', {
      handle: doc.tab.handle,
      name: action,
      args,
    });
    if (!reply.executed) return { executed: false };
    current.afterEdit(doc.tab.id, { changed: reply.changed, done: true });
    offerAgentUndo(doc, reply.label, reply.state.history, current);
    return { executed: true, label: reply.label, value: reply.value };
  } catch (error) {
    if (error instanceof RpcError) throw new ToolRefusal(error.code, REFUSED_MESSAGE);
    // The job bar's Cancel (no abort of the call) ends the job the same way: a cancellation.
    if (error instanceof ActionJobCancelled) {
      throw new ToolRefusal('CANCELLED', 'the call was cancelled');
    }
    throw error;
  }
}

// The handler for one action or long action tool.
function actionHandler(tool: EditTool, hooks: () => EditHooks): ToolHandler {
  return async (call) => {
    const doc = documentFor(call.tabs, call.args.doc);
    if (doc.tab.busy) throw new ToolRefusal('BUSY', 'a task is running on this document');
    return runEdit(tool, doc, call, hooks);
  };
}

// undo and redo: the engine's own history, as the Undo and Redo commands run it.
function historyHandler(direction: 'undo' | 'redo', hooks: () => EditHooks): ToolHandler {
  return async (call) => {
    const doc = documentFor(call.tabs, call.args.doc);
    const outcome = await runHistoryStep(direction, {
      rpc: doc.session.rpc,
      handle: doc.tab.handle,
      onDone: (reply) =>
        hooks().afterEdit(doc.tab.id, { changed: reply.changed, done: reply.done }),
    });
    // runHistoryStep has already told the user why a refused step failed.
    if (outcome === 'failed') throw new ToolRefusal('REFUSED', 'the engine refused the step');
    return { done: outcome === 'done' };
  };
}

// The handlers for every edit tool in the generated list, by tool name.
export function editHandlers(
  tools: readonly EditTool[],
  hooks: () => EditHooks,
): Record<string, ToolHandler> {
  const handlers: Record<string, ToolHandler> = {};
  for (const tool of tools) {
    if (tool.route === 'history') {
      handlers[tool.name] = historyHandler(tool.name === 'redo' ? 'redo' : 'undo', hooks);
    } else if (
      (tool.route === 'action' || tool.route === 'job') &&
      typeof tool.action === 'string'
    ) {
      handlers[tool.name] = actionHandler(tool, hooks);
    }
  }
  return handlers;
}
