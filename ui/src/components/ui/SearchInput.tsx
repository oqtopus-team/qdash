import { Search, X } from "lucide-react";
import { useIsPresent } from "motion/react";
import { useRef } from "react";

import { IconSwap } from "@/components/ui/IconSwap";
import { usePageSearchHotkey } from "@/hooks/usePageSearchHotkey";

interface SearchInputProps {
  /** Current input value */
  value: string;
  /** Called with the new value on every keystroke */
  onChange: (value: string) => void;
  /**
   * Called when the clear (X) button is clicked.
   * Defaults to clearing the value via `onChange("")`.
   */
  onClear?: () => void;
  /** Placeholder text */
  placeholder?: string;
  /**
   * Additional CSS classes applied to the wrapping label.
   * Use this to control width, e.g. `"w-full max-w-sm"` or `"flex-1 max-w-sm"`.
   */
  className?: string;
}

function ClearButton({ onClear }: { onClear: () => void }) {
  // The button outlives the query while it fades out; it must not take focus or clicks then.
  const isPresent = useIsPresent();
  return (
    <button
      type="button"
      onClick={onClear}
      inert={!isPresent}
      aria-label="Clear search"
      title="Clear search (Esc)"
      className="btn btn-ghost btn-xs btn-square"
    >
      <X className="h-4 w-4" aria-hidden="true" />
    </button>
  );
}

/**
 * Search/filter text input with a leading search icon and a clear button.
 *
 * Renders as a DaisyUI `input` label so the icon and clear button stay aligned
 * with the field. Shared across list/search pages for a consistent look.
 */
export function SearchInput({
  value,
  onChange,
  onClear,
  placeholder,
  className = "w-full max-w-sm",
}: SearchInputProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const pageSearchProps = usePageSearchHotkey(inputRef);
  const handleClear = () => {
    if (onClear) onClear();
    else onChange("");
    inputRef.current?.focus();
  };

  return (
    <label className={`input input-sm flex min-w-0 items-center gap-2 ${className}`}>
      <Search className="h-4 w-4 shrink-0 text-base-content/40" />
      <input
        ref={inputRef}
        type="text"
        {...pageSearchProps}
        aria-label={placeholder || "Search"}
        className="min-w-0 grow"
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape" && !event.nativeEvent.isComposing && value) {
            event.preventDefault();
            event.stopPropagation();
            handleClear();
          }
        }}
      />
      <span className="relative flex h-6 w-6 shrink-0 items-center justify-center">
        <IconSwap state={value ? "clear" : "hint"}>
          {value ? (
            <ClearButton onClear={handleClear} />
          ) : (
            <kbd
              className="hidden rounded border border-base-300 px-1 text-xs text-base-content/60 sm:inline"
              title="Press / to focus search; Esc to clear"
              aria-hidden="true"
            >
              /
            </kbd>
          )}
        </IconSwap>
      </span>
    </label>
  );
}
