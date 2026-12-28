import React from "react";

interface PageContainerProps {
  children: React.ReactNode;
  className?: string;
  /** Use max-width constraint for content-heavy pages */
  maxWidth?: boolean;
  /**
   * Fill the height under the app chrome with a flex column, so a `flex-1` child takes what the
   * others leave. For pages whose main content scrolls inside itself.
   */
  fill?: boolean;
}

/**
 * Unified page container component for consistent padding and background.
 *
 * Usage:
 * ```tsx
 * <PageContainer>
 *   <PageHeader title="..." />
 *   {content}
 * </PageContainer>
 * ```
 */
export function PageContainer({
  children,
  className = "",
  maxWidth = false,
  fill = false,
}: PageContainerProps) {
  const layout = fill ? "flex h-full flex-col py-2.5 md:py-3" : "min-h-screen py-6 md:py-8";
  // A page that switches between `fill` and `maxWidth` keeps its elements, and so its focus.
  const inner = fill ? "flex min-h-0 flex-1 flex-col" : maxWidth ? "max-w-[1600px] mx-auto" : null;
  return (
    // The right gutter widens to `--agent-tab-inset` while the layout's Ask Agent tab floats
    // over that edge; max() keeps it from adding to the usual gutter.
    <div
      className={`w-full bg-base-100/50 pl-4 pr-[max(1rem,var(--agent-tab-inset,0px))] md:pl-6 md:pr-[max(1.5rem,var(--agent-tab-inset,0px))] ${layout} ${className}`}
    >
      {inner ? <div className={inner}>{children}</div> : children}
    </div>
  );
}
