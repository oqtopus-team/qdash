import type { ProjectRole } from "@/schemas";

/** Returns the DaisyUI badge class for a project role. */
export function roleBadgeClass(role: ProjectRole) {
  if (role === "owner") return "badge-secondary";
  if (role === "editor") return "badge-primary";
  return "badge-ghost";
}
