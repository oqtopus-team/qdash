import { useEffect, useState } from "react";
import { useNavigate } from "@tanstack/react-router";
import { useSearchParams } from "@/hooks/url-state/useSearchParams";

import type { ListForumPostsParams } from "@/schemas";

import type { ForumTargetContext } from "./forumTargets";

export const PAGE_SIZE = 30;

export type CategoryFilter = "all" | NonNullable<ListForumPostsParams["category"]>;
export type SourceFilter = "all" | NonNullable<ListForumPostsParams["source"]>;
export type StatusFilter = "open" | "investigating" | "identified" | "resolved" | "all";

function parseForumPage(value: string | null): number {
  const page = Number.parseInt(value ?? "1", 10);
  return Number.isFinite(page) && page > 0 ? page : 1;
}

function parseForumStatus(value: string | null): StatusFilter {
  if (
    value === "open" ||
    value === "investigating" ||
    value === "identified" ||
    value === "resolved" ||
    value === "all"
  ) {
    return value;
  }
  return "open";
}

/** The chip target a link such as the overview's asks for; both parameters are needed. */
function parseForumTarget(
  chipId: string | null,
  targetId: string | null,
): ForumTargetContext | null {
  if (!chipId || !targetId) return null;
  return { chipId, targetId, targetType: targetId.includes("-") ? "coupling" : "qubit" };
}

function parseForumSource(value: string | null): SourceFilter {
  return value === "agent_feedback" ? value : "all";
}

