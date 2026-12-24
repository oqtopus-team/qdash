import { TriangleAlert } from "lucide-react";

export function UnitMismatchNotice({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="status" className="flex items-center gap-1.5 text-xs text-warning">
      <TriangleAlert className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      {message}
    </p>
  );
}
