/**
 * Guards for single-key global shortcuts such as `?`, `[`, `/`, and `g` chords, used as their
 * `enabled` getter. TanStack Hotkeys leaves typing keys to editable text fields, but still fires
 * character shortcuts from read-only inputs, checkboxes, and other form controls; these guards
 * keep every form control, ARIA text widgets and menus that consume letter keys for typeahead,
 * rich editor chrome outside the editable element, and any open modal out of their way.
 */

const KEY_CONSUMING_SELECTOR = [
  "input",
  "textarea",
  "select",
  '[contenteditable]:not([contenteditable="false"])',
  '[role="textbox"]',
  '[role="combobox"]',
  '[role="menu"]',
  ".monaco-editor",
  ".bn-editor",
].join(", ");

const MODAL_SELECTOR = '[role="dialog"], [role="alertdialog"], dialog[open]';

/** True when a dialog or alert dialog is open anywhere in the document. */
export function hasOpenModal(): boolean {
  return typeof document !== "undefined" && document.querySelector(MODAL_SELECTOR) !== null;
}

/**
 * True when a single-key shortcut must yield: focus sits in a widget that consumes plain key
 * presses, or a modal owns the keyboard.
 */
export function isCharacterShortcutBlocked(): boolean {
  if (typeof document === "undefined") return true;
  const active = document.activeElement;
  if (active instanceof Element && active.closest(KEY_CONSUMING_SELECTOR) !== null) return true;
  return hasOpenModal();
}
