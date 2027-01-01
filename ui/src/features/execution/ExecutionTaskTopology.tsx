import { useMemo, useState } from "react";

import type { ExecutionGraphNode, ExecutionGraphResponse, ListTaskResultsParams } from "@/schemas";

import { Combobox } from "@/components/ui/Combobox";
import { ViewSwitch } from "@/components/ui/ViewSwitch";
import { ExecutionTopologyView } from "@/features/execution/ExecutionTopologyView";
import { nodeTaskResultsParams } from "@/features/execution/executionDagGroups";
import {
  type StepTargetPlan,
  targetPlanEntities,
  targetPlanOfStep,
} from "@/features/execution/executionTargetPlan";
import {
  type TopologyMode,
  buildTaskOccurrences,
  nodeOccurrenceOptions,
  taskRowOf,
} from "@/features/execution/executionTopologyTasks";
import { TASK_RESULTS_MAX_LIMIT } from "@/features/execution/useEntityTaskRows";
import { useBrowseTaskResultItems } from "@/hooks/useBrowseQueries";
import { useElementVisibility } from "@/hooks/useElementVisibility";

interface ExecutionTaskTopologyProps {
  chipId: string;
  executionName: string;
  executionStatus: string;
  graph: ExecutionGraphResponse;
  /** The target plan of each step, empty when the execution recorded none. */
  targetPlans: readonly StepTargetPlan[];
  /** How often to reload the shown tasks while the execution runs; false once it has ended. */
  pollInterval: number | false;
  /**
   * The call selected on the page, shared with the Flow tab. Given, it is shown when it ran on
   * the chosen kind of target, and the page is told of every change; absent, the card keeps its
   * own pick.
   */
  selectedNodeId?: string | null;
  onSelectNode?: (nodeId: string | null) => void;
  /** The qubit or coupling selected on the page, shared with the Flow tab. */
  selectedTarget?: string | null;
  onSelectTarget?: (target: string | null) => void;
}

/**
 * The kind of target the card opens on: couplings when the page's selection is a coupling or a
 * call that only ran on couplings, else qubits.
 */
function openingMode(
  nodes: readonly ExecutionGraphNode[],
  selectedNodeId: string | null | undefined,
  selectedTarget: string | null | undefined,
): TopologyMode {
  const hasCouplingCalls = nodeOccurrenceOptions(nodes, "2q").length > 0;
  if (!hasCouplingCalls) return "1q";
  if (selectedTarget?.includes("-")) return "2q";
  if (!selectedNodeId) return "1q";
  const runsOn = (mode: TopologyMode) =>
    nodeOccurrenceOptions(nodes, mode).some(({ key }) => key === selectedNodeId);
  return !runsOn("1q") && runsOn("2q") ? "2q" : "1q";
}

/**
 * The results of one planned call on the chip layout. The calls to pick from come from the
 * execution graph, and only the task results of the picked one are requested, while the card is on
 * screen: on a large chip each reload takes several requests.
 */