/** Forum list filters and pagination, mirrored into the `forum_*` URL query parameters. */
export function useForumListState() {
  const navigate = useNavigate();
  const searchParams = useSearchParams();
  const [category, setCategory] = useState<CategoryFilter>(
    () => (searchParams.get("forum_category") as CategoryFilter | null) ?? "all",
  );
  const [labelFilter, setLabelFilter] = useState<string>(
    () => searchParams.get("forum_label") ?? "all",
  );
  const [cooldownFilter, setCooldownFilter] = useState(
    () => searchParams.get("forum_cooldown") ?? "all",
  );
  const [status, setStatus] = useState<StatusFilter>(() =>
    parseForumStatus(searchParams.get("forum_status")),
  );
  const [targetFilter, setTargetFilter] = useState(() =>
    parseForumTarget(searchParams.get("forum_chip"), searchParams.get("forum_target")),
  );
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>(() =>
    parseForumSource(searchParams.get("forum_source")),
  );
  const [searchQuery, setSearchQuery] = useState(() => searchParams.get("forum_q") ?? "");
  const [skip, setSkip] = useState(
    () => (parseForumPage(searchParams.get("forum_page")) - 1) * PAGE_SIZE,
  );

  useEffect(() => {
    const draftKeys = [
      "title",
      "content",
      "category",
      "chip_id",
      "target_id",
      "target_type",
      "cooldown_id",
      "labels",
    ];
    if (!draftKeys.some((key) => searchParams.has(key))) return;
    void navigate({ href: `/forum/new?${searchParams.toString()}`, replace: true });
  }, [navigate, searchParams]);

  const params: ListForumPostsParams = {
    skip,
    limit: PAGE_SIZE,
    category: category === "all" ? undefined : category,
    label: labelFilter === "all" ? undefined : labelFilter,
    cooldown_id: cooldownFilter === "all" ? undefined : cooldownFilter,
    // "all" is sent as is: the API lists open threads when the parameter is missing.
    status,
    chip_id: targetFilter?.chipId,
    target_type: targetFilter?.targetType,
    target_id: targetFilter?.targetId,
    source: sourceFilter === "all" ? undefined : sourceFilter,
    q: searchQuery.trim() || undefined,
  };

  const buildListQuery = (
    nextState: {
      category?: CategoryFilter;
      labelFilter?: string;
      cooldownFilter?: string;
      status?: StatusFilter;
      targetFilter?: null;
      sourceFilter?: SourceFilter;
      searchQuery?: string;
      skip?: number;
    } = {},
  ) => {
    const nextCategory = nextState.category ?? category;
    const nextLabelFilter = nextState.labelFilter ?? labelFilter;
    const nextCooldownFilter = nextState.cooldownFilter ?? cooldownFilter;
    const nextStatus = nextState.status ?? status;
    const nextTargetFilter = nextState.targetFilter === null ? null : targetFilter;
    const nextSourceFilter = nextState.sourceFilter ?? sourceFilter;
    const nextSearchQuery = nextState.searchQuery ?? searchQuery;
    const nextSkip = nextState.skip ?? skip;
    const next = new URLSearchParams();
    const page = Math.floor(nextSkip / PAGE_SIZE) + 1;
    if (page > 1) next.set("forum_page", String(page));
    if (nextCategory !== "all") next.set("forum_category", nextCategory);
    if (nextLabelFilter !== "all") next.set("forum_label", nextLabelFilter);
    if (nextCooldownFilter !== "all") next.set("forum_cooldown", nextCooldownFilter);
    if (nextStatus !== "open") next.set("forum_status", nextStatus);
    if (nextTargetFilter) {
      next.set("forum_chip", nextTargetFilter.chipId);
      next.set("forum_target", nextTargetFilter.targetId);
    }
    if (nextSourceFilter !== "all") next.set("forum_source", nextSourceFilter);
    if (nextSearchQuery.trim()) next.set("forum_q", nextSearchQuery.trim());
    return next.toString();
  };

  const replaceListQuery = (nextState: {
    category?: CategoryFilter;
    labelFilter?: string;
    cooldownFilter?: string;
    status?: StatusFilter;
    targetFilter?: null;
    sourceFilter?: SourceFilter;
    searchQuery?: string;
    skip?: number;
  }) => {
    const next = new URLSearchParams(searchParams.toString());
    next.delete("forum_page");
    next.delete("forum_category");
    next.delete("forum_label");
    next.delete("forum_cooldown");
    next.delete("forum_status");
    next.delete("forum_chip");
    next.delete("forum_target");
    next.delete("forum_source");
    next.delete("forum_q");
    const listQuery = buildListQuery(nextState);
    new URLSearchParams(listQuery).forEach((value, key) => next.set(key, value));
    const query = next.toString();
    void navigate({
      href: query ? `/forum?${query}` : "/forum",
      replace: true,
      resetScroll: false,
    });
  };

  const listReturnQuery = buildListQuery();

  const setCategoryFilter = (nextCategory: CategoryFilter) => {
    setCategory(nextCategory);
    setSkip(0);
    replaceListQuery({ category: nextCategory, skip: 0 });
  };

  const setStatusFilter = (nextStatus: StatusFilter) => {
    setStatus(nextStatus);
    setSkip(0);
    replaceListQuery({ status: nextStatus, skip: 0 });
  };

  const setLabelFilterValue = (nextLabel: string) => {
    setLabelFilter(nextLabel);
    setSkip(0);
    replaceListQuery({ labelFilter: nextLabel, skip: 0 });
  };

  const setCooldownFilterValue = (nextCooldown: string) => {
    setCooldownFilter(nextCooldown);
    setSkip(0);
    replaceListQuery({ cooldownFilter: nextCooldown, skip: 0 });
  };

  const clearTargetFilter = () => {
    setTargetFilter(null);
    setSkip(0);
    replaceListQuery({ targetFilter: null, skip: 0 });
  };

  const setSourceFilterValue = (nextSource: SourceFilter) => {
    setSourceFilter(nextSource);
    setSkip(0);
    replaceListQuery({ sourceFilter: nextSource, skip: 0 });
  };

  const setSearchFilter = (nextSearchQuery: string) => {
    setSearchQuery(nextSearchQuery);
    setSkip(0);
    replaceListQuery({ searchQuery: nextSearchQuery, skip: 0 });
  };

  const clearFilters = () => {
    setCategory("all");
    setLabelFilter("all");
    setCooldownFilter("all");
    setTargetFilter(null);
    setSourceFilter("all");
    setSearchQuery("");
    setSkip(0);
    replaceListQuery({
      category: "all",
      labelFilter: "all",
      cooldownFilter: "all",
      targetFilter: null,
      sourceFilter: "all",
      searchQuery: "",
      skip: 0,
    });
  };

  const hasListFilters =
    category !== "all" ||
    labelFilter !== "all" ||
    cooldownFilter !== "all" ||
    !!targetFilter ||
    sourceFilter !== "all" ||
    !!searchQuery.trim();

  const setPageSkip = (nextSkip: number) => {
    const boundedSkip = Math.max(0, nextSkip);
    setSkip(boundedSkip);
    replaceListQuery({ skip: boundedSkip });
  };

  return {
    category,
    labelFilter,
    cooldownFilter,
    status,
    targetFilter,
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
    clearTargetFilter,
    setSourceFilterValue,
    setSearchFilter,
    clearFilters,
    setPageSkip,
  };
}
