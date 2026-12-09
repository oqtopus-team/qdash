"use client";

import { CalendarDays, Crosshair, Tag, UserRound } from "lucide-react";

import { SelectedLabel } from "@/components/ui/SelectedLabel";
import type { ForumPostResponse } from "@/schemas";

import {
  getForumCategory,
  type ForumCategoryDefinition,
  type ForumLabelDefinition,
} from "./categories";
import { ForumLabelPicker } from "./ForumLabelSelector";
import { formatCooldownPeriod } from "./forumTargets";
import type { ForumThreadMetadata } from "./useForumThreadMetadata";

/** Inline editor for a forum thread's category, target, cooldown, assignee, and labels. */
export function ForumThreadMetadataEditor({
  post,
  categories,
  labels,
  hasTarget,
  metadata,
}: {
  post: ForumPostResponse;
  categories: ForumCategoryDefinition[];
  labels: ForumLabelDefinition[];
  hasTarget: boolean;
  metadata: ForumThreadMetadata;
}) {
  const {
    updateMutation,
    members,
    chips,
    cooldowns,
    selectedCooldown,
    targetDraftChipId,
    setTargetDraftChipId,
    targetDraftType,
    setTargetDraftType,
    targetDraftId,
    setTargetDraftId,
    cooldownDraftId,
    setCooldownDraftId,
    updateMetadata,
    togglePostLabel,
    saveTargetMetadata,
    clearTargetMetadata,
    saveCooldownMetadata,
    saveAssigneeMetadata,
  } = metadata;
  const CategoryIcon = getForumCategory(post.category, categories).icon;

  return (
    <section className="rounded-lg border border-base-300 bg-base-200/40 p-3">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="text-xs font-medium text-base-content/60">Metadata</h3>
        {updateMutation.isPending && <span className="loading loading-spinner loading-xs" />}
      </div>
      <div className="space-y-4">
        <label className="block space-y-1">
          <span className="flex items-center gap-2 text-xs font-medium text-base-content/50">
            {CategoryIcon && <CategoryIcon className="h-3.5 w-3.5" />}
            Category
          </span>
          <select
            className="select select-bordered select-sm w-full"
            value={post.category}
            disabled={updateMutation.isPending}
            onChange={(event) => updateMetadata({ category: event.target.value })}
          >
            <SelectedLabel />
            {categories.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </label>

        <div className="space-y-2">
          <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
            <Crosshair className="h-3.5 w-3.5" />
            Target
          </div>
          <select
            className="select select-bordered select-xs w-full"
            value={targetDraftChipId}
            disabled={updateMutation.isPending}
            onChange={(event) => {
              const nextChipId = event.target.value;
              setTargetDraftChipId(nextChipId);
              setCooldownDraftId("");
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
              disabled={updateMutation.isPending}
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
              disabled={updateMutation.isPending}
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
              disabled={updateMutation.isPending || !hasTarget}
            >
              Clear
            </button>
          </div>
        </div>

        <label className="block space-y-1">
          <span className="flex items-center gap-2 text-xs font-medium text-base-content/50">
            <CalendarDays className="h-3.5 w-3.5" />
            Cooldown
          </span>
          <select
            className="select select-bordered select-xs w-full"
            value={cooldownDraftId}
            onChange={(event) => saveCooldownMetadata(event.target.value)}
            disabled={!targetDraftChipId || updateMutation.isPending}
          >
            <SelectedLabel />
            <option value="">No cooldown</option>
            {cooldowns.map((cooldown) => (
              <option key={cooldown.cooldown_id} value={cooldown.cooldown_id}>
                {cooldown.cooldown_id}
                {formatCooldownPeriod(cooldown) ? ` - ${formatCooldownPeriod(cooldown)}` : ""}
              </option>
            ))}
          </select>
          {selectedCooldown && (
            <span className="block text-xs text-base-content/55">
              {formatCooldownPeriod(selectedCooldown)}
            </span>
          )}
        </label>

        <label className="block space-y-1">
          <span className="flex items-center gap-2 text-xs font-medium text-base-content/50">
            <UserRound className="h-3.5 w-3.5" />
            Assignee
          </span>
          <select
            className="select select-bordered select-xs w-full"
            value={post.assignee_username ?? ""}
            onChange={(event) => saveAssigneeMetadata(event.target.value)}
            disabled={updateMutation.isPending}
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
        </label>

        <div className="space-y-2">
          <div className="flex items-center gap-2 text-xs font-medium text-base-content/50">
            <Tag className="h-3.5 w-3.5" />
            Labels
          </div>
          <ForumLabelPicker
            labels={labels}
            selectedLabels={post.labels ?? []}
            onToggle={togglePostLabel}
            disabled={updateMutation.isPending}
          />
        </div>
      </div>
    </section>
  );
}
