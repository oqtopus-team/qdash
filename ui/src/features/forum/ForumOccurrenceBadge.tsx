import type { ForumPostResponse } from "@/schemas";

/** How many agent reports a feedback thread stands for, as `×3`; nothing for a single report. */
export function ForumOccurrenceBadge({ post }: { post: ForumPostResponse }) {
  const count = post.agent_feedback?.occurrence_count ?? 1;
  if (count <= 1) return null;
  const description = `Reported ${count} times`;
  return (
    <span className="badge badge-neutral badge-sm shrink-0 tabular-nums" title={description}>
      <span aria-hidden="true">×{count}</span>
      <span className="sr-only">{description}</span>
    </span>
  );
}
