"use client";

import { MessagesSquare, Play, Target } from "lucide-react";
import { useSearchParams } from "@/hooks/url-state/useSearchParams";
import { useEffect, useState } from "react";

import { useListCalibrationSessions } from "@/client/calibration-session/calibration-session";
import { useListChips } from "@/client/chip/chip";
import { useListExecutions } from "@/client/execution/execution";
import { useListForumPosts } from "@/client/forum/forum";
import { CommandEmpty, CommandGroup } from "@/components/ui/Command";

import { PaletteItem, type PaletteActions } from "./PaletteItem";

const STALE_TIME_MS = 60_000;
const RESULT_LIMIT = 20;
/** Thread search runs on the server, so wait for a pause in typing before asking it. */
const FORUM_SEARCH_DEBOUNCE_MS = 200;

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

/**
 * Loads what the `#` mode searches. It mounts only while that mode is open. Executions come from
 * the chip in the URL, or the first chip when the page has none.
 */
function useItemSearch(search: string) {
  const searchParams = useSearchParams();
  const forumQuery = useDebouncedValue(search.trim(), FORUM_SEARCH_DEBOUNCE_MS);
  const forum = useListForumPosts(
    { status: "all", limit: RESULT_LIMIT, q: forumQuery || undefined },
    { query: { staleTime: STALE_TIME_MS } },
  );
  const sessions = useListCalibrationSessions(
    { limit: RESULT_LIMIT },
    { query: { staleTime: STALE_TIME_MS } },
  );
  const urlChipId = searchParams.get("chip") ?? "";
  const chips = useListChips({
    query: { enabled: !urlChipId, staleTime: STALE_TIME_MS },
  });
  const chipId = urlChipId || chips.data?.data.chips[0]?.chip_id || "";
  const executions = useListExecutions(
    { chip_id: chipId, limit: RESULT_LIMIT },
    { query: { enabled: !!chipId, staleTime: STALE_TIME_MS } },
  );
  return {
    forumQuery,
    threads: forum.data?.data.posts ?? [],
    sessions: sessions.data?.data.items ?? [],
    executions: executions.data?.data.executions ?? [],
    isLoading:
      forum.isLoading ||
      sessions.isLoading ||
      (!urlChipId && chips.isLoading) ||
      (!!chipId && executions.isLoading),
  };
}

/** The `#` mode: jump to a forum thread, calibration session, or execution. */
export function ItemsView({ search, actions }: { search: string; actions: PaletteActions }) {
  const { forumQuery, threads, sessions, executions, isLoading } = useItemSearch(search);

  return (
    <>
      <CommandEmpty>{isLoading ? "Loading…" : "No matching items"}</CommandEmpty>
      {threads.length > 0 && (
        <CommandGroup heading="Forum threads">
          {threads.map((post) => {
            const title = post.title || post.content.slice(0, 80);
            return (
              <PaletteItem
                // The server already matched the query, possibly in the body, so the query is a
                // keyword that keeps the result through cmdk's own filter. cmdk reads keywords
                // only when an item registers, so the key and value change with the query to
                // register the item again instead of filtering on the previous query's keyword.
                key={`${post.id}:${forumQuery}`}
                value={`thread ${post.id} ${post.number ?? ""} ${title} ${forumQuery}`}
                keywords={forumQuery ? [forumQuery, post.category] : [post.category]}
                icon={MessagesSquare}
                label={post.number != null ? `#${post.number} ${title}` : title}
                hint={post.status ?? "Thread"}
                onSelect={() => actions.openHref(`/forum/${encodeURIComponent(post.id)}`)}
              />
            );
          })}
        </CommandGroup>
      )}
      {sessions.length > 0 && (
        <CommandGroup heading="Calibration sessions">
          {sessions.map((session) => (
            <PaletteItem
              key={session.calibration_session_id}
              value={`session ${session.calibration_session_id} ${session.objective}`}
              keywords={[session.chip_id, session.status, session.created_by]}
              icon={Target}
              label={session.objective || session.calibration_session_id}
              hint={`${session.chip_id} · ${session.status}`}
              onSelect={() =>
                actions.openHref(
                  `/calibration-sessions/${encodeURIComponent(session.calibration_session_id)}`,
                )
              }
            />
          ))}
        </CommandGroup>
      )}
      {executions.length > 0 && (
        <CommandGroup heading="Executions">
          {executions.map((execution) => (
            <PaletteItem
              key={execution.execution_id}
              value={`execution ${execution.execution_id} ${execution.name}`}
              keywords={[execution.status, execution.username ?? "", ...execution.tags]}
              icon={Play}
              label={execution.name}
              hint={execution.status}
              onSelect={() =>
                actions.openHref(`/executions/${encodeURIComponent(execution.execution_id)}`)
              }
            />
          ))}
        </CommandGroup>
      )}
    </>
  );
}
