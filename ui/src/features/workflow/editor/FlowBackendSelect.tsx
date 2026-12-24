import { useListBackends } from "@/client/backend/backend";
import { SelectedLabel } from "@/components/ui/SelectedLabel";

interface BackendOption {
  name: string;
  label: string;
}

/**
 * The target backend of a saved flow, whose work pool runs it. "" runs the flow on the
 * deployment default backend. The options are every backend `GET /backends` lists, including
 * configured and project-only backends without a task catalog. A saved backend that is not
 * listed, or not yet loaded, stays selectable, so opening the flow never changes it.
 */
export function FlowBackendSelect({
  id,
  name,
  value,
  onChange,
  describedBy,
}: {
  id: string;
  name?: string;
  value: string;
  onChange: (value: string) => void;
  describedBy?: string;
}) {
  const { data } = useListBackends();
  const listed: BackendOption[] = (data?.data?.backends ?? []).map((backend) => ({
    name: backend.name,
    label:
      backend.display_name && backend.display_name !== backend.name
        ? `${backend.display_name} (${backend.name})`
        : backend.name,
  }));
  const options =
    value && !listed.some((option) => option.name === value)
      ? [...listed, { name: value, label: value }]
      : listed;
  return (
    <select
      id={id}
      name={name}
      className="select select-bordered select-sm w-full"
      value={value}
      aria-describedby={describedBy}
      onChange={(event) => onChange(event.target.value)}
    >
      <SelectedLabel />
      <option value="">Default backend</option>
      {options.map((option) => (
        <option key={option.name} value={option.name}>
          {option.label}
        </option>
      ))}
    </select>
  );
}
