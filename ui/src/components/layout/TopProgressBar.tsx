import { useRouterState } from "@tanstack/react-router";

/**
 * A thin bar across the top of the window while the router loads the next page. It follows
 * the active theme's primary color; surfaces stay flat, so it has no glow.
 */
export function TopProgressBar() {
  const isLoading = useRouterState({ select: (state) => state.isLoading });
  if (!isLoading) return null;
  return (
    <div
      aria-hidden="true"
      data-testid="route-progress"
      className="pointer-events-none fixed inset-x-0 top-0 z-[1600] h-[3px] origin-left bg-primary animate-route-progress"
    />
  );
}
