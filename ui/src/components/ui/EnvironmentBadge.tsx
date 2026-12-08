"use client";

import { useRuntimeConfig } from "@/contexts/RuntimeConfigContext";

/**
 * Shows the deployment's environment name (the server's ENV), or nothing when unset.
 */
export function EnvironmentBadge({ className }: { className?: string }) {
  const { env } = useRuntimeConfig();

  if (!env) {
    return null;
  }

  return (
    <div
      className={`badge badge-primary font-medium ${className ?? "badge-md"}`}
      title={`Environment: ${env}`}
    >
      {env}
    </div>
  );
}
