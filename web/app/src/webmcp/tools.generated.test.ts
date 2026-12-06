import { describe, expect, it } from 'vitest';
import { READ_HANDLERS } from './readTools';
import { WEB_TOOLS } from './tools.generated';

// The tools the web serves in M5.2b (the read and documents routes). M5.2c adds the others.
const SERVED_ROUTES = new Set(['read', 'documents']);
const KNOWN_ROUTES = new Set(['read', 'documents', 'history', 'action', 'job']);

// The desktop tools whose effect is significant or irreversible (m1.md, mapped to consequentialHint).
const CONSEQUENTIAL = [
  'annotations_delete',
  'attachments_remove',
  'content_delete',
  'content_replace_text',
  'document_sanitize',
  'marks_remove',
  'outline_delete',
  'pages_delete',
  'redaction_apply',
];

// Every property name in a schema, at any depth.
function propertyNames(schema: unknown): string[] {
  if (typeof schema !== 'object' || schema === null) return [];
  const found: string[] = [];
  for (const [key, value] of Object.entries(schema)) {
    if (key === 'properties' && typeof value === 'object' && value !== null) {
      found.push(...Object.keys(value));
    }
    found.push(...propertyNames(value));
  }
  return found;
}

describe('WEB_TOOLS (generated)', () => {
  it('has a known route for every tool, and unique names', () => {
    const names = WEB_TOOLS.map((tool) => tool.name);
    expect(new Set(names).size).toBe(names.length);
    for (const tool of WEB_TOOLS) expect(KNOWN_ROUTES.has(tool.route)).toBe(true);
  });

  it('has a handler for every served tool, and no handler without a tool', () => {
    const served = WEB_TOOLS.filter((tool) => SERVED_ROUTES.has(tool.route)).map(
      (tool) => tool.name,
    );
    const handled = [...Object.keys(READ_HANDLERS), 'list_documents'];
    expect([...served].sort()).toEqual([...handled].sort());
  });

  it('never exposes a path property in any schema', () => {
    for (const tool of WEB_TOOLS) {
      for (const name of propertyNames(tool.inputSchema)) {
        expect(name.endsWith('_path'), `${tool.name}.${name}`).toBe(false);
      }
    }
  });

  it('sets consequentialHint exactly on the desktop-destructive tools', () => {
    const flagged = WEB_TOOLS.filter((tool) => tool.annotations.consequentialHint)
      .map((tool) => tool.name)
      .sort();
    expect(flagged).toEqual([...CONSEQUENTIAL].sort());
  });

  it('marks every read and documents tool read-only and untrusted', () => {
    for (const tool of WEB_TOOLS) {
      if (!SERVED_ROUTES.has(tool.route)) continue;
      expect(tool.annotations.readOnlyHint, tool.name).toBe(true);
      expect(tool.annotations.untrustedContentHint, tool.name).toBe(true);
    }
  });
});
