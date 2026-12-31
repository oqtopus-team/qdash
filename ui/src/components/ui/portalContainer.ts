import { createContext, useContext } from "react";

/** The enclosing modal surface, which makes the rest of the page inert, or `null` outside one. */
export const PortalContainerContext = createContext<HTMLElement | null>(null);

/** Returns the element a popup should portal into, or `null` to use the document body. */
export function usePortalContainer(): HTMLElement | null {
  return useContext(PortalContainerContext);
}
