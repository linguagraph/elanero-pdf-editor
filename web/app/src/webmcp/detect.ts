// Feature detection for WebMCP (M5.2b, docs/mcp/design/m5.md section 3). The API is the
// document's modelContext (E1). It is read by its shape only: no polyfill and no navigator.modelContext,
// so a browser without the API gets no tools and no error.

// The part of the WebMCP tool definition the app uses (the spec's ModelContext, S4).
export interface WebMcpTool {
  readonly name: string;
  readonly title?: string;
  readonly description: string;
  readonly inputSchema?: unknown;
  readonly annotations?: unknown;
  // Returns the reply text (a JSON string, see register.ts). Rejecting is a tool error.
  execute(input: unknown, options: { signal: AbortSignal }): Promise<string>;
}

export interface ModelContextLike {
  registerTool(tool: WebMcpTool, options?: { signal?: AbortSignal }): Promise<void> | void;
}

// The model context of the document, or null when the browser does not offer WebMCP.
export function modelContextOf(doc: Document): ModelContextLike | null {
  const candidate = (doc as Document & { modelContext?: unknown }).modelContext;
  return typeof candidate === 'object' &&
    candidate !== null &&
    typeof (candidate as { registerTool?: unknown }).registerTool === 'function'
    ? (candidate as ModelContextLike)
    : null;
}
