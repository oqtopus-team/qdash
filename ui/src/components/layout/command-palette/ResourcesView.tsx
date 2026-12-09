"use client";

import { BookMarked, Braces, LayoutGrid, Workflow } from "lucide-react";

import { useListDashboards } from "@/client/dashboard/dashboard";
import { useListFlows } from "@/client/flow/flow";
import { useListTaskKnowledge } from "@/client/task/task";
import { CommandEmpty, CommandGroup } from "@/components/ui/Command";
import { useProject } from "@/contexts/ProjectContext";

import { PaletteItem, type PaletteActions } from "./PaletteItem";
import { usePaletteTasks } from "./usePaletteTasks";

const STALE_TIME_MS = 60_000;

/**
 * Loads what the `/` mode searches. It mounts only while that mode is open, and workflows and
 * task definitions are fetched only for members who can edit the project.
 */
function useResourceSearch() {
  const { canEdit } = useProject();
  const flows = useListFlows(undefined, {
    query: { enabled: canEdit, staleTime: STALE_TIME_MS },
  });
  const tasks = usePaletteTasks(canEdit);
  const knowledge = useListTaskKnowledge({
    query: { staleTime: STALE_TIME_MS },
  });
  const dashboards = useListDashboards({ query: { staleTime: STALE_TIME_MS } });
  return {
    workflows: canEdit ? (flows.data?.data.flows ?? []) : [],
    taskBackend: tasks.backend,
    tasks: canEdit ? tasks.tasks : [],
    knowledge: knowledge.data?.data.items ?? [],
    dashboards: dashboards.data?.data.dashboards ?? [],
    isLoading:
      (canEdit && (flows.isLoading || tasks.isLoading)) ||
      knowledge.isLoading ||
      dashboards.isLoading,
  };
}

/** The `/` mode: jump straight to a workflow, task, knowledge page, or dashboard. */
export function ResourcesView({ actions }: { actions: PaletteActions }) {
  const { workflows, taskBackend, tasks, knowledge, dashboards, isLoading } = useResourceSearch();

  return (
    <>
      <CommandEmpty>{isLoading ? "Loading…" : "No matching files"}</CommandEmpty>
      {workflows.length > 0 && (
        <CommandGroup heading="Workflows">
          {workflows.map((flow) => (
            <PaletteItem
              key={flow.name}
              value={`workflow ${flow.name}`}
              keywords={[flow.description, flow.folder ?? "", ...flow.tags]}
              icon={Workflow}
              label={flow.name}
              hint={flow.folder || "Workflow"}
              onSelect={() => actions.openHref(`/workflow/${encodeURIComponent(flow.name)}`)}
            />
          ))}
        </CommandGroup>
      )}
      {tasks.length > 0 && (
        <CommandGroup heading="Tasks">
          {tasks.map((task) => (
            <PaletteItem
              key={`${task.file_path}-${task.name}`}
              value={`task ${task.name}`}
              keywords={[task.task_type ?? "", task.file_path, taskBackend]}
              icon={Braces}
              label={task.name}
              hint={task.task_type || "Task"}
              onSelect={() =>
                actions.openHref(
                  `/tasks?backend=${encodeURIComponent(taskBackend)}&task=${encodeURIComponent(task.name)}`,
                )
              }
            />
          ))}
        </CommandGroup>
      )}
      {knowledge.length > 0 && (
        <CommandGroup heading="Knowledge">
          {knowledge.map((item) => (
            <PaletteItem
              key={item.name}
              value={`knowledge ${item.name}`}
              keywords={[item.category ?? "", item.summary]}
              icon={BookMarked}
              label={item.name}
              hint={item.category || "Knowledge"}
              onSelect={() => actions.openHref(`/knowledge/${encodeURIComponent(item.name)}`)}
            />
          ))}
        </CommandGroup>
      )}
      {dashboards.length > 0 && (
        <CommandGroup heading="Dashboards">
          {dashboards.map((dashboard) => (
            <PaletteItem
              key={dashboard.dashboard_id}
              value={`dashboard ${dashboard.dashboard_id} ${dashboard.name}`}
              keywords={[dashboard.description, dashboard.owner_username]}
              icon={LayoutGrid}
              label={dashboard.name}
              hint="Dashboard"
              onSelect={() =>
                actions.openHref(`/dashboards/${encodeURIComponent(dashboard.dashboard_id)}`)
              }
            />
          ))}
        </CommandGroup>
      )}
    </>
  );
}
