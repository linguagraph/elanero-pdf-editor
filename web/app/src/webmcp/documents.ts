// The open documents as the WebMCP tools see them (M5.2b, design section 5). A document is the tab
// that holds its engine handle; its session is the RPC link the tab was given. Nothing here reads a
// PDF: the handlers only build RPC params and shape the replies.
import { type EngineSession, getTabSession } from '../engine/engineConnection';
import type { DocumentTab, TabState } from '../tabs/tabState';

// A refusal the agent sees as {ok: false, error: {code, message}}. The message is fixed English text.
export class ToolRefusal extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'ToolRefusal';
    this.code = code;
  }
}

// What a handler gets for one call: its arguments, the tabs as they are when the call starts, and
// the call's signal.
export interface ToolCall {
  readonly args: Readonly<Record<string, unknown>>;
  readonly tabs: TabState;
  readonly signal: AbortSignal;
}

export type ToolHandler = (call: ToolCall) => Promise<Record<string, unknown>>;

export interface OpenDocument {
  readonly tab: DocumentTab;
  readonly session: EngineSession;
}

// The prefix every doc handle carries on the wire (the generated schemas require ^doc_). The tab holds
// the bare engine handle; the tools return and accept the prefixed form.
export const DOC_PREFIX = 'doc_';

export function docHandleOf(handle: string): string {
  return `${DOC_PREFIX}${handle}`;
}

// The tab that holds the handle, with its session. INVALID_ARGS when the handle lacks the prefix;
// UNKNOWN_HANDLE when no tab holds it; ENGINE_NOT_READY when the tab has no session yet (its engine
// is still loading or restarting).
export function documentFor(tabs: TabState, handle: unknown): OpenDocument {
  if (typeof handle !== 'string' || !handle.startsWith(DOC_PREFIX)) {
    throw new ToolRefusal('INVALID_ARGS', 'doc');
  }
  const bare = handle.slice(DOC_PREFIX.length);
  const tab = tabs.tabs.find((held) => held.handle === bare);
  if (tab === undefined) {
    throw new ToolRefusal('UNKNOWN_HANDLE', 'no open document has this doc handle');
  }
  const session = getTabSession(tab.id);
  if (session === null) {
    throw new ToolRefusal('ENGINE_NOT_READY', 'the document engine is not ready yet');
  }
  return { tab, session };
}

// list_documents: every open tab, with its engine handle (E13).
export async function listDocuments({ tabs }: ToolCall): Promise<Record<string, unknown>> {
  return {
    documents: tabs.tabs.map((tab) => ({
      doc: docHandleOf(tab.handle),
      file_name: tab.name,
      pages: tab.pages,
      dirty: tab.dirty,
      active: tab.id === tabs.activeId,
    })),
  };
}
