// Registers the WebMCP tools and routes each agent call to its handler (M5.2b, design section 5 and
// E12). Every call runs after the one before it, so agent calls never interleave. A call's reply is a
// JSON string: {ok: true, ...} or {ok: false, error: {code, message}}. The handlers only do RPC work;
// the engine stays in its worker.
import { modelContextOf, type ModelContextLike, type WebMcpTool } from './detect';
import { listDocuments, type ToolCall, type ToolHandler, ToolRefusal } from './documents';
import { type EditHooks, editHandlers } from './actionTools';
import { READ_HANDLERS } from './readTools';
import { WEB_TOOLS } from './tools.generated';
import type { TabState } from '../tabs/tabState';

// The routes this file serves. A tool whose route has no handler is not registered.
const SERVED_ROUTES: ReadonlySet<string> = new Set([
  'read',
  'documents',
  'action',
  'job',
  'history',
]);

const READ_ROUTE_HANDLERS: Readonly<Record<string, ToolHandler>> = {
  list_documents: listDocuments,
  ...READ_HANDLERS,
};

// Registrations the browser refused or that threw. Counted, never logged or shown: the tests read it.
let failures = 0;

export function registrationFailures(): number {
  return failures;
}

export interface WebMcpOptions {
  // The open tabs as they are when a call runs (read at run time, not at registration).
  readonly tabs: () => TabState;
  // The edit tools' side in the app (M5.2c): the job deps and the redraw after an edit. Read at
  // call time. Without it the edit tools are not registered.
  readonly edits?: () => EditHooks;
}

// Chains every call on one promise: a job starts when the one before it has settled.
export function createQueue(): <T>(job: () => Promise<T>) => Promise<T> {
  let tail: Promise<unknown> = Promise.resolve();
  return <T>(job: () => Promise<T>): Promise<T> => {
    const run = tail.then(job);
    tail = run.catch(() => undefined);
    return run;
  };
}

// The call's arguments: a JSON string is parsed once (pre-155 Chrome), an object is used as it is.
function argumentsOf(input: unknown): Record<string, unknown> {
  let parsed: unknown = input;
  if (typeof input === 'string') {
    try {
      parsed = JSON.parse(input);
    } catch {
      throw new ToolRefusal('INVALID_ARGS', 'the arguments are not a JSON object');
    }
  }
  return typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)
    ? (parsed as Record<string, unknown>)
    : {};
}

async function runCall(
  handler: ToolHandler,
  input: unknown,
  options: WebMcpOptions,
  signal: AbortSignal,
): Promise<Record<string, unknown>> {
  try {
    if (signal.aborted) throw new ToolRefusal('CANCELLED', 'the call was cancelled');
    const call: ToolCall = { args: argumentsOf(input), tabs: options.tabs(), signal };
    return { ok: true, ...(await handler(call)) };
  } catch (error) {
    if (error instanceof ToolRefusal) {
      return { ok: false, error: { code: error.code, message: error.message } };
    }
    // A cancelled call rejects with its abort; any other failure gets a fixed message, no stack.
    if (signal.aborted)
      return { ok: false, error: { code: 'CANCELLED', message: 'the call was cancelled' } };
    return { ok: false, error: { code: 'INTERNAL', message: 'the tool failed' } };
  }
}

// Registers every served tool that the browser offers WebMCP for. Returns the function that aborts
// them (the app calls it on unmount). With no document.modelContext nothing is registered.
export function startWebMcp(options: WebMcpOptions, doc: Document = document): () => void {
  const context: ModelContextLike | null = modelContextOf(doc);
  const controller = new AbortController();
  if (context === null) return () => controller.abort();
  const queue = createQueue();
  const handlers: Readonly<Record<string, ToolHandler>> = {
    ...READ_ROUTE_HANDLERS,
    ...(options.edits === undefined ? {} : editHandlers(WEB_TOOLS, options.edits)),
  };
  for (const tool of WEB_TOOLS) {
    const handler: ToolHandler | undefined = SERVED_ROUTES.has(tool.route)
      ? handlers[tool.name]
      : undefined;
    if (handler === undefined) continue;
    const definition: WebMcpTool = {
      name: tool.name,
      title: tool.title,
      description: tool.description,
      inputSchema: tool.inputSchema,
      annotations: tool.annotations,
      execute: (input, { signal }) =>
        queue(async () => JSON.stringify(await runCall(handler, input, options, signal))),
    };
    register(context, definition, controller.signal);
  }
  return () => controller.abort();
}

// One registration. A throw or a rejection is counted; the other tools are still registered.
function register(context: ModelContextLike, tool: WebMcpTool, signal: AbortSignal): void {
  try {
    Promise.resolve(context.registerTool(tool, { signal })).catch(() => {
      failures += 1;
    });
  } catch {
    failures += 1;
  }
}
