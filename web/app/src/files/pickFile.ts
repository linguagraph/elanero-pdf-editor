// Asks the user for one file through the browser's own picker (W6.7b). The picker opens from the
// click that calls this, so the browser allows it; the promise resolves with the file the user
// picked. A cancel leaves the promise open, as browsers without the cancel event already do: Firefox
// under automation fires `cancel` as soon as it intercepts the picker, and only then gets the file
// and its `change` (#718), so a cancel is not the end of the pick. The input of a pick still open is
// removed when the next pick starts, so cancelled picks do not pile up in the page.

let pending: HTMLInputElement | null = null;

export function pickFile(accept: string): Promise<File | null> {
  pending?.remove();
  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = accept;
    input.hidden = true;
    pending = input;
    input.addEventListener(
      'change',
      () => {
        input.remove();
        if (pending === input) pending = null;
        resolve(input.files?.[0] ?? null);
      },
      { once: true },
    );
    document.body.append(input);
    input.click();
  });
}
