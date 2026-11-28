import { describe, expect, it } from 'vitest';
import { pickFile } from './pickFile';

// jsdom has no file dialog: the test plays the browser's part by firing the input's events.
function theInput(): HTMLInputElement {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]');
  if (input === null) throw new Error('no file input was added');
  return input;
}

describe('pickFile', () => {
  it('adds a hidden file input that accepts the given types, and resolves with the chosen file', async () => {
    const picked = pickFile('image/png,image/jpeg');
    const input = theInput();
    expect(input.accept).toBe('image/png,image/jpeg');
    expect(input.hidden).toBe(true);
    const file = new File(['x'], 'a.png', { type: 'image/png' });
    Object.defineProperty(input, 'files', { value: [file] });
    input.dispatchEvent(new Event('change'));
    expect(await picked).toBe(file);
    expect(document.querySelector('input[type="file"]')).toBeNull();
  });

  it('still takes the file when a cancel comes before the change (Firefox under automation, #718)', async () => {
    const picked = pickFile('');
    const input = theInput();
    input.dispatchEvent(new Event('cancel'));
    expect(input.isConnected).toBe(true);
    const file = new File(['memo\n'], 'memo.txt', { type: 'text/plain' });
    Object.defineProperty(input, 'files', { value: [file] });
    input.dispatchEvent(new Event('change'));
    expect(await picked).toBe(file);
    expect(document.querySelector('input[type="file"]')).toBeNull();
  });

  it('removes the input of a cancelled pick when the next pick starts', async () => {
    void pickFile('image/png');
    const first = theInput();
    first.dispatchEvent(new Event('cancel'));
    const picked = pickFile('image/png');
    expect(first.isConnected).toBe(false);
    expect(document.querySelectorAll('input[type="file"]')).toHaveLength(1);
    const second = theInput();
    const file = new File(['x'], 'b.png', { type: 'image/png' });
    Object.defineProperty(second, 'files', { value: [file] });
    second.dispatchEvent(new Event('change'));
    expect(await picked).toBe(file);
  });

  it('resolves with null when a change brings no file', async () => {
    const picked = pickFile('image/png');
    const input = theInput();
    Object.defineProperty(input, 'files', { value: null });
    input.dispatchEvent(new Event('change'));
    expect(await picked).toBeNull();
  });
});
