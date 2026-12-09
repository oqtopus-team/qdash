"use client";

import { AppLink } from "@/components/ui/AppLink";
import { CalendarDays, ClipboardList, Crosshair, Tag, UserRound } from "lucide-react";

import { SelectedLabel } from "@/components/ui/SelectedLabel";
import { UserAvatar } from "@/components/ui/UserAvatar";
import type { ForumPostResponse } from "@/schemas";

import {
  FORUM_STATUSES,
  type ForumLabelDefinition,
  formatForumPostNumber,
  getForumCategory,
  getForumLabel,
  getForumStatus,
} from "../categories";
import { ForumLabelBadge } from "../ForumLabelBadge";
import { ForumLabelPicker } from "../ForumLabelSelector";
import {
  type ForumTargetContext,
  type ForumTargetType,
  formatCooldownPeriod,
  formatTargetLabel,
} from "../forumTargets";
import type { useForumDetailData } from "./useForumDetailData";

type ForumDetailData = ReturnType<typeof useForumDetailData>;

function dashboardTargetHref(context: ForumTargetContext): string {
  if (context.targetType === "qubit") return `/chip/${context.chipId}/qubit/${context.targetId}`;
  return `/overview?chip=${encodeURIComponent(context.chipId)}&type=coupling`;
}

