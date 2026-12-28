import { ExternalLink, MessageSquare, MessageSquarePlus } from "lucide-react";

import { AppLink } from "@/components/ui/AppLink";
import { useForumLabels } from "@/hooks/useForumLabels";

import { formatForumPostTitle, getForumLabel } from "../forum/categories";
import { ForumLabelBadge } from "../forum/ForumLabelBadge";
import {
  formatTargetLabel,
  forumDraftHref,
  forumTargetListHref,
  useLinkedForumPosts,
} from "./targetForumLinks";

const MAX_LISTED_POSTS = 8;

interface LinkedForumPanelProps {
  chipId: string;
  /** "0" for a qubit, "0-1" for a coupling. */
  targetId: string;
  /** Limits the listed topics to one cooldown, and prefills it in a new topic. */
  cooldownId?: string | null;
}

/** Forum topics linked to one qubit or coupling, with a link that starts a new one. */
export function LinkedForumPanel({ chipId, targetId, cooldownId }: LinkedForumPanelProps) {
  const { posts, total } = useLinkedForumPosts(chipId, targetId, cooldownId);
  const { labels: forumLabels } = useForumLabels();
  const listedPosts = posts.slice(0, MAX_LISTED_POSTS);
  const remaining = total - listedPosts.length;

  return (
    <section className="space-y-3" aria-label="Linked forum discussions">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2 text-sm font-medium">
            <MessageSquare className="h-4 w-4 text-info" aria-hidden="true" />
            Linked forum discussions
          </div>
          <p className="mt-0.5 text-xs text-base-content/60">
            {formatTargetLabel(targetId)} ·{" "}
            {cooldownId ? `Cooldown ${cooldownId}` : "All cooldowns"}
          </p>
        </div>
        <AppLink
          href={forumDraftHref(chipId, targetId, cooldownId)}
          className="btn btn-xs btn-outline"
        >
          <MessageSquarePlus data-icon="inline-start" />
          New topic
        </AppLink>
      </div>
      {posts.length > 0 ? (
        <ul className="space-y-1.5 text-xs">
          {listedPosts.map((post) => (
            <li key={post.id}>
              <AppLink
                href={`/forum/${post.id}`}
                className="flex items-center justify-between gap-2 rounded-md border border-base-300 bg-base-100 px-3 py-2 hover:bg-base-200"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">
                    {formatForumPostTitle(post.title, post.number)}
                  </span>
                  {(post.labels ?? []).length > 0 && (
                    <span className="mt-1 flex flex-wrap gap-1">
                      {(post.labels ?? []).map((label) => (
                        <ForumLabelBadge
                          key={label}
                          size="xs"
                          label={getForumLabel(label, forumLabels)}
                        />
                      ))}
                    </span>
                  )}
                </span>
                <span className="flex shrink-0 items-center gap-1 text-base-content/60">
                  {post.reply_count ?? 0} replies
                  <ExternalLink className="h-3 w-3" aria-hidden="true" />
                </span>
              </AppLink>
            </li>
          ))}
          {remaining > 0 && (
            <li>
              <AppLink
                href={forumTargetListHref(chipId, targetId, cooldownId)}
                className="link link-primary"
              >
                +{remaining} more {remaining === 1 ? "discussion" : "discussions"}
              </AppLink>
            </li>
          )}
        </ul>
      ) : (
        <p className="rounded-md border border-dashed border-base-300 bg-base-100 p-4 text-center text-xs text-base-content/60">
          No linked forum discussions yet.
        </p>
      )}
    </section>
  );
}
