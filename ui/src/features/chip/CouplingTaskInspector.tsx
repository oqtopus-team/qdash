import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

import { TaskInspectorPanel } from "./TaskInspectorPanel";

interface CouplingTaskInspectorProps {
  couplingId: string;
  taskName: string;
  task: ChipTaskRow | null;
  onOpenHistory: () => void;
  onClose: () => void;
}

/** Inspector of the coupling selected on the chip task canvas, with its live result figure. */
export function CouplingTaskInspector({
  couplingId,
  taskName,
  task,
  onOpenHistory,
  onClose,
}: CouplingTaskInspectorProps) {
  return (
    <TaskInspectorPanel
      label={`Coupling ${couplingId} inspector`}
      badge={couplingId.replace("-", " → ")}
      figureId={couplingId}
      taskName={taskName}
      task={task}
      stepNoun="couplings"
      onOpenHistory={onOpenHistory}
      onClose={onClose}
    />
  );
}
