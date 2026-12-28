import { useState } from "react";

import { useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";

import type {
  UserListItem,
  SystemRole,
  ProjectRole,
  ProjectListItem,
  BulkUserImportResponse,
} from "@/schemas";

import {
  useListAllUsers,
  useUpdateUserSettings,
  useDeleteUser,
  getListAllUsersQueryKey,
  useListAllProjects,
  useAdminDeleteProject,
  getListAllProjectsQueryKey,
  useAddProjectMemberAdmin,
  useRemoveProjectMemberAdmin,
  useCreateProjectForUser,
  useBulkImportUsers,
} from "@/client/admin/admin";
import { useRegisterUser } from "@/client/auth/auth";
import { useListPlugins } from "@/client/plugins/plugins";
import {
  BulkDeleteUsersDialog,
  DeleteProjectDialog,
  DeleteUserDialog,
} from "@/features/admin/AdminConfirmDialogs";
import { AdminMcpUsagePanel } from "@/features/admin/AdminMcpUsagePanel";
import { AdminProjectsPanel } from "@/features/admin/AdminProjectsPanel";
import { AdminUsersPanel } from "@/features/admin/AdminUsersPanel";
import { AssignUsersToProjectModal } from "@/features/admin/AssignUsersToProjectModal";
import { BulkImportUsersModal } from "@/features/admin/BulkImportUsersModal";
import { CreateUserModal } from "@/features/admin/CreateUserModal";
import { EditUserModal } from "@/features/admin/EditUserModal";
import { ExecutionLocksCard } from "@/features/admin/ExecutionLocksCard";
import { PluginsDiagnosticsCard } from "@/features/admin/PluginsDiagnosticsCard";
import { MembersModal } from "@/features/admin/ProjectMembersModal";
import { SettingsCard } from "@/features/admin/SettingsCard";
import { PageContainer } from "@/components/ui/PageContainer";
import { PageHeader } from "@/components/ui/PageHeader";
import { AdminPageSkeleton } from "@/components/ui/Skeleton/PageSkeletons";
import { useAuth } from "@/contexts/AuthContext";

const NO_PROJECTS: ProjectListItem[] = [];

/** Admin page with tabs for managing users, projects, and system settings. */
export function AdminPageContent() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<
    "users" | "projects" | "system" | "plugins" | "mcp-usage"
  >("users");
  const [selectedUser, setSelectedUser] = useState<UserListItem | null>(null);
  const [selectedProject, setSelectedProject] = useState<ProjectListItem | null>(null);
  const [isEditModalOpen, setIsEditModalOpen] = useState(false);
  const [isDeleteModalOpen, setIsDeleteModalOpen] = useState(false);
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [isBulkImportModalOpen, setIsBulkImportModalOpen] = useState(false);
  const [isDeleteProjectModalOpen, setIsDeleteProjectModalOpen] = useState(false);
  const [isMembersModalOpen, setIsMembersModalOpen] = useState(false);
  const [selectedUsernames, setSelectedUsernames] = useState<string[]>([]);
  const [userSearch, setUserSearch] = useState("");
  const [userRoleFilter, setUserRoleFilter] = useState<"all" | "admin" | "user">("all");
  const [userProjectFilter, setUserProjectFilter] = useState<"all" | "with" | "without">("all");
  const [bulkDeleteTargets, setBulkDeleteTargets] = useState<UserListItem[]>([]);
  const [bulkAction, setBulkAction] = useState<"delete" | "create-project" | null>(null);
  const [bulkFeedback, setBulkFeedback] = useState<{
    tone: "success" | "warning" | "error";
    message: string;
  } | null>(null);
  const [isAssignProjectModalOpen, setIsAssignProjectModalOpen] = useState(false);

  const { data: usersData, isLoading, error } = useListAllUsers();
  const {
    data: projectsData,
    isLoading: projectsLoading,
    error: projectsError,
  } = useListAllProjects();
  const { data: pluginsData } = useListPlugins();
  const pluginErrors = pluginsData?.data.ok === false;
  const updateUserMutation = useUpdateUserSettings();
  const deleteUserMutation = useDeleteUser();
  const registerUserMutation = useRegisterUser();
  const bulkImportMutation = useBulkImportUsers();
  const deleteProjectMutation = useAdminDeleteProject();
  const addMemberMutation = useAddProjectMemberAdmin();
  const removeMemberMutation = useRemoveProjectMemberAdmin();
  const createProjectMutation = useCreateProjectForUser();

  const allUsers = usersData?.data?.users ?? [];
  const filteredUsers = allUsers.filter((userItem) => {
    const normalizedSearch = userSearch.trim().toLowerCase();
    const matchesSearch =
      normalizedSearch.length === 0 ||
      userItem.username.toLowerCase().includes(normalizedSearch) ||
      (userItem.display_name ?? "").toLowerCase().includes(normalizedSearch) ||
      (userItem.organization ?? "").toLowerCase().includes(normalizedSearch);
    const matchesRole = userRoleFilter === "all" || userItem.system_role === userRoleFilter;
    const hasDefaultProject = !!userItem.default_project_id;
    const matchesProject =
      userProjectFilter === "all" ||
      (userProjectFilter === "with" && hasDefaultProject) ||
      (userProjectFilter === "without" && !hasDefaultProject);
    return matchesSearch && matchesRole && matchesProject;
  });
  const selectableFilteredUsers = filteredUsers.filter(
    (userItem) => userItem.system_role !== "admin" && userItem.username !== user?.username,
  );
  const selectedUsers = allUsers.filter((userItem) =>
    selectedUsernames.includes(userItem.username),
  );
  const bulkProjectCandidates = selectedUsers.filter((userItem) => !userItem.default_project_id);
  const allSelectableUsersSelected =
    selectableFilteredUsers.length > 0 &&
    selectableFilteredUsers.every((userItem) => selectedUsernames.includes(userItem.username));

  // Check if current user is admin
  if (user?.system_role !== "admin") {
    return (
      <PageContainer>
        <div className="alert alert-error">
          <svg
            xmlns="http://www.w3.org/2000/svg"
            className="stroke-current shrink-0 h-6 w-6"
            fill="none"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth="2"
              d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z"
            />
          </svg>
          <span>Access denied. Admin privileges required.</span>
        </div>
      </PageContainer>
    );
  }

  const handleEdit = (userItem: UserListItem) => {
    setSelectedUser(userItem);
    setIsEditModalOpen(true);
  };

  const handleDelete = (userItem: UserListItem) => {
    setSelectedUser(userItem);
    setIsDeleteModalOpen(true);
  };

  const handleToggleUserSelection = (username: string) => {
    setSelectedUsernames((current) =>
      current.includes(username)
        ? current.filter((item) => item !== username)
        : [...current, username],
    );
  };

  const handleToggleSelectAllUsers = () => {
    if (allSelectableUsersSelected) {
      setSelectedUsernames((current) =>
        current.filter(
          (username) => !selectableFilteredUsers.some((userItem) => userItem.username === username),
        ),
      );
      return;
    }

    setSelectedUsernames((current) => {
      const next = new Set(current);
      selectableFilteredUsers.forEach((userItem) => next.add(userItem.username));
      return Array.from(next);
    });
  };

  const clearUserSelection = () => {
    setSelectedUsernames([]);
  };

  /** Updates the selected user and rethrows failures so the edit modal can display them. */
  const handleUpdateUser = async (updates: {
    organization?: string;
    disabled?: boolean;
    system_role?: SystemRole;
    can_create_projects?: boolean;
  }) => {
    if (!selectedUser) return;

    try {
      await updateUserMutation.mutateAsync({
        username: selectedUser.username,
        data: updates,
      });
      queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
      setIsEditModalOpen(false);
      setSelectedUser(null);
    } catch (err) {
      console.error("Failed to update user:", err);
      throw err;
    }
  };

  const handleConfirmDelete = async () => {
    if (!selectedUser) return;

    try {
      await deleteUserMutation.mutateAsync({ username: selectedUser.username });
      queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
      setIsDeleteModalOpen(false);
      setSelectedUser(null);
    } catch (err) {
      console.error("Failed to delete user:", err);
    }
  };

  const handleBulkDeleteUsers = async () => {
    if (bulkDeleteTargets.length === 0) return;

    setBulkAction("delete");
    const deleted: string[] = [];
    const failed: string[] = [];

    for (const userItem of bulkDeleteTargets) {
      try {
        await deleteUserMutation.mutateAsync({ username: userItem.username });
        deleted.push(userItem.username);
      } catch {
        failed.push(userItem.username);
      }
    }

    await queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
    await queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });

    setBulkDeleteTargets([]);
    setSelectedUsernames((current) => current.filter((username) => !deleted.includes(username)));
    setBulkAction(null);

    if (failed.length === 0) {
      setBulkFeedback({
        tone: "success",
        message: `Deleted ${deleted.length} user${deleted.length !== 1 ? "s" : ""}.`,
      });
      return;
    }

    setBulkFeedback({
      tone: deleted.length > 0 ? "warning" : "error",
      message:
        deleted.length > 0
          ? `Deleted ${deleted.length} users. ${failed.length} failed: ${failed.join(", ")}`
          : `Failed to delete selected users: ${failed.join(", ")}`,
    });
  };

  const handleCreateUser = async (userData: {
    username: string;
    display_name?: string;
    organization?: string;
    create_default_project?: boolean;
  }): Promise<string | null> => {
    try {
      const response = await registerUserMutation.mutateAsync({
        data: userData,
      });
      queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
      queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });
      return response.data.initial_password ?? null;
    } catch (err) {
      console.error("Failed to create user:", err);
      throw err;
    }
  };

  const handleBulkImportUsers = async (file: File): Promise<BulkUserImportResponse> => {
    const response = await bulkImportMutation.mutateAsync({
      data: { file },
    });
    queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
    queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });
    return response.data;
  };

  const handleDeleteProject = (project: ProjectListItem) => {
    setSelectedProject(project);
    setIsDeleteProjectModalOpen(true);
  };

  const handleConfirmDeleteProject = async () => {
    if (!selectedProject) return;

    try {
      await deleteProjectMutation.mutateAsync({
        projectId: selectedProject.project_id,
      });
      queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });
      setIsDeleteProjectModalOpen(false);
      setSelectedProject(null);
    } catch (err) {
      console.error("Failed to delete project:", err);
    }
  };

  const handleManageMembers = (project: ProjectListItem) => {
    setSelectedProject(project);
    setIsMembersModalOpen(true);
  };

  const handleCreateProject = async (username: string) => {
    try {
      await createProjectMutation.mutateAsync({ username });
      queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
      queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });
    } catch (err) {
      console.error("Failed to create project:", err);
    }
  };

  const handleBulkCreateProjects = async () => {
    if (bulkProjectCandidates.length === 0) return;

    setBulkAction("create-project");
    const created: string[] = [];
    const failed: string[] = [];

    for (const userItem of bulkProjectCandidates) {
      try {
        await createProjectMutation.mutateAsync({ username: userItem.username });
        created.push(userItem.username);
      } catch {
        failed.push(userItem.username);
      }
    }

    await queryClient.invalidateQueries({ queryKey: getListAllUsersQueryKey() });
    await queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });

    setBulkAction(null);
    setBulkFeedback({
      tone: failed.length === 0 ? "success" : created.length > 0 ? "warning" : "error",
      message:
        failed.length === 0
          ? `Created default project for ${created.length} user${created.length !== 1 ? "s" : ""}.`
          : created.length > 0
            ? `Created ${created.length} default projects. ${failed.length} failed: ${failed.join(", ")}`
            : `Failed to create default projects: ${failed.join(", ")}`,
    });
  };

  const handleAddMember = async (username: string, role: ProjectRole) => {
    if (!selectedProject) return;

    await addMemberMutation.mutateAsync({
      projectId: selectedProject.project_id,
      data: { username, role },
    });
    queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });
  };

  const handleRemoveMember = async (username: string) => {
    if (!selectedProject) return;

    await removeMemberMutation.mutateAsync({
      projectId: selectedProject.project_id,
      username,
    });
    queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });
  };

  if (isLoading || projectsLoading) {
    return <AdminPageSkeleton />;
  }

  if (error || projectsError) {
    return (
      <PageContainer>
        <div className="alert alert-error">
          <span>
            Failed to load data:{" "}
            {(error as Error)?.message || (projectsError as Error)?.message || "Unknown error"}
          </span>
        </div>
      </PageContainer>
    );
  }

  return (
    <PageContainer>
      <PageHeader
        title="Admin"
        description="Users, projects, deployment settings, plugins and MCP usage"
      />

      {bulkFeedback && (
        <div
          className={`alert alert-soft mb-4 ${
            bulkFeedback.tone === "success"
              ? "alert-success"
              : bulkFeedback.tone === "warning"
                ? "alert-warning"
                : "alert-error"
          }`}
          role="status"
        >
          <span className="flex-1">{bulkFeedback.message}</span>
          <button
            type="button"
            aria-label="Dismiss notification"
            className="btn btn-ghost btn-xs btn-square"
            onClick={() => setBulkFeedback(null)}
          >
            <X size={16} />
          </button>
        </div>
      )}

      {/* Tabs */}
      <div role="tablist" className="tabs tabs-border mb-5 w-full sm:mb-6 sm:w-fit">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "users"}
          className={`tab ${activeTab === "users" ? "tab-active" : ""}`}
          onClick={() => setActiveTab("users")}
        >
          Users ({usersData?.data?.total || 0})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "projects"}
          className={`tab ${activeTab === "projects" ? "tab-active" : ""}`}
          onClick={() => setActiveTab("projects")}
        >
          Projects ({projectsData?.data?.total || 0})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "system"}
          className={`tab ${activeTab === "system" ? "tab-active" : ""}`}
          onClick={() => setActiveTab("system")}
        >
          System
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "plugins"}
          className={`tab gap-2 ${activeTab === "plugins" ? "tab-active" : ""}`}
          onClick={() => setActiveTab("plugins")}
        >
          Plugins ({pluginsData?.data.plugins.length ?? 0})
          {pluginErrors ? (
            <>
              <span className="status status-error" aria-hidden="true" />
              <span className="sr-only">has errors</span>
            </>
          ) : null}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "mcp-usage"}
          className={`tab ${activeTab === "mcp-usage" ? "tab-active" : ""}`}
          onClick={() => setActiveTab("mcp-usage")}
        >
          MCP Usage
        </button>
      </div>

      {/* Users Tab */}
      {activeTab === "users" && (
        <AdminUsersPanel
          users={allUsers}
          filteredUsers={filteredUsers}
          selectedUsers={selectedUsers}
          selectedUsernames={selectedUsernames}
          bulkProjectCandidates={bulkProjectCandidates}
          userSearch={userSearch}
          userRoleFilter={userRoleFilter}
          userProjectFilter={userProjectFilter}
          currentUsername={user?.username}
          allSelectableUsersSelected={allSelectableUsersSelected}
          selectableFilteredUsersCount={selectableFilteredUsers.length}
          bulkAction={bulkAction}
          isCreatingProject={createProjectMutation.isPending}
          onSearchChange={setUserSearch}
          onRoleFilterChange={setUserRoleFilter}
          onProjectFilterChange={setUserProjectFilter}
          onOpenBulkImport={() => setIsBulkImportModalOpen(true)}
          onOpenCreateUser={() => setIsCreateModalOpen(true)}
          onSetBulkDeleteTargets={setBulkDeleteTargets}
          onBulkCreateProjects={handleBulkCreateProjects}
          onOpenAssignProject={() => setIsAssignProjectModalOpen(true)}
          onClearSelection={clearUserSelection}
          onToggleSelectAll={handleToggleSelectAllUsers}
          onToggleUserSelection={handleToggleUserSelection}
          onCreateProject={handleCreateProject}
          onEditUser={handleEdit}
          onDeleteUser={handleDelete}
        />
      )}

      {/* Projects Tab */}
      {activeTab === "projects" && (
        <AdminProjectsPanel
          projects={projectsData?.data?.projects ?? []}
          currentUsername={user?.username}
          onManageMembers={handleManageMembers}
          onDeleteProject={handleDeleteProject}
        />
      )}

      {/* System Tab */}
      {activeTab === "system" && (
        <div className="space-y-6">
          <ExecutionLocksCard />
          <SettingsCard />
        </div>
      )}

      {activeTab === "plugins" && <PluginsDiagnosticsCard />}

      {activeTab === "mcp-usage" && (
        <AdminMcpUsagePanel
          projects={projectsData?.data?.projects ?? NO_PROJECTS}
          totalProjects={projectsData?.data?.total ?? 0}
        />
      )}

      {/* Edit Modal */}
      {isEditModalOpen && selectedUser && (
        <EditUserModal
          user={selectedUser}
          currentUsername={user?.username}
          onClose={() => {
            setIsEditModalOpen(false);
            setSelectedUser(null);
          }}
          onSave={handleUpdateUser}
          isLoading={updateUserMutation.isPending}
        />
      )}

      {/* Delete Confirmation Modal */}
      {isDeleteModalOpen && selectedUser && (
        <DeleteUserDialog
          user={selectedUser}
          isLoading={deleteUserMutation.isPending}
          onClose={() => {
            setIsDeleteModalOpen(false);
            setSelectedUser(null);
          }}
          onConfirm={handleConfirmDelete}
        />
      )}

      {bulkDeleteTargets.length > 0 && (
        <BulkDeleteUsersDialog
          users={bulkDeleteTargets}
          isLoading={bulkAction === "delete"}
          onClose={() => setBulkDeleteTargets([])}
          onConfirm={handleBulkDeleteUsers}
        />
      )}

      {/* Create User Modal */}
      {isCreateModalOpen && (
        <CreateUserModal
          onClose={() => setIsCreateModalOpen(false)}
          onSave={handleCreateUser}
          isLoading={registerUserMutation.isPending}
          error={registerUserMutation.error}
        />
      )}

      {isBulkImportModalOpen && (
        <BulkImportUsersModal
          onClose={() => setIsBulkImportModalOpen(false)}
          onImport={handleBulkImportUsers}
          isLoading={bulkImportMutation.isPending}
          error={bulkImportMutation.error}
        />
      )}

      {/* Delete Project Confirmation Modal */}
      {isDeleteProjectModalOpen && selectedProject && (
        <DeleteProjectDialog
          project={selectedProject}
          isLoading={deleteProjectMutation.isPending}
          onClose={() => {
            setIsDeleteProjectModalOpen(false);
            setSelectedProject(null);
          }}
          onConfirm={handleConfirmDeleteProject}
        />
      )}

      {/* Members Management Modal */}
      {isMembersModalOpen && selectedProject && (
        <MembersModal
          project={selectedProject}
          users={usersData?.data?.users || []}
          onClose={() => {
            setIsMembersModalOpen(false);
            setSelectedProject(null);
          }}
          onAddMember={handleAddMember}
          onRemoveMember={handleRemoveMember}
          isRemovingMember={removeMemberMutation.isPending}
          addMemberError={addMemberMutation.error}
        />
      )}

      {isAssignProjectModalOpen && (
        <AssignUsersToProjectModal
          users={selectedUsers}
          projects={projectsData?.data?.projects || []}
          onClose={() => setIsAssignProjectModalOpen(false)}
          onAssign={async (projectId, role, usernames) => {
            const added: string[] = [];
            const failed: string[] = [];

            for (const username of usernames) {
              try {
                await addMemberMutation.mutateAsync({
                  projectId,
                  data: { username, role },
                });
                added.push(username);
              } catch {
                failed.push(username);
              }
            }

            await queryClient.invalidateQueries({ queryKey: getListAllProjectsQueryKey() });

            setBulkFeedback({
              tone: failed.length === 0 ? "success" : added.length > 0 ? "warning" : "error",
              message:
                failed.length === 0
                  ? `Assigned ${added.length} user${added.length !== 1 ? "s" : ""} to the project as ${role}.`
                  : added.length > 0
                    ? `Assigned ${added.length} users. ${failed.length} failed: ${failed.join(", ")}`
                    : `Failed to assign selected users: ${failed.join(", ")}`,
            });
          }}
          isLoading={addMemberMutation.isPending}
          error={addMemberMutation.error}
        />
      )}
    </PageContainer>
  );
}
