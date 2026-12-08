import { useMemo } from "react";

import { useLocation } from "@tanstack/react-router";

/** The current URL's query string as read-only URLSearchParams; updates when it changes. */
export function useSearchParams(): URLSearchParams {
  const searchStr = useLocation({ select: (location) => location.searchStr });
  return useMemo(() => new URLSearchParams(searchStr), [searchStr]);
}
