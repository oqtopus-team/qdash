import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";

import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/Popover";
import { formatDateTime } from "@/lib/utils/datetime";

import type { NoteEntryWithMetric, TargetNoteEntry } from "./MetricNotePanel";

export interface ForumLinkEntry {
  id: string;
  number?: number | null;
  title?: string | null;
  labels?: string[];
  status?: string | null;
  replyCount?: number | null;
}

function targetNoteComments(targetNote: TargetNoteEntry) {
  return (targetNote.comments ?? []).filter((comment) => comment.content?.trim());
}

function hasTargetNoteContent(targetNote: TargetNoteEntry): boolean {
  return !!targetNote.content.trim() || targetNoteComments(targetNote).length > 0;
}

/** What the tooltip of one grid cell shows. */
export interface MetricNoteTooltipContent {
  /** Header — e.g. "Q5 · T1: 23.4 us". */
  header: string;
  /** Shared target-level note for this qubit/coupling. */
  targetNote?: TargetNoteEntry;
  /** Legacy note for the current metric, if any. */
  current?: NoteEntryWithMetric;
  /** Notes for the same target on other metrics. Renders as a list. */
  others?: NoteEntryWithMetric[];
  /** Linked forum discussions for this target in the selected context. */
  forumLinks?: ForumLinkEntry[];
}

/** Attribute a grid cell names its target with (`data-tooltip-target={id}`); the layer reads it. */
const TOOLTIP_TARGET_ATTRIBUTE = "data-tooltip-target";

/** Hover delay before the first tooltip opens, matching the app's Radix tooltips. */
const OPEN_DELAY_MS = 350;
/** Within this long after one closes, the next opens without the delay. */
const SKIP_DELAY_MS = 150;

