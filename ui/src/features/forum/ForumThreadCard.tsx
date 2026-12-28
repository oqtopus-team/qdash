import { CalendarDays, ClipboardList, Crosshair, MessageSquare, UserRound } from "lucide-react";

import { MarkdownContent } from "@/components/ui/MarkdownContent";
import { UserAvatar } from "@/components/ui/UserAvatar";
import { formatRelativeTime } from "@/lib/utils/datetime";
import type { ForumPostResponse } from "@/schemas";

import {
  formatForumPostNumber,
  getForumCategory,
  getForumLabel,
  getForumStatus,
  isForumTerminalStatus,
  type ForumCategoryDefinition,
  type ForumLabelDefinition,
} from "./categories";
import { ForumLabelBadge } from "./ForumLabelBadge";
import { ForumOccurrenceBadge } from "./ForumOccurrenceBadge";
import { formatTargetLabel, postTargetContext } from "./forumTargets";

function taskStatusClass(status: string): string {
  if (status === "completed" || status === "success") return "badge-success";
  if (status === "failed") return "badge-error";
  if (status === "running") return "badge-warning";
  return "badge-ghost";
}

/** Clickable forum thread summary card shown in the thread list. */
export function ForumThreadCard({
  post,
  categories,
  labels,
  isSelected,
  onSelect,
}: {
  post: ForumPostResponse;
  categories: ForumCategoryDefinition[];
  labels: ForumLabelDefinition[];
  isSelected: boolean;
  onSelect: () => void;
}) {
  const category = getForumCategory(post.category, categories);
  const targetContext = postTargetContext(post);
  const Icon = category.icon;
  const displayNumber = formatForumPostNumber(post.number);
  const postLabels = post.labels ?? [];
  const statusDef = getForumStatus(post.status);
  const StatusIcon = statusDef.icon;
  const isTerminal = isForumTerminalStatus(post.status);

  return (
    <article
      role="button"
      tabIndex={0}
      onClick={onSelect}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelect();
        }
      }}
      className={`cursor-pointer rounded-lg border bg-base-100 transition-colors hover:border-primary/40 ${
        isSelected ? "border-primary/60 ring-1 ring-primary/20" : "border-base-300"
      } ${isTerminal ? "opacity-70" : ""}`}
    >
      <div className="flex gap-3 p-3 sm:p-4">
        <div className="hidden pt-0.5 sm:block">
          <UserAvatar username={post.username} size={30} />
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0 flex-1">
              <h2 className="line-clamp-2 text-sm font-medium leading-6 text-base-content">
                {displayNumber && (
                  <span className="mr-2 font-mono text-xs font-medium text-base-content/50">
                    {displayNumber}
                  </span>
                )}
                {post.title || "Untitled thread"}
              </h2>
            </div>

            <div className="flex shrink-0 flex-wrap items-center gap-1.5">
              <ForumOccurrenceBadge post={post} />
              <span
                className={`badge badge-sm gap-1 ${category.badgeClass}`}
                title={category.label}
              >
                <Icon className="h-3 w-3" />
                {category.shortLabel}
              </span>
              {postLabels.map((labelKey) => (
                <ForumLabelBadge key={labelKey} label={getForumLabel(labelKey, labels)} />
              ))}
              <span className={`badge badge-sm gap-1 ${statusDef.badgeClass}`}>
                <StatusIcon className="h-3 w-3" />
                {statusDef.label}
              </span>
            </div>
          </div>

          <div className="mt-1 line-clamp-1 text-sm leading-6 text-base-content/60">
            <MarkdownContent content={post.content} preview />
          </div>

          <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-base-content/50">
            <span>{post.username}</span>
            <span>Updated {formatRelativeTime(post.updated_at ?? post.created_at)}</span>
            {post.assignee_username && (
              <span className="inline-flex items-center gap-1">
                <UserRound className="h-3.5 w-3.5" />
                {post.assignee_username}
              </span>
            )}
            <span className="inline-flex items-center gap-1">
              <MessageSquare className="h-3.5 w-3.5" />
              {post.reply_count ?? 0}
            </span>
            {targetContext && (
              <span className="inline-flex min-w-0 items-center gap-1">
                <Crosshair className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">
                  {formatTargetLabel(targetContext.targetType, targetContext.targetId)} ·{" "}
                  {targetContext.chipId}
                </span>
              </span>
            )}
            {post.cooldown_id && (
              <span className="inline-flex items-center gap-1">
                <CalendarDays className="h-3.5 w-3.5" />
                {post.cooldown_id}
              </span>
            )}
            {post.task_result && (
              <span
                className="inline-flex min-w-0 items-center gap-1"
                title={`Task result ${post.task_result.task_id}`}
              >
                <ClipboardList className="h-3.5 w-3.5 shrink-0" />
                <span className="truncate">
                  {post.task_result.task_name} · Q{post.task_result.qid}
                </span>
                <span className={`badge badge-xs ${taskStatusClass(post.task_result.status)}`}>
                  {post.task_result.status}
                </span>
              </span>
            )}
          </div>
        </div>
      </div>
    </article>
  );
}
