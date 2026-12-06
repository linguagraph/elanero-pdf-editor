import { describe, expect, it } from 'vitest';
import { type ModelContextLike, modelContextOf, type WebMcpTool } from './detect';
import { registrationFailures, startWebMcp } from './register';
import { WEB_TOOLS } from './tools.generated';
import type { TabState } from '../tabs/tabState';

// A fake document with the given model context on it, as a browser with WebMCP would have.
function docWith(extra: Record<string, unknown>): Document {
  return extra as unknown as Document;
}

function fakeContext(): {
  context: ModelContextLike;
  tools: Map<string, WebMcpTool>;
  signals: AbortSignal[];
} {
  const tools = new Map<string, WebMcpTool>();
  const signals: AbortSignal[] = [];
  const context: ModelContextLike = {
    registerTool(tool, options) {
      if (tools.has(tool.name)) throw new Error(`duplicate ${tool.name}`);
      tools.set(tool.name, tool);
      if (options?.signal) signals.push(options.signal);
    },
  };
  return { context, tools, signals };
}

const EMPTY_TABS: TabState = { tabs: [], activeId: null, nextId: 1 };

describe('modelContextOf', () => {
  it('returns null when document.modelContext is missing', () => {
    expect(modelContextOf(docWith({}))).toBeNull();
  });

  it('ignores navigator.modelContext (E1): only the document one counts', () => {
    const navigatorOnly = { navigator: { modelContext: fakeContext().context } };
    expect(modelContextOf(docWith(navigatorOnly))).toBeNull();
  });

  it('returns null when registerTool is not a function', () => {
    expect(modelContextOf(docWith({ modelContext: { registerTool: 1 } }))).toBeNull();
    expect(modelContextOf(docWith({ modelContext: null }))).toBeNull();
  });

  it('returns the context when registerTool is a function', () => {
    const { context } = fakeContext();
    expect(modelContextOf(docWith({ modelContext: context }))).toBe(context);
  });
});

describe('startWebMcp', () => {
  it('registers nothing when the browser has no WebMCP', () => {
    const dispose = startWebMcp({ tabs: () => EMPTY_TABS }, docWith({}));
    expect(() => dispose()).not.toThrow();
  });

  it('registers each served tool once, with its generated annotations', () => {
    const { context, tools } = fakeContext();
    startWebMcp({ tabs: () => EMPTY_TABS }, docWith({ modelContext: context }));
    const served = WEB_TOOLS.filter((tool) => tool.route === 'read' || tool.route === 'documents');
    expect([...tools.keys()].sort()).toEqual(served.map((tool) => tool.name).sort());
    const getText = WEB_TOOLS.find((tool) => tool.name === 'get_text');
    expect(tools.get('get_text')?.annotations).toEqual(getText?.annotations);
    expect(tools.get('get_text')?.annotations).toMatchObject({ readOnlyHint: true });
  });

  it('aborts every registration signal when disposed (unmount)', () => {
    const { context, signals } = fakeContext();
    const dispose = startWebMcp({ tabs: () => EMPTY_TABS }, docWith({ modelContext: context }));
    expect(signals.length).toBeGreaterThan(0);
    expect(signals.every((signal) => !signal.aborted)).toBe(true);
    dispose();
    expect(signals.every((signal) => signal.aborted)).toBe(true);
  });

  it('keeps registering the other tools when one registration rejects', async () => {
    const tools = new Map<string, WebMcpTool>();
    const context: ModelContextLike = {
      registerTool(tool) {
        if (tool.name === 'get_text') return Promise.reject(new Error('refused'));
        tools.set(tool.name, tool);
        return undefined;
      },
    };
    const before = registrationFailures();
    startWebMcp({ tabs: () => EMPTY_TABS }, docWith({ modelContext: context }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(tools.has('get_text')).toBe(false);
    expect(tools.has('get_metadata')).toBe(true);
    expect(registrationFailures()).toBe(before + 1);
  });

  it('counts a registration that throws, and goes on', () => {
    const tools = new Map<string, WebMcpTool>();
    const context: ModelContextLike = {
      registerTool(tool) {
        if (tool.name === 'search') throw new TypeError('no');
        tools.set(tool.name, tool);
      },
    };
    const before = registrationFailures();
    startWebMcp({ tabs: () => EMPTY_TABS }, docWith({ modelContext: context }));
    expect(tools.has('search')).toBe(false);
    expect(tools.has('list_documents')).toBe(true);
    expect(registrationFailures()).toBe(before + 1);
  });
});