function MetricNoteTooltipBody({
  header,
  targetNote,
  current,
  others,
  forumLinks,
  hasNotes,
}: MetricNoteTooltipContent & { hasNotes: boolean }) {
  const hasForumLinks = !!forumLinks && forumLinks.length > 0;
  const hasTargetNote = targetNote ? hasTargetNoteContent(targetNote) : false;
  const targetComments = targetNote ? targetNoteComments(targetNote) : [];
  return (
    <>
      {hasNotes ? (
        <>
          <div className="font-medium tabular-nums">{header}</div>
          {hasTargetNote && targetNote && (
            <div className="space-y-1.5 border-l-2 border-warning pl-2">
              <div className="text-xs text-warning">
                pinned summary
                {targetComments.length > 0 ? ` (${targetComments.length})` : ""}
              </div>
              {targetNote.content.trim() && (
                <div>
                  <p className="whitespace-pre-wrap break-words">{targetNote.content}</p>
                  <div className="text-xs text-base-content/50 mt-0.5">
                    {targetNote.username || "-"}
                    {targetNote.updatedAt ? ` · ${formatDateTime(targetNote.updatedAt)}` : ""}
                  </div>
                </div>
              )}
              {targetComments.length > 0 && (
                <ul className="space-y-1.5">
                  {targetComments.slice(-3).map((comment) => (
                    <li key={comment.comment_id || `${comment.created_by}-${comment.created_at}`}>
                      <p className="whitespace-pre-wrap break-words">{comment.content}</p>
                      <div className="text-xs text-base-content/50 mt-0.5">
                        {comment.created_by || "-"}
                        {comment.created_at ? ` · ${formatDateTime(comment.created_at)}` : ""}
                      </div>
                    </li>
                  ))}
                  {targetComments.length > 3 && (
                    <li className="text-xs text-base-content/50">
                      +{targetComments.length - 3} earlier entries
                    </li>
                  )}
                </ul>
              )}
            </div>
          )}
          {current && (
            <div className="border-l-2 border-base-300 pl-2">
              <div className="text-xs text-base-content/60">legacy metric note</div>
              <p className="whitespace-pre-wrap break-words">{current.content}</p>
              <div className="text-xs text-base-content/50 mt-0.5">
                {current.username} · {formatDateTime(current.updatedAt)}
              </div>
            </div>
          )}
          {hasForumLinks && (
            <div className="space-y-1.5 border-l-2 border-info pl-2">
              <div className="text-xs text-info">
                linked forum discussions ({forumLinks.length})
              </div>
              <ul className="space-y-1.5">
                {forumLinks.slice(0, 6).map((post) => (
                  <li key={post.id}>
                    <div className="font-medium text-xs">
                      {post.number ? `#${post.number} ` : ""}
                      {post.title?.trim() || "Untitled discussion"}
                    </div>
                    <div className="text-xs text-base-content/50">
                      {post.status || "open"} · {post.replyCount ?? 0} replies
                      {post.labels && post.labels.length > 0 ? ` · ${post.labels.join(", ")}` : ""}
                    </div>
                  </li>
                ))}
                {forumLinks.length > 6 && (
                  <li className="text-xs text-base-content/50">
                    +{forumLinks.length - 6} more discussions
                  </li>
                )}
              </ul>
            </div>
          )}
          {others && others.length > 0 && (
            <div className="space-y-1.5">
              <div className="text-xs text-base-content/60">
                legacy notes on other metrics ({others.length})
              </div>
              <ul className="space-y-1.5">
                {others.map((n) => (
                  <li key={n.metricKey} className="border-l-2 border-base-300 pl-2">
                    <div className="font-medium text-xs">{n.metricTitle}</div>
                    <p className="whitespace-pre-wrap break-words text-base-content/80">
                      {n.content}
                    </p>
                    <div className="text-xs text-base-content/50">
                      {n.username} · {formatDateTime(n.updatedAt)}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      ) : (
        header
      )}
    </>
  );
}

function hasAnyNotes({ targetNote, current, others, forumLinks }: MetricNoteTooltipContent) {
  return (
    (targetNote ? hasTargetNoteContent(targetNote) : false) ||
    !!current ||
    (!!others && others.length > 0) ||
    (!!forumLinks && forumLinks.length > 0)
  );
}

function cellOf(node: EventTarget | null, container: HTMLElement): HTMLElement | null {
  if (!(node instanceof Element)) return null;
  const cell = node.closest<HTMLElement>(`[${TOOLTIP_TARGET_ATTRIBUTE}]`);
  return cell && container.contains(cell) ? cell : null;
}

interface MetricNoteTooltipLayerProps {
  /** The grid whose cells carry `data-tooltip-target`. */
  containerRef: RefObject<HTMLElement | null>;
  /** The tooltip of the cell for this target, or null for none. */
  getContent: (targetId: string) => MetricNoteTooltipContent | null;
}

/**
 * One tooltip for every cell of a grid, instead of a Radix Tooltip per cell: it listens on the
 * grid for hover and keyboard focus, shows the value and notes of the cell under the pointer or
 * focus above it, and flips when the viewport edge is near. The focused cell is described by the
 * tooltip (`aria-describedby`) while it is open, and Escape closes it. Its own state lives here,
 * so moving between cells re-renders the tooltip only, never the grid.
 */
export function MetricNoteTooltipLayer({ containerRef, getContent }: MetricNoteTooltipLayerProps) {
  const [active, setActive] = useState<{
    id: string;
    anchor: HTMLElement;
  } | null>(null);
  const tooltipId = useId();
  const activeRef = useRef(active);
  useEffect(() => {
    activeRef.current = active;
  });

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    let openTimer: ReturnType<typeof setTimeout> | null = null;
    let closedAt = 0;
    const cancelOpen = () => {
      if (openTimer !== null) clearTimeout(openTimer);
      openTimer = null;
    };
    const open = (cell: HTMLElement) => {
      cancelOpen();
      const id = cell.getAttribute(TOOLTIP_TARGET_ATTRIBUTE);
      if (id === null) return;
      activeRef.current = { id, anchor: cell };
      setActive(activeRef.current);
    };
    const close = () => {
      cancelOpen();
      if (activeRef.current) closedAt = Date.now();
      activeRef.current = null;
      setActive(null);
    };

    const onPointerOver = (event: PointerEvent) => {
      const cell = cellOf(event.target, container);
      if (!cell || cell === activeRef.current?.anchor) return;
      if (activeRef.current || Date.now() - closedAt < SKIP_DELAY_MS) {
        open(cell);
        return;
      }
      cancelOpen();
      openTimer = setTimeout(() => open(cell), OPEN_DELAY_MS);
    };
    const onPointerOut = (event: PointerEvent) => {
      const from = cellOf(event.target, container);
      if (!from || cellOf(event.relatedTarget, container) === from) return;
      cancelOpen();
      // A cell with keyboard focus keeps its tooltip when the pointer passes over it.
      if (activeRef.current?.anchor === from && document.activeElement !== from) close();
    };
    const onFocusIn = (event: FocusEvent) => {
      const cell = cellOf(event.target, container);
      if (cell) open(cell);
    };
    const onFocusOut = (event: FocusEvent) => {
      const from = cellOf(event.target, container);
      if (from && activeRef.current?.anchor === from) close();
    };

    // Scrolling the grid or anything around it moves the cell away from its tooltip, as a
    // Radix tooltip closes when its trigger scrolls; a pending hover open is dropped too.
    const onScroll = (event: Event) => {
      if (openTimer === null && !activeRef.current) return;
      const target = event.target;
      if (target instanceof Node && target !== document && !target.contains(container)) return;
      close();
    };

    window.addEventListener("scroll", onScroll, { capture: true, passive: true });
    container.addEventListener("pointerover", onPointerOver);
    container.addEventListener("pointerout", onPointerOut);
    container.addEventListener("focusin", onFocusIn);
    container.addEventListener("focusout", onFocusOut);
    return () => {
      cancelOpen();
      window.removeEventListener("scroll", onScroll, { capture: true });
      container.removeEventListener("pointerover", onPointerOver);
      container.removeEventListener("pointerout", onPointerOut);
      container.removeEventListener("focusin", onFocusIn);
      container.removeEventListener("focusout", onFocusOut);
    };
  }, [containerRef]);

  // The open tooltip describes its cell, as a Radix tooltip describes its trigger.
  const anchor = active?.anchor ?? null;
  useLayoutEffect(() => {
    if (!anchor) return;
    anchor.setAttribute("aria-describedby", tooltipId);
    return () => anchor.removeAttribute("aria-describedby");
  }, [anchor, tooltipId]);

  const anchorRef = useMemo(() => (anchor ? { current: anchor } : null), [anchor]);
  // A cell that left the grid (new data, another topology) takes its tooltip with it.
  const content = active && active.anchor.isConnected ? getContent(active.id) : null;

  return (
    <MetricNoteTooltipPopover
      id={tooltipId}
      anchorRef={anchorRef}
      content={content}
      onDismiss={() => setActive(null)}
    />
  );
}

/** Anything a tooltip can be placed against: a cell element or a canvas item's box. */
interface TooltipAnchor {
  getBoundingClientRect: () => DOMRect;
}

interface MetricNoteTooltipPopoverProps {
  id: string;
  /** Where the tooltip points; null keeps it closed. */
  anchorRef: RefObject<TooltipAnchor> | null;
  /** What it shows; null keeps it closed. */
  content: MetricNoteTooltipContent | null;
  onDismiss: () => void;
}

/**
 * The value-and-notes tooltip of one target, placed above `anchorRef` and flipped near the
 * viewport edge. It never takes the pointer or focus; the grid or canvas keeps both.
 */
export function MetricNoteTooltipPopover({
  id,
  anchorRef,
  content,
  onDismiss,
}: MetricNoteTooltipPopoverProps) {
  const hasNotes = content ? hasAnyNotes(content) : false;
  return (
    <Popover
      open={content !== null && anchorRef !== null}
      onOpenChange={(next) => {
        if (!next) onDismiss();
      }}
    >
      {anchorRef && <PopoverAnchor virtualRef={anchorRef} />}
      {content && anchorRef && (
        <PopoverContent
          id={id}
          role="tooltip"
          side="top"
          // The pointer and focus stay on the grid; the tooltip never takes either.
          onOpenAutoFocus={(event) => event.preventDefault()}
          onCloseAutoFocus={(event) => event.preventDefault()}
          onInteractOutside={(event) => event.preventDefault()}
          className={`pointer-events-none z-[1400] rounded-[var(--radius-field)] border border-base-content/10 text-xs shadow-lg ${
            hasNotes
              ? "max-w-md max-h-[min(28rem,var(--radix-popover-content-available-height))] overflow-hidden space-y-2 px-3 py-2"
              : "max-w-72 px-3 py-2 tabular-nums"
          }`}
        >
          <MetricNoteTooltipBody {...content} hasNotes={hasNotes} />
        </PopoverContent>
      )}
    </Popover>
  );
}

/** The tooltip's value and notes as static content, for a panel that shows one target. */
export function MetricNoteSummary({ content }: { content: MetricNoteTooltipContent }) {
  return <MetricNoteTooltipBody {...content} hasNotes={hasAnyNotes(content)} />;
}
