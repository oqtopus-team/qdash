"use client";

import { useMemo } from "react";

import { Combobox } from "@/components/ui/Combobox";

// Generic task type that works with both TaskResponse and TaskInfo
interface TaskWithName {
  name: string;
}

interface TaskSelectorProps {
  tasks: TaskWithName[];
  selectedTask: string;
  onTaskSelect: (taskId: string) => void;
  disabled?: boolean;
  /** Id for the search input so a visible `<label htmlFor>` can name it */
  inputId?: string;
}

const PLACEHOLDER = "Select a task";

/**
 * Component for selecting a task from a list of available tasks
 */
export function TaskSelector({
  tasks,
  selectedTask,
  onTaskSelect,
  disabled = false,
  inputId,
}: TaskSelectorProps) {
  const options = useMemo(
    () => tasks.map((task) => ({ value: task.name, label: task.name })),
    [tasks],
  );

  return (
    <Combobox
      options={options}
      value={selectedTask || null}
      onValueChange={(taskName) => onTaskSelect(taskName ?? "")}
      placeholder={PLACEHOLDER}
      disabled={disabled}
      id={inputId}
      aria-label={inputId ? undefined : "Task"}
    />
  );
}
