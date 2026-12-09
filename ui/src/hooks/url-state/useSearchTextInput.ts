import { type ChangeEvent, useState } from "react";

/** What was typed into the input and not yet read back from the URL. */
interface TypedText {
  /** The URL's value when the first of `pending` was written. */
  base: string;
  /** The values written, oldest first; the last is what the input shows. */
  pending: readonly string[];
}

/**
 * Props for a text input that edits a search param.
 *
 * The router applies a navigation after the change event returns, so an input showing the URL's
 * value would snap back to it until then: the caret jumps to the end and a fast keystroke is
 * lost. The input shows what was typed until the URL reads it back. A URL value it did not write,
 * such as a default the page fills in or Back, shows at once.
 */
export function useSearchTextInput(
  value: string,
  write: (next: string) => void,
): { value: string; onChange: (event: ChangeEvent<HTMLInputElement>) => void } {
  const [typed, setTyped] = useState<TypedText | null>(null);

  let current = typed;
  if (current) {
    if (value === current.pending[current.pending.length - 1]) {
      // The URL shows the last write, even when typing came back to where it started: nothing
      // is left to wait for, so a later URL change shows as it is.
      current = null;
    } else if (value !== current.base) {
      const seen = current.pending.indexOf(value);
      // An earlier write moves the base forward; any other value was not written here.
      current = seen === -1 ? null : { base: value, pending: current.pending.slice(seen + 1) };
    }
    // Adjusting state while rendering: React renders again at once, before committing.
    if (current !== typed) setTyped(current);
  }

  const onChange = (event: ChangeEvent<HTMLInputElement>) => {
    const next = event.target.value;
    setTyped((previous) =>
      previous
        ? { base: previous.base, pending: [...previous.pending, next] }
        : { base: value, pending: [next] },
    );
    write(next);
  };

  return { value: current ? current.pending[current.pending.length - 1] : value, onChange };
}
