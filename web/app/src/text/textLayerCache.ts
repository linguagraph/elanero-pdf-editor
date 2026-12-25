// The text layers the page views ask for, one per page and revision (W1.4 section 6: 300 pages).
// A page scrolled out of view and back again does not ask the engine twice; a revision change does.
// Each entry holds the page's character index (pageTextIndex.ts) and the lines drawn from it.
import type { Methods } from '../rpc/generated';
import { PageTextIndex } from './pageTextIndex';
import { decodeTextLayer, splitCharData, type TextLine } from './textLayer';

// The calls the text layer makes. RpcClient satisfies it; tests pass a fake.
export interface TextRpc {
  call<M extends 'text.layer'>(
    method: M,
    params: Methods[M]['params'],
  ): Promise<Methods[M]['result']>;
}

export const MAX_TEXT_LAYERS = 300;

export interface TextLayerEntry {
  readonly index: PageTextIndex;
  readonly lines: TextLine[];
  // The engine refused the page's text as too large (issue #1026): it has no text to select.
  readonly omitted: boolean;
}

export class TextLayerCache {
  private readonly entries = new Map<string, Promise<TextLayerEntry>>();
  // The entries that have arrived, for the synchronous reads a selection makes.
  private readonly arrived = new Map<string, TextLayerEntry>();

  constructor(
    private readonly rpc: TextRpc,
    private readonly handle: string,
  ) {}

  // The lines of a page at a revision. A failed request is forgotten, so the next ask tries again.
  get(page: number, revision: number): Promise<TextLine[]> {
    return this.entry(page, revision).then((entry) => entry.lines);
  }

  // The character index of a page at a revision, for the selection and the search.
  index(page: number, revision: number): Promise<PageTextIndex> {
    return this.entry(page, revision).then((entry) => entry.index);
  }

  // The lines of a page at a revision if they have arrived, else undefined. It never asks the engine.
  ready(page: number, revision: number): TextLine[] | undefined {
    return this.arrived.get(`${page}:${revision}`)?.lines;
  }

  // The index of a page at a revision if it has arrived, else undefined. It never asks the engine.
  readyIndex(page: number, revision: number): PageTextIndex | undefined {
    return this.arrived.get(`${page}:${revision}`)?.index;
  }

  // Whether the engine withheld a page's text at a revision. False until the layer has arrived.
  omitted(page: number, revision: number): boolean {
    return this.arrived.get(`${page}:${revision}`)?.omitted === true;
  }

  private entry(page: number, revision: number): Promise<TextLayerEntry> {
    const key = `${page}:${revision}`;
    const known = this.entries.get(key);
    if (known !== undefined) return known;
    // A request evicted (or replaced) while pending must not reappear in arrived: only the entry
    // that is still cached under this key may store its result.
    const pending: Promise<TextLayerEntry> = this.rpc
      .call('text.layer', { handle: this.handle, page })
      .then((reply) => {
        const layer = { ...reply, ...splitCharData(reply.chars) };
        const entry: TextLayerEntry = {
          index: PageTextIndex.fromLayer(layer),
          lines: decodeTextLayer(layer),
          omitted: reply.omitted,
        };
        if (this.entries.get(key) === pending) this.arrived.set(key, entry);
        return entry;
      })
      .catch((error: unknown) => {
        if (this.entries.get(key) === pending) this.entries.delete(key);
        throw error;
      });
    this.entries.set(key, pending);
    if (this.entries.size > MAX_TEXT_LAYERS) {
      const oldest = this.entries.keys().next().value;
      if (oldest !== undefined) {
        this.entries.delete(oldest);
        this.arrived.delete(oldest);
      }
    }
    return pending;
  }
}
