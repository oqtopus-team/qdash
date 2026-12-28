import { useHotkey } from "@tanstack/react-hotkeys";
import type { RefObject } from "react";

import { appHotkeys } from "@/lib/appHotkeys";
import { isCharacterShortcutBlocked } from "@/lib/utils/keyboard";

const FOCUS_SEARCH = appHotkeys["search.focus"];

const PAGE_SEARCH_PROPS = {
  "data-focus-search": "",
  "aria-keyshortcuts": FOCUS_SEARCH.defaultHotkey,
} as const;

/** The first search field that is laid out; `/` focuses it and no other. */
function firstVisibleSearchInput(): HTMLInputElement | null {
  const inputs = document.querySelectorAll<HTMLInputElement>("input[data-focus-search]");
  return Array.from(inputs).find((input) => input.getClientRects().length > 0) ?? null;
}

/**
 * Lets `/` focus and select a search field. Spread the returned attributes on its input. A hidden
 * field, such as on an inactive tab, and any field after the first visible one stay out of the
 * way.
 */
export function usePageSearchHotkey(
  inputRef: RefObject<HTMLInputElement | null>,
): typeof PAGE_SEARCH_PROPS {
  useHotkey(
    FOCUS_SEARCH,
    () => {
      inputRef.current?.focus();
      inputRef.current?.select();
    },
    {
      // Several pages mount more than one search field; only the first visible one is enabled.
      conflictBehavior: "allow",
      enabled: () =>
        inputRef.current !== null &&
        firstVisibleSearchInput() === inputRef.current &&
        !isCharacterShortcutBlocked(),
    },
  );
  return PAGE_SEARCH_PROPS;
}
