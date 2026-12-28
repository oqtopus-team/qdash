import { Info } from "lucide-react";
import type { ReactNode } from "react";

interface FeatureUnavailableNoticeProps {
  /** For the `aria-describedby` of the controls the notice explains. */
  id?: string;
  /** What cannot be used, such as "Agent is not available". */
  title: string;
  /** Why, as the server reports it. */
  reason: string;
  /** What still works or does not on this page. */
  children?: ReactNode;
  className?: string;
}

/** Says that this deployment lacks a feature, in place of a control that would only fail. */
export function FeatureUnavailableNotice({
  id,
  title,
  reason,
  children,
  className = "",
}: FeatureUnavailableNoticeProps) {
  return (
    <div
      id={id}
      role="note"
      className={`alert alert-info alert-soft items-start text-sm ${className}`}
    >
      <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <div className="min-w-0 text-left text-base-content">
        <p className="font-medium">{title}</p>
        <p>{reason}</p>
        {children && <p className="mt-1">{children}</p>}
      </div>
    </div>
  );
}
