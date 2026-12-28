import { useMemo, useState } from "react";
import { AppLink } from "@/components/ui/AppLink";
import { AlertCircle, Bot, Plus, RotateCcw, Settings, Tag, XCircle } from "lucide-react";

import { useListCooldowns } from "@/client/cooldown/cooldown";
import { useListForumCategories, useListForumPosts } from "@/client/forum/forum";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageFiltersBar } from "@/components/ui/PageFiltersBar";
import { PageHeader } from "@/components/ui/PageHeader";
import { SearchInput } from "@/components/ui/SearchInput";
import { SelectedLabel } from "@/components/ui/SelectedLabel";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { useAutoAnimate } from "@/hooks/useAutoAnimate";
import { useForumLabels } from "@/hooks/useForumLabels";

import { DEFAULT_FORUM_CATEGORIES, FORUM_STATUSES, toForumCategoryDefinition } from "./categories";
import { ForumCategoryManager } from "./ForumCategoryManager";
import { ForumLabelManager } from "./ForumLabelManager";
import { ForumThreadCard } from "./ForumThreadCard";
import { ForumThreadPreviewSidebar } from "./ForumThreadPreviewSidebar";
import {
  PAGE_SIZE,
  useForumListState,
  type CategoryFilter,
  type StatusFilter,
} from "./useForumListState";
import { formatTargetLabel } from "./forumTargets";

