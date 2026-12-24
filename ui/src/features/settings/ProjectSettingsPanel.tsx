import { ProjectDetailsCard } from "./ProjectDetailsCard";
import { ProjectListCard } from "./ProjectListCard";
import { ProjectMembersCard } from "./ProjectMembersCard";

/** Settings tab for the user's projects: switching, defaults, creation, details, and members. */
export function ProjectSettingsPanel() {
  return (
    <div className="space-y-4" key="project">
      <ProjectListCard />
      <ProjectDetailsCard />
      <ProjectMembersCard />
    </div>
  );
}
