import { useLocation } from "@tanstack/react-router";
import { useRef } from "react";

import { useSearchParams } from "@/hooks/url-state/useSearchParams";

/**
 * The page's path and query string. The router reports the next page's URL while this page is
 * still on screen; a page that filters live must not read its filters from that URL.
 */
export function usePageSearchParams(): { pathname: string; searchParams: URLSearchParams } {
  const pathname = useLocation({ select: (location) => location.pathname });
  const searchParams = useSearchParams();
  const page = useRef({ pathname, searchParams });
  if (pathname === page.current.pathname) page.current = { pathname, searchParams };
  return page.current;
}