/** Forum page listing threads with filters, category and label management, and thread creation. */
export function ForumPageContent() {
  const { user } = useAuth();
  const { canEdit, isOwner, projectId } = useProject();
  const {
    category,
    labelFilter,
    cooldownFilter,
    targetFilter,
    clearTargetFilter,
    status,
    sourceFilter,
    searchQuery,
    skip,
    params,
    listReturnQuery,
    hasListFilters,
    setCategoryFilter,
    setStatusFilter,
    setLabelFilterValue,
    setCooldownFilterValue,
    setSourceFilterValue,
    setSearchFilter,
    clearFilters,
    setPageSkip,
  } = useForumListState();
  const showsAgentFeedback = sourceFilter === "agent_feedback";
  const [showCategoryManager, setShowCategoryManager] = useState(false);
  const [showLabelManager, setShowLabelManager] = useState(false);
  const [selectedPostId, setSelectedPostId] = useState<string | null>(null);
  const threadListRef = useAutoAnimate<HTMLDivElement>();

  const { data, isLoading, isError, refetch } = useListForumPosts(params, {
    query: { staleTime: 30_000 },
  });
  const posts = data?.data.posts ?? [];
  const total = data?.data.total ?? 0;
  const currentPage = Math.floor(skip / PAGE_SIZE);
  const totalPages = Math.ceil(total / PAGE_SIZE);
  const { data: categoriesResponse } = useListForumCategories(undefined, {
    query: { staleTime: 60_000 },
  });
  const categories = useMemo(
    () =>
      categoriesResponse?.data.categories.map(toForumCategoryDefinition) ??
      DEFAULT_FORUM_CATEGORIES,
    [categoriesResponse?.data.categories],
  );
  const { labels } = useForumLabels();

  const { data: cooldownsResponse } = useListCooldowns(undefined, {
    query: { staleTime: 60_000 },
  });
  const cooldowns = useMemo(
    () =>
      [...(cooldownsResponse?.data.cooldowns ?? [])].sort((a, b) => {
        const aTime = a.started_at ? new Date(a.started_at).getTime() : 0;
        const bTime = b.started_at ? new Date(b.started_at).getTime() : 0;
        return bTime - aTime || b.cooldown_id.localeCompare(a.cooldown_id);
      }),
    [cooldownsResponse?.data.cooldowns],
  );

  return (
    <PageContainer maxWidth>
      <PageHeader
        title="Forum"
        description="Project-wide discussion of calibration work"
        actions={
          <div className="flex flex-wrap gap-2">
            {isOwner && (
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setShowCategoryManager((open) => !open)}
              >
                <Settings data-icon="inline-start" />
                Categories
              </button>
            )}
            {canEdit && (
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => setShowLabelManager((open) => !open)}
              >
                <Tag data-icon="inline-start" />
                Labels
              </button>
            )}
            <AppLink
              className="btn btn-primary btn-sm"
              href={
                listReturnQuery
                  ? `/forum/new?from=${encodeURIComponent(listReturnQuery)}`
                  : "/forum/new"
              }
            >
              <Plus data-icon="inline-start" />
              New Thread
            </AppLink>
          </div>
        }
      />

      <ViewSwitch<StatusFilter>
        ariaLabel="Forum status"
        size="sm"
        className="mb-4 overflow-x-auto"
        value={status}
        onValueChange={setStatusFilter}
        items={[
          ...FORUM_STATUSES.map((item) => ({
            id: item.id as StatusFilter,
            label: item.label,
          })),
          { id: "all" as const, label: "All" },
        ].map((item) => ({
          value: item.id,
          label: (
            <>
              {item.label}
              {status === item.id && !isLoading && <span className="badge badge-sm">{total}</span>}
            </>
          ),
        }))}
      />

      <PageFiltersBar className="mb-4 sm:mb-6">
        <PageFiltersBar.Group className="flex-1">
          <PageFiltersBar.Item label="Search" className="sm:min-w-64 sm:flex-1">
            <SearchInput
              value={searchQuery}
              onChange={setSearchFilter}
              placeholder="Search threads"
              className="w-full"
            />
          </PageFiltersBar.Item>
          <PageFiltersBar.Item label="Category" className="sm:min-w-44">
            <select
              aria-label="Filter by category"
              className="select select-bordered select-sm w-full"
              value={category}
              onChange={(event) => setCategoryFilter(event.target.value as CategoryFilter)}
            >
              <SelectedLabel />
              <option value="all">All categories</option>
              {categories.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </PageFiltersBar.Item>
          <PageFiltersBar.Item label="Label" className="sm:min-w-40">
            <select
              aria-label="Filter by label"
              className="select select-bordered select-sm w-full"
              value={labelFilter}
              onChange={(event) => setLabelFilterValue(event.target.value)}
            >
              <option value="all">All labels</option>
              {labels.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </PageFiltersBar.Item>
          <PageFiltersBar.Item label="Cool-down" className="sm:min-w-52">
            <select
              aria-label="Filter by cool-down"
              className="select select-bordered select-sm w-full"
              value={cooldownFilter}
              onChange={(event) => setCooldownFilterValue(event.target.value)}
            >
              <SelectedLabel />
              <option value="all">All cool-downs</option>
              {cooldowns.map((cooldown) => (
                <option key={cooldown.cooldown_id} value={cooldown.cooldown_id}>
                  {cooldown.cooldown_id}
                  {cooldown.ended_at ? "" : " (active)"}
                </option>
              ))}
            </select>
          </PageFiltersBar.Item>
          {targetFilter && (
            <PageFiltersBar.Item label="Target">
              <button
                type="button"
                className="btn btn-outline btn-sm"
                aria-label={`Clear target filter ${targetFilter.chipId} · ${formatTargetLabel(targetFilter.targetType, targetFilter.targetId)}`}
                onClick={clearTargetFilter}
              >
                {targetFilter.chipId} ·{" "}
                {formatTargetLabel(targetFilter.targetType, targetFilter.targetId)}
                <XCircle data-icon="inline-end" />
              </button>
            </PageFiltersBar.Item>
          )}
          <PageFiltersBar.Item>
            <button
              type="button"
              aria-pressed={showsAgentFeedback}
              className={`btn btn-sm w-full sm:w-auto ${showsAgentFeedback ? "btn-neutral" : "btn-outline"}`}
              onClick={() => setSourceFilterValue(showsAgentFeedback ? "all" : "agent_feedback")}
            >
              <Bot data-icon="inline-start" aria-hidden="true" />
              Agent feedback
            </button>
          </PageFiltersBar.Item>
        </PageFiltersBar.Group>
        {hasListFilters && (
          <PageFiltersBar.Group position="end">
            <button type="button" className="btn btn-ghost btn-sm" onClick={clearFilters}>
              <XCircle data-icon="inline-start" />
              Clear
            </button>
          </PageFiltersBar.Group>
        )}
      </PageFiltersBar>

      {isOwner && (
        <ForumCategoryManager
          categories={categories}
          hidden={!showCategoryManager}
          onCategoryArchived={(categoryId) => {
            if (category === categoryId) {
              setCategoryFilter("all");
            }
          }}
        />
      )}

      {showLabelManager && canEdit && <ForumLabelManager labels={labels} />}

      {!isLoading && !isError && posts.length > 0 && (
        <div className="mb-3 flex items-center justify-between gap-3 text-xs text-base-content/60">
          <span>
            <strong className="font-medium text-base-content">{total}</strong>{" "}
            {total === 1 ? "thread" : "threads"} in this view
          </span>
          {hasListFilters && <span>Filters applied</span>}
        </div>
      )}

      {isLoading ? (
        <div className="flex justify-center py-16">
          <span className="loading loading-spinner loading-lg"></span>
        </div>
      ) : isError ? (
        <div className="alert alert-error alert-soft" role="alert">
          <AlertCircle className="h-5 w-5" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <div className="font-medium">Failed to load forum threads</div>
            <div className="text-sm opacity-80">The discussion list could not be retrieved.</div>
          </div>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => refetch()}>
            <RotateCcw data-icon="inline-start" aria-hidden="true" />
            Retry
          </button>
        </div>
      ) : posts.length === 0 ? (
        <EmptyState
          title={
            hasListFilters
              ? "No matching threads"
              : `No ${status === "all" ? "forum" : status} threads`
          }
          description={
            hasListFilters
              ? "Try clearing filters or changing the selected status."
              : "Start a project discussion to share calibration context with the team."
          }
          emoji="speech-balloon"
          action={
            hasListFilters ? (
              <button type="button" className="btn btn-sm btn-ghost" onClick={clearFilters}>
                Clear filters
              </button>
            ) : (
              <AppLink href="/forum/new" className="btn btn-sm btn-primary">
                <Plus data-icon="inline-start" aria-hidden="true" />
                New thread
              </AppLink>
            )
          }
        />
      ) : (
        <>
          <div ref={threadListRef} className="space-y-3">
            {posts.map((post) => (
              <ForumThreadCard
                key={post.id}
                post={post}
                categories={categories}
                labels={labels}
                isSelected={selectedPostId === post.id}
                onSelect={() => setSelectedPostId(post.id)}
              />
            ))}
          </div>

          {totalPages > 1 && (
            <div className="mt-6 flex items-center justify-center gap-2">
              <button
                className="btn btn-sm btn-ghost"
                disabled={currentPage === 0}
                onClick={() => setPageSkip(skip - PAGE_SIZE)}
              >
                Previous
              </button>
              <span className="text-sm text-base-content/60">
                Page {currentPage + 1} of {totalPages}
              </span>
              <button
                className="btn btn-sm btn-ghost"
                disabled={currentPage >= totalPages - 1}
                onClick={() => setPageSkip(skip + PAGE_SIZE)}
              >
                Next
              </button>
            </div>
          )}
        </>
      )}
      <ForumThreadPreviewSidebar
        postId={selectedPostId}
        categories={categories}
        labels={labels}
        currentUsername={user?.username}
        canEditMetadata={canEdit}
        projectId={projectId}
        returnQuery={listReturnQuery}
        onClose={() => setSelectedPostId(null)}
      />
    </PageContainer>
  );
}
