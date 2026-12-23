import type { User } from "@/schemas";

/**
 * Whether the user may create projects they own: system administrators always can, other users
 * only after an administrator grants it. Mirrors `ProjectService.can_create_projects`.
 */
export function canCreateProjects(user: Pick<User, "system_role" | "can_create_projects"> | null) {
  if (!user) return false;
  return user.system_role === "admin" || user.can_create_projects === true;
}
