// The web's read cursors (M5.2b, design section 4 and E19). A cursor is base64url JSON naming the tool,
// the document and the document's history counter, plus the position to resume from. It is not
// signed: a forged cursor can only point at another offset in the same open document, and every call
// checks its caps again. A cursor made before an edit is refused (STALE_CURSOR), so a walk never mixes
// two versions of a document.
import { ToolRefusal } from './documents';

export interface CursorStamp {
  readonly tool: string;
  readonly handle: string;
  readonly history: number;
}

// The place a call resumes from: an item of its list (`i`) and a character offset into it (`o`).
export interface CursorPosition {
  readonly i: number;
  readonly o: number;
}

const START: CursorPosition = { i: 0, o: 0 };

export function encodeCursor(stamp: CursorStamp, at: CursorPosition): string {
  const json = JSON.stringify({
    t: stamp.tool,
    d: stamp.handle,
    h: stamp.history,
    i: at.i,
    o: at.o,
  });
  return btoa(json).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

// The position a cursor names, or the start when the call passes none. A malformed cursor is
// INVALID_ARGS; one from another tool, document or history is refused as well.
export function decodeCursor(token: unknown, stamp: CursorStamp): CursorPosition {
  if (token === undefined || token === null) return START;
  if (typeof token !== 'string') throw new ToolRefusal('INVALID_ARGS', 'cursor must be a string');
  const padded = token.replace(/-/g, '+').replace(/_/g, '/');
  let payload: unknown;
  try {
    payload = JSON.parse(atob(padded + '='.repeat((4 - (padded.length % 4)) % 4)));
  } catch {
    throw new ToolRefusal('INVALID_ARGS', 'cursor is not a cursor of this tool');
  }
  const held = payload as Record<string, unknown>;
  const valid =
    typeof held === 'object' &&
    held !== null &&
    typeof held.i === 'number' &&
    typeof held.o === 'number' &&
    Number.isInteger(held.i) &&
    Number.isInteger(held.o) &&
    held.i >= 0 &&
    held.o >= 0 &&
    held.t === stamp.tool &&
    held.d === stamp.handle;
  if (!valid) throw new ToolRefusal('INVALID_ARGS', 'cursor is not a cursor of this tool');
  if (held.h !== stamp.history) {
    throw new ToolRefusal('STALE_CURSOR', 'the document changed since this cursor was issued');
  }
  return { i: held.i as number, o: held.o as number };
}
