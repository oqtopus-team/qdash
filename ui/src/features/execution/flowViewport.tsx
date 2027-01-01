import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

import { useStoreApi, type Transform } from "@xyflow/react";

/** A pan or zoom has to rest this long before the cards follow it. */
export const VIEWPORT_SETTLE_MS = 100;
const IDENTITY_TRANSFORM: Transform = [0, 0, 1];

type FlowStore = ReturnType<typeof useStoreApi>;

/**
 * The store of the enclosing React Flow, handed down by `FlowViewportBridge`. Null outside a flow,
 * where React Flow's own hooks would throw: a matrix card rendered alone in a test is drawn
 * unzoomed.
 */
const FlowStoreContext = createContext<FlowStore | null>(null);

/** Inside a `ReactFlowProvider`, gives the nodes below access to the flow's viewport. */
export function FlowViewportBridge({ children }: { children: ReactNode }) {
  const store = useStoreApi();
  return <FlowStoreContext.Provider value={store}>{children}</FlowStoreContext.Provider>;
}

/**
 * The flow's `[x, y, zoom]` once a pan or zoom has rested for `VIEWPORT_SETTLE_MS`, so a card
 * neither re-culls its thumbnails nor redraws on every frame of a gesture. Identity outside a flow.
 */
export function useSettledTransform(): Transform {
  const store = useContext(FlowStoreContext);
  const [transform, setTransform] = useState<Transform>(
    () => store?.getState().transform ?? IDENTITY_TRANSFORM,
  );
  useEffect(() => {
    if (!store) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A change between the first render and this subscription is caught up here.
    const current = store.getState().transform;
    setTransform((previous) => (previous === current ? previous : current));
    const unsubscribe = store.subscribe((state, previous) => {
      if (state.transform === previous.transform) return;
      clearTimeout(timer);
      timer = setTimeout(() => setTransform(state.transform), VIEWPORT_SETTLE_MS);
    });
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, [store]);
  return transform;
}