/** Metadata sidebar for a forum thread: category, target, related items, and triage fields. */
export function ForumDetailSidebar({
  post,
  categories,
  chips,
  cooldowns,
  members,
  labels,
  targetContext,
  relatedTaskResults,
  relatedThreads,
  canManageMetadata,
  isUpdating,
  targetDraftChipId,
  targetDraftType,
  targetDraftId,
  cooldownDraftId,
  setTargetDraftChipId,
  setTargetDraftType,
  setTargetDraftId,
  onUpdateMetadata,
  saveTargetMetadata,
  clearTargetMetadata,
  saveCooldownMetadata,
  saveAssigneeMetadata,
  togglePostLabel,
}: Pick<
  ForumDetailData,
  "categories" | "chips" | "cooldowns" | "members" | "relatedTaskResults" | "relatedThreads"
> & {
  post: ForumPostResponse;
  labels: ForumLabelDefinition[];
  targetContext: ForumTargetContext | null;
  canManageMetadata: boolean;
  isUpdating: boolean;
  targetDraftChipId: string;
  targetDraftType: ForumTargetType;
  targetDraftId: string;
  cooldownDraftId: string;
  setTargetDraftChipId: (chipId: string) => void;
  setTargetDraftType: (targetType: ForumTargetType) => void;
  setTargetDraftId: (targetId: string) => void;
  onUpdateMetadata: (update: { category?: string; status?: ForumPostResponse["status"] }) => void;
  saveTargetMetadata: (
    nextChipId?: string,
    nextTargetType?: ForumTargetType,
    nextTargetId?: string,
  ) => void;
  clearTargetMetadata: () => void;
  saveCooldownMetadata: (cooldownId: string) => void;
  saveAssigneeMetadata: (assigneeUsername: string) => void;
  togglePostLabel: (label: string) => void;
}) {
  const category = getForumCategory(post.category, categories);
  const CategoryIcon = category.icon;
  const statusDef = getForumStatus(post.status);
  const StatusIcon = statusDef.icon;
  const selectedCooldown = cooldowns.find((cooldown) => cooldown.cooldown_id === cooldownDraftId);
  const currentPostCooldown = cooldowns.find(
    (cooldown) => cooldown.cooldown_id === post.cooldown_id,
  );

  return (
    <aside className="space-y-5 border-t border-base-300 pt-4 lg:border-l lg:border-t-0 lg:pl-5 lg:pt-0">
      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <CategoryIcon className="h-3.5 w-3.5" />
          Category
        </div>
        {canManageMetadata ? (
          <select
            className="select select-bordered select-sm w-full"
            value={post.category}
            disabled={isUpdating}
            onChange={(event) => onUpdateMetadata({ category: event.target.value })}
          >
            <SelectedLabel />
            {categories.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        ) : (
          <span className={`badge badge-sm ${category.badgeClass}`}>{category.label}</span>
        )}
      </section>

      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <Crosshair className="h-3.5 w-3.5" />
          Target
        </div>
        {post.task_id && (
          <AppLink
            href={`/task-results/${encodeURIComponent(post.task_id)}`}
            className="btn btn-outline btn-sm w-full justify-start gap-2 normal-case"
            title={post.task_id}
          >
            <ClipboardList className="h-3.5 w-3.5" />
            <span className="min-w-0 truncate">
              {post.task_result
                ? `${post.task_result.task_name} · Q${post.task_result.qid} · ${post.task_result.status}`
                : `Task result ${post.task_id.slice(0, 8)}`}
            </span>
          </AppLink>
        )}
        {targetContext && (
          <AppLink
            href={dashboardTargetHref(targetContext)}
            className="btn btn-outline btn-sm w-full justify-start gap-2 normal-case"
          >
            <Crosshair className="h-3.5 w-3.5" />
            <span className="min-w-0 truncate">
              {formatTargetLabel(targetContext.targetType, targetContext.targetId)} ·{" "}
              {targetContext.chipId}
            </span>
          </AppLink>
        )}
        {canManageMetadata ? (
          <div className="space-y-2">
            <select
              className="select select-bordered select-xs w-full"
              value={targetDraftChipId}
              onChange={(event) => {
                const nextChipId = event.target.value;
                setTargetDraftChipId(nextChipId);
                saveTargetMetadata(nextChipId, targetDraftType, targetDraftId);
              }}
            >
              <SelectedLabel />
              <option value="">Select chip</option>
              {chips.map((chip) => (
                <option key={chip.chip_id} value={chip.chip_id}>
                  {chip.chip_id}
                </option>
              ))}
            </select>
            <div className="grid grid-cols-[96px_1fr] gap-2">
              <select
                className="select select-bordered select-xs w-full"
                value={targetDraftType}
                onChange={(event) => {
                  const nextType = event.target.value === "coupling" ? "coupling" : "qubit";
                  setTargetDraftType(nextType);
                  saveTargetMetadata(targetDraftChipId, nextType, targetDraftId);
                }}
              >
                <option value="qubit">Qubit</option>
                <option value="coupling">Coupling</option>
              </select>
              <input
                className="input input-bordered input-xs w-full"
                value={targetDraftId}
                onChange={(event) => setTargetDraftId(event.target.value)}
                onBlur={() => saveTargetMetadata()}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.currentTarget.blur();
                  }
                }}
                placeholder={targetDraftType === "coupling" ? "0-1" : "0"}
              />
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                className="btn btn-ghost btn-xs"
                onClick={clearTargetMetadata}
                disabled={isUpdating || !targetContext}
              >
                Clear
              </button>
            </div>
          </div>
        ) : (
          !targetContext && <span className="text-xs text-base-content/45">No linked target</span>
        )}
      </section>

      {targetContext && (
        <section className="space-y-3 rounded-lg border border-base-300 bg-base-100 p-3">
          <div className="text-xs font-medium text-base-content/50">Related</div>
          <div className="space-y-2">
            <div className="text-xs font-medium text-base-content/60">Recent task results</div>
            {relatedTaskResults.length > 0 ? (
              <div className="space-y-1.5">
                {relatedTaskResults.map((task) => (
                  <AppLink
                    key={task.task_id}
                    href={`/task-results/${task.task_id}`}
                    className="block rounded-md border border-base-300 px-2 py-1.5 text-xs hover:border-primary/50"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="min-w-0 truncate font-mono text-primary">
                        {task.task_id}
                      </span>
                      <span className="badge badge-xs badge-ghost">{task.status}</span>
                    </div>
                    <div className="mt-0.5 truncate text-base-content/55">{task.task_name}</div>
                  </AppLink>
                ))}
              </div>
            ) : (
              <div className="text-xs text-base-content/45">No recent task results</div>
            )}
          </div>
          <div className="space-y-2">
            <div className="text-xs font-medium text-base-content/60">Related threads</div>
            {relatedThreads.length > 0 ? (
              <div className="space-y-1.5">
                {relatedThreads.map((thread) => (
                  <AppLink
                    key={thread.id}
                    href={`/forum/${thread.id}`}
                    className="block rounded-md border border-base-300 px-2 py-1.5 text-xs hover:border-primary/50"
                  >
                    <div className="truncate font-medium">
                      {formatForumPostNumber(thread.number)} {thread.title || "Untitled thread"}
                    </div>
                    <div className="mt-0.5 text-base-content/55">
                      {getForumStatus(thread.status).label}
                    </div>
                  </AppLink>
                ))}
              </div>
            ) : (
              <div className="text-xs text-base-content/45">No related threads</div>
            )}
          </div>
          <AppLink
            href={dashboardTargetHref(targetContext)}
            className="btn btn-outline btn-xs w-full justify-start"
          >
            {targetContext.targetType === "qubit"
              ? "Open qubit dashboard"
              : "Open coupling dashboard"}
          </AppLink>
        </section>
      )}

      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <CalendarDays className="h-3.5 w-3.5" />
          Cooldown
        </div>
        {canManageMetadata ? (
          <div className="space-y-2">
            <select
              className="select select-bordered select-xs w-full"
              value={cooldownDraftId}
              onChange={(event) => saveCooldownMetadata(event.target.value)}
              disabled={!targetDraftChipId || isUpdating}
            >
              <SelectedLabel />
              <option value="">No cooldown</option>
              {cooldowns.map((cooldown) => (
                <option key={cooldown.cooldown_id} value={cooldown.cooldown_id}>
                  {cooldown.cooldown_id}
                  {formatCooldownPeriod(cooldown) ? ` · ${formatCooldownPeriod(cooldown)}` : ""}
                </option>
              ))}
            </select>
            {selectedCooldown && (
              <div className="text-xs text-base-content/55">
                {formatCooldownPeriod(selectedCooldown)}
              </div>
            )}
          </div>
        ) : post.cooldown_id ? (
          <div className="space-y-1">
            <span className="badge badge-sm badge-outline">{post.cooldown_id}</span>
            {currentPostCooldown && (
              <div className="text-xs text-base-content/55">
                {formatCooldownPeriod(currentPostCooldown)}
              </div>
            )}
          </div>
        ) : (
          <span className="text-xs text-base-content/45">No cooldown</span>
        )}
      </section>

      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <UserRound className="h-3.5 w-3.5" />
          Assignee
        </div>
        {canManageMetadata ? (
          <select
            className="select select-bordered select-xs w-full"
            value={post.assignee_username ?? ""}
            onChange={(event) => saveAssigneeMetadata(event.target.value)}
            disabled={isUpdating}
          >
            <SelectedLabel />
            <option value="">Unassigned</option>
            {members.map((member) => (
              <option key={member.username} value={member.username}>
                {member.display_name
                  ? `${member.display_name} (@${member.username})`
                  : member.username}
              </option>
            ))}
          </select>
        ) : post.assignee_username ? (
          <span className="inline-flex items-center gap-2 text-sm text-base-content/70">
            <UserRound className="h-4 w-4 text-base-content/45" />
            {post.assignee_username}
          </span>
        ) : (
          <span className="text-xs text-base-content/45">Unassigned</span>
        )}
      </section>

      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <Tag className="h-3.5 w-3.5" />
          Labels
        </div>
        {canManageMetadata ? (
          <ForumLabelPicker
            labels={labels}
            selectedLabels={post.labels ?? []}
            onToggle={togglePostLabel}
            disabled={isUpdating}
          />
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {(post.labels ?? []).length > 0 ? (
              (post.labels ?? []).map((label) => (
                <ForumLabelBadge key={label} label={getForumLabel(label, labels)} />
              ))
            ) : (
              <span className="text-xs text-base-content/45">No labels</span>
            )}
          </div>
        )}
      </section>

      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <StatusIcon className="h-3.5 w-3.5" />
          Status
        </div>
        {canManageMetadata ? (
          <select
            className="select select-bordered select-xs w-full"
            value={post.status ?? "open"}
            onChange={(event) =>
              onUpdateMetadata({ status: event.target.value as ForumPostResponse["status"] })
            }
            disabled={isUpdating}
          >
            {FORUM_STATUSES.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        ) : (
          <span className={`badge badge-sm gap-1 ${statusDef.badgeClass}`}>
            <StatusIcon className="h-3.5 w-3.5" />
            {statusDef.label}
          </span>
        )}
      </section>

      <section className="space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
          <UserRound className="h-3.5 w-3.5" />
          Author
        </div>
        <div className="flex items-center gap-2">
          <UserAvatar username={post.username} size={24} />
          <span className="text-sm font-medium">{post.username}</span>
        </div>
      </section>
    </aside>
  );
}
