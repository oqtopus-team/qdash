import type { FilterResultSummary } from "@/schemas";

/** What a filter decided, in counts: "12 of 14 qubits passed · 2 excluded · 1 undecided". */
export function filterResultText(result: FilterResultSummary): string {
  const { input_count, eligible_count, excluded_count, pending_count } = result;
  return [
    `${eligible_count} of ${input_count} ${input_count === 1 ? "qubit" : "qubits"} passed`,
    excluded_count > 0 && `${excluded_count} excluded`,
    pending_count > 0 && `${pending_count} undecided`,
  ]
    .filter(Boolean)
    .join(" · ");
}
