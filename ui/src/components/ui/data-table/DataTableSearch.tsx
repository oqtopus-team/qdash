import { Search, X } from "lucide-react";
import { useEffect, useEffectEvent, useRef } from "react";

interface DataTableSearchProps {
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
  label: string;
}

/**
 * Table-scoped search field with a clear button and Escape-to-clear.
 *
 * Unlike `SearchInput`, it does not bind the global `/` shortcut, because a page can hold
 * several tables next to its own page-level search.
 */
export function DataTableSearch({ value, onChange, placeholder, label }: DataTableSearchProps) {
  const inputRef = useRef<HTMLInputElement>(null);

  const clear = () => {
    onChange("");
    inputRef.current?.focus();
  };

  const handleEscape = useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== "Escape" || event.isComposing || event.target !== inputRef.current) return;
    // Radix layers (Dialog, Popover) dismiss from a document capture listener, which runs before
    // any input handler. Intercepting at window capture lets the first Escape only clear the
    // search; with an empty value Escape propagates and can close the containing layer.
    event.preventDefault();
    event.stopPropagation();
    clear();
  });

  const hasValue = value !== "";
  useEffect(() => {
    if (!hasValue) return;
    const targetWindow = inputRef.current?.ownerDocument.defaultView;
    if (!targetWindow) return;
    const listener = (event: KeyboardEvent) => handleEscape(event);
    targetWindow.addEventListener("keydown", listener, { capture: true });
    return () => targetWindow.removeEventListener("keydown", listener, { capture: true });
  }, [hasValue]);

  return (
    <label className="input input-xs sm:input-sm flex w-full min-w-0 items-center gap-2 sm:w-64">
      <Search className="h-4 w-4 shrink-0 text-base-content/40" aria-hidden="true" />
      <input
        ref={inputRef}
        type="search"
        aria-label={label}
        className="min-w-0 grow [&::-webkit-search-cancel-button]:hidden"
        placeholder={placeholder}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
      {value && (
        <button
          type="button"
          onClick={clear}
          aria-label="Clear search"
          title="Clear search (Esc)"
          className="btn btn-ghost btn-xs btn-square"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      )}
    </label>
  );
}
