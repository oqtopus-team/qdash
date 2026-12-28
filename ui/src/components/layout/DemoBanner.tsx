import { Eye } from "lucide-react";

import { DEMO_SETUP_URL } from "@/lib/demo/demoMode";

/** Strip above the navbar of the static demo: nothing here can be run or saved. */
export function DemoBanner() {
  return (
    <aside
      aria-label="Demo notice"
      className="flex flex-wrap items-center justify-center gap-x-2 gap-y-0.5 border-b border-info/30 bg-info/10 px-3 py-1.5 text-center text-xs text-base-content"
    >
      <Eye size={14} className="shrink-0 text-info" aria-hidden="true" />
      <span>
        <span className="font-medium">Read-only demo</span> with recorded simulator data.
      </span>
      <a
        href={DEMO_SETUP_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="link font-medium"
      >
        Run QDash locally
      </a>
    </aside>
  );
}
