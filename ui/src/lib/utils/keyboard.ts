/**
 * Guards for single-key global shortcuts. A shortcut such as `?` or `g` must not fire while the
 * user types into a field, a rich editor, or a menu, or while a modal owns the keyboard.
 */

const EDITABLE_SELECTOR = [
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

/** True when the target sits inside a field, editor, or menu that consumes plain key presses. */
export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  if (target instanceof HTMLElement && target.isContentEditable) return true;
  return target.closest(EDITABLE_SELECTOR) !== null;
}

/** True when a dialog or alert dialog is open anywhere in the document. */
export function hasOpenModal(): boolean {
  return typeof document !== "undefined" && document.querySelector(MODAL_SELECTOR) !== null;
}

/** True on macOS and iOS, where the command key (⌘) replaces Ctrl in shortcuts. */
export function isMacPlatform(): boolean {
  if (typeof navigator === "undefined") return false;
  return /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent);
}
