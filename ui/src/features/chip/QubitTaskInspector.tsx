import { AppLink } from "@/components/ui/AppLink";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

import { TaskInspectorPanel } from "./TaskInspectorPanel";

interface QubitTaskInspectorProps {
  chipId: string;
  qid: string;
  taskName: string;
  task: ChipTaskRow | null;
  onOpenHistory: () => void;
  onClose: () => void;
}

/** Inspector of the qubit selected on the chip task canvas, with its live result figure. */
export function QubitTaskInspector({
  chipId,
  qid,
  taskName,
  task,
  onOpenHistory,
  onClose,
}: QubitTaskInspectorProps) {
  return (
    <TaskInspectorPanel
      label={`Qubit ${qid} inspector`}
      badge={`Q${qid}`}
      figureId={qid}
      taskName={taskName}
      task={task}
      stepNoun="qubits"
      onOpenHistory={onOpenHistory}
      onClose={onClose}
      actions={
        <AppLink href={`/chip/${chipId}/qubit/${qid}`} className="btn btn-primary btn-sm">
          Details
        </AppLink>
      }
    />
  );
}
