/**
 * Shows a deployment's environment name, or nothing when it is empty. Callers pass the
 * server's ENV from `useRuntimeConfig()`.
 */
export function EnvironmentBadge({ env, className }: { env: string; className?: string }) {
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