export function ExecutionTaskTopology({
  chipId,
  executionName,
  executionStatus,
  graph,
  targetPlans,
  pollInterval,
  selectedNodeId,
  onSelectNode,
  selectedTarget,
  onSelectTarget,
}: ExecutionTaskTopologyProps) {
  const [mode, setMode] = useState<TopologyMode>(() =>
    openingMode(graph.nodes, selectedNodeId, selectedTarget),
  );
  const { ref, isVisible, hasBeenVisible } = useElementVisibility<HTMLDivElement>();
  // The call and run picked in the filters; empty or stale picks fall back to the first one.
  const [pickedNodeId, setPickedNodeId] = useState("");
  const [pickedRunKey, setPickedRunKey] = useState("");
  const [planShown, setPlanShown] = useState(true);

  const nodeOptions = useMemo(() => nodeOccurrenceOptions(graph.nodes, mode), [graph.nodes, mode]);
  const requestedNodeId = selectedNodeId || pickedNodeId;
  const activeNodeId = (
    nodeOptions.find((option) => option.key === requestedNodeId) ?? nodeOptions[0]
  )?.key;
  const activeNode = graph.nodes.find((node) => node.node_id === activeNodeId);

  const pickNode = (nodeId: string | null) => {
    setPickedNodeId(nodeId ?? "");
    setPickedRunKey("");
    onSelectNode?.(nodeId);
  };
  const changeMode = (nextMode: TopologyMode) => {
    setMode(nextMode);
    // The other kind of target has its own calls; the page follows the first of them.
    pickNode(nodeOccurrenceOptions(graph.nodes, nextMode)[0]?.key ?? null);
    onSelectTarget?.(null);
  };

  const plan = useMemo(() => {
    const stepPlan = targetPlanOfStep(targetPlans, activeNode?.step_id);
    return stepPlan && targetPlanEntities(stepPlan, mode);
  }, [targetPlans, activeNode?.step_id, mode]);

  // A call on a large chip has more results than one request returns.
  const pageCount = activeNode ? Math.ceil(activeNode.total / TASK_RESULTS_MAX_LIMIT) : 0;
  const pages = activeNode
    ? Array.from({ length: pageCount }, (_, page): ListTaskResultsParams => ({
        ...nodeTaskResultsParams(graph.execution_id, activeNode),
        skip: page * TASK_RESULTS_MAX_LIMIT,
        limit: TASK_RESULTS_MAX_LIMIT,
        include_counts: false,
      }))
    : [];
  const { items, isLoading, isError } = useBrowseTaskResultItems(pages, {
    refetchInterval: pollInterval,
    enabled: isVisible,
  });
  const tasks = useMemo(() => items.map(taskRowOf), [items]);

  // One call that ran more than once on a target is drawn one run at a time.
  const runs = useMemo(() => buildTaskOccurrences(tasks, mode), [tasks, mode]);
  const activeRunKey =
    (runs.options.find((option) => option.key === pickedRunKey) ?? runs.options[0])?.key ?? "";
  const shownCount = tasks.filter((task) => runs.keyByTask.get(task) === activeRunKey).length;

  return (
    <div ref={ref} className="card bg-base-100 p-4 sm:p-6">
      <div className="flex flex-col sm:flex-row sm:justify-between sm:items-center gap-2 mb-4">
        <div>
          <h2 className="text-sm font-medium">Task Topology</h2>
          <p className="mt-1 text-xs text-base-content/60">
            {shownCount} {mode === "2q" ? "coupling" : "one-qubit"} tasks shown on the chip layout
          </p>
        </div>
        <ViewSwitch
          ariaLabel="Topology target"
          size="sm"
          value={mode}
          onValueChange={changeMode}
          items={[
            { value: "1q", label: "Qubit" },
            { value: "2q", label: "Coupling" },
          ]}
        />
      </div>

      <div className="flex flex-col sm:flex-row gap-2 sm:gap-4">
        <div className="form-control flex-1 min-w-0">
          <label className="label py-1" htmlFor="execution-task-filter">
            <span className="label-text text-xs font-medium">Task Name</span>
          </label>
          <Combobox
            id="execution-task-filter"
            options={nodeOptions.map(({ key, label }) => ({ value: key, label }))}
            value={activeNodeId ?? null}
            onValueChange={pickNode}
            placeholder="Select task"
          />
        </div>
        {runs.options.length > 1 && (
          <div className="form-control min-w-0 sm:w-40">
            <label className="label py-1" htmlFor="execution-run-filter">
              <span className="label-text text-xs font-medium">Run</span>
            </label>
            <Combobox
              id="execution-run-filter"
              options={runs.options.map(({ key }, index) => ({
                value: key,
                label: `Run ${index + 1}`,
              }))}
              value={activeRunKey || null}
              onValueChange={(runKey) => setPickedRunKey(runKey ?? "")}
              placeholder="Select run"
            />
          </div>
        )}
      </div>

      {isError && (
        <p role="alert" className="mt-4 rounded-box bg-error/10 px-3 py-2 text-sm">
          Some task results could not be loaded
        </p>
      )}
      {isLoading || !hasBeenVisible ? (
        <p
          role="status"
          className="mt-4 flex items-center justify-center gap-2 py-12 text-sm text-base-content/60"
        >
          <span className="loading loading-spinner loading-sm" aria-hidden="true" />
          Loading task results
        </p>
      ) : (
        <ExecutionTopologyView
          chipId={chipId}
          executionId={graph.execution_id}
          executionName={executionName}
          executionStatus={executionStatus}
          tasks={tasks}
          pollInterval={isVisible ? pollInterval : false}
          topologyMode={mode}
          occurrenceKey={activeRunKey}
          plan={plan}
          planShown={planShown}
          onPlanShownChange={setPlanShown}
          selectedTarget={selectedTarget}
          onSelectTarget={onSelectTarget}
        />
      )}
    </div>
  );
}
