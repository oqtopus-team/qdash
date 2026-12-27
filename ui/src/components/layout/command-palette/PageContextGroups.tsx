import { Braces, Gauge } from "lucide-react";

import { CommandGroup } from "@/components/ui/Command";
import { useMetricsConfig } from "@/hooks/useMetricsConfig";
import { currentSearch } from "@/lib/navigation";

import { PaletteItem, type PaletteActions } from "./PaletteItem";
import type { PageScope } from "./paletteState";
import { usePaletteTasks } from "./usePaletteTasks";

/** Task definitions of the active backend; selecting one opens it in the task workbench. */
function TaskScopeGroup({ actions }: { actions: PaletteActions }) {
  const { backend, tasks } = usePaletteTasks(true);
  if (tasks.length === 0) return null;

  const taskHref = (taskName: string) => {
    // Keep the project and chip filters, but drop the previous task's execution selection.
    const params = new URLSearchParams(currentSearch());
    params.set("backend", backend);
    params.set("task", taskName);
    params.delete("execution");
    params.delete("executionChip");
    params.delete("executionTarget");
    return `/tasks?${params.toString()}`;
  };

  return (
    <CommandGroup heading="Open task">
      {tasks.map((task) => (
        <PaletteItem
          key={`${task.file_path}-${task.name}`}
          value={`${task.name} task`}
          keywords={[task.task_type ?? "", task.file_path, backend]}
          icon={Braces}
          label={task.name}
          hint={task.task_type || "Other"}
          onSelect={() => actions.openHref(taskHref(task.name))}
        />
      ))}
    </CommandGroup>
  );
}

type MetricType = "qubit" | "coupling";

/** Overview jumps to the metric's section; Metrics switches the metric shown in the URL. */
function MetricScopeGroup({
  scope,
  actions,
}: {
  scope: "overview" | "metrics";
  actions: PaletteActions;
}) {
  const { qubitMetrics, couplingMetrics } = useMetricsConfig(true);
  if (qubitMetrics.length === 0 && couplingMetrics.length === 0) return null;
  const isMetrics = scope === "metrics";

  const metricsHref = (metricType: MetricType, metricKey: string) => {
    const params = new URLSearchParams(currentSearch());
    if (metricType === "qubit") params.delete("type");
    else params.set("type", "coupling");
    if (metricKey === "t1") params.delete("metric");
    else params.set("metric", metricKey);
    const query = params.toString();
    return query ? `/metrics?${query}` : "/metrics";
  };

  const selectMetric = (metricType: MetricType, metricKey: string) => {
    if (isMetrics) {
      actions.openHref(metricsHref(metricType, metricKey));
      return;
    }
    actions.close();
    window.setTimeout(() => {
      document
        .getElementById(`overview-${metricType}-metric-${metricKey}`)
        ?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 0);
  };

  const metrics = [
    ...qubitMetrics.map((metric) => ({
      ...metric,
      type: "qubit" as const,
      hint: "Qubit",
    })),
    ...couplingMetrics.map((metric) => ({
      ...metric,
      type: "coupling" as const,
      hint: "Coupling",
    })),
  ];

  return (
    <CommandGroup heading={isMetrics ? "Switch metric" : "Overview metrics"}>
      {metrics.map((metric) => (
        <PaletteItem
          key={`${metric.type}-${metric.key}`}
          value={`${metric.title} ${metric.type} metric`}
          keywords={[metric.key, "overview", metric.type]}
          icon={Gauge}
          label={metric.title}
          hint={metric.hint}
          onSelect={() => selectMetric(metric.type, metric.key)}
        />
      ))}
    </CommandGroup>
  );
}

/** The items of the page scope chip, listed ahead of the global commands. */
export function PageContextGroups({
  scope,
  actions,
}: {
  scope: PageScope;
  actions: PaletteActions;
}) {
  if (scope === "tasks") return <TaskScopeGroup actions={actions} />;
  return <MetricScopeGroup scope={scope} actions={actions} />;
}
