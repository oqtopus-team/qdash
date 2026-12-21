import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectSettingsPanel } from "@/features/settings/ProjectSettingsPanel";
import type { ProjectResponse, ProjectRole } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  user: {
    username: "olivia",
    system_role: "user",
    can_create_projects: true,
    default_project_id: "proj-1" as string | null,
  },
  projectId: "proj-1",
  isOwner: true,
  switchProject: vi.fn(),
  createProject: vi.fn(),
  updateProject: vi.fn(),
  deleteProject: vi.fn(),
  setDefault: vi.fn(),
}));

vi.mock("@/client/user-avatar/user-avatar", () => ({
  listUserAvatars: vi.fn().mockResolvedValue({ data: { avatars: [] } }),
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ user: mocks.user }),
}));

function project(id: string, name: string, role: ProjectRole): ProjectResponse {
  return {
    project_id: id,
    owner_user_id: "usr-olivia",
    owner_username: "olivia",
    name,
    description: null,
    tags: [],
    default_role: "viewer",
    role,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  };
}

const projects = [project("proj-1", "Shared lab", "owner"), project("proj-2", "Sandbox", "viewer")];

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    currentProject: projects.find((p) => p.project_id === mocks.projectId) ?? null,
    projects,
    projectId: mocks.projectId,
    isOwner: mocks.isOwner,
    switchProject: mocks.switchProject,
  }),
}));

vi.mock("@/client/auth/auth", () => ({
  getGetCurrentUserQueryKey: () => ["/auth/me"],
  useSetCurrentUserDefaultProject: () => ({ mutateAsync: mocks.setDefault, isPending: false }),
}));

vi.mock("@/client/projects/projects", async () => {
  const { useMutation } = await import("@tanstack/react-query");
  return {
    getListProjectsQueryKey: () => ["/projects"],
    getListProjectMembersQueryKey: (projectId: string) => ["members", projectId],
    useListProjectMembers: () => ({ data: { data: { members: [] } }, isLoading: false }),
    useInviteProjectMember: () => ({ mutateAsync: vi.fn(), isPending: false, error: null }),
    useUpdateProjectMember: () => ({ mutateAsync: vi.fn(), isPending: false, error: null }),
    useRemoveProjectMember: () => ({ mutateAsync: vi.fn(), isPending: false, error: null }),
    useCreateProject: () => ({ mutateAsync: mocks.createProject, reset: vi.fn(), error: null }),
    // A real mutation, so its error state belongs to the form instance that ran it.
    useUpdateProject: () =>
      useMutation({ mutationFn: (variables: unknown) => mocks.updateProject(variables) }),
    useDeleteProject: () => ({ mutateAsync: mocks.deleteProject, isPending: false }),
  };
});

function renderPanel(client = new QueryClient()) {
  const tree = () => (
    <QueryClientProvider client={client}>
      <ProjectSettingsPanel />
    </QueryClientProvider>
  );
  const { rerender } = render(tree());
  return { client, rerender: () => rerender(tree()) };
}

function projectRow(name: string): HTMLElement {
  const list = screen.getByRole("list", { name: "Your projects" });
  return within(list).getByText(name).closest("li") as HTMLElement;
}

describe("ProjectSettingsPanel", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    mocks.user.can_create_projects = true;
    mocks.user.system_role = "user";
    mocks.user.default_project_id = "proj-1";
    mocks.projectId = "proj-1";
    mocks.isOwner = true;
  });

  it("lists every project with the user's role, the default, and the current one", async () => {
    renderPanel();

    const shared = projectRow("Shared lab");
    expect(within(shared).getByText("owner")).toBeTruthy();
    expect(within(shared).getByText("Default")).toBeTruthy();
    expect(within(shared).getByText("Current")).toBeTruthy();
    expect(within(projectRow("Sandbox")).getByText("viewer")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("switches to another project", () => {
    renderPanel();

    fireEvent.click(within(projectRow("Sandbox")).getByRole("button", { name: /Switch to/ }));

    expect(mocks.switchProject).toHaveBeenCalledWith("proj-2");
  });

  it("sets another project as the default", async () => {
    mocks.setDefault.mockResolvedValue({ data: {} });
    renderPanel();

    fireEvent.click(within(projectRow("Sandbox")).getByRole("button", { name: /default project/ }));

    await waitFor(() =>
      expect(mocks.setDefault).toHaveBeenCalledWith({ data: { project_id: "proj-2" } }),
    );
  });

  it("hides project creation from users without the grant", () => {
    mocks.user.can_create_projects = false;
    renderPanel();

    expect(screen.queryByRole("button", { name: "New project" })).toBeNull();
  });

  it("creates a project and switches to it", async () => {
    mocks.createProject.mockResolvedValue({
      data: project("proj-3", "Benchmarks", "owner"),
    });
    renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "New project" }));
    const dialog = await screen.findByRole("dialog", { name: "New project" });
    await expectNoA11yViolations();
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Benchmarks" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create project" }));

    await waitFor(() => expect(mocks.switchProject).toHaveBeenCalledWith("proj-3"));
    expect(mocks.createProject).toHaveBeenCalledWith({
      data: { name: "Benchmarks", description: null },
    });
  });

  it("lets the owner rename the current project", async () => {
    mocks.updateProject.mockResolvedValue({ data: {} });
    renderPanel();

    const name = screen.getByLabelText("Name");
    fireEvent.change(name, { target: { value: "Shared lab B" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(mocks.updateProject).toHaveBeenCalledWith({
        projectId: "proj-1",
        data: { name: "Shared lab B", description: "" },
      }),
    );
    await expectNoA11yViolations();
  });

  it("does not delete the owner's default project", () => {
    renderPanel();

    const remove = screen.getByRole("button", { name: "Delete project" }) as HTMLButtonElement;
    expect(remove.disabled).toBe(true);
    expect(screen.getByText(/Set another default before deleting it/)).toBeTruthy();
  });

  it("deletes a project that is not the default after confirmation", async () => {
    mocks.user.default_project_id = "proj-2";
    mocks.deleteProject.mockResolvedValue(undefined);
    renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "Delete project" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete Shared lab?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete project" }));

    await waitFor(() => expect(mocks.deleteProject).toHaveBeenCalledWith({ projectId: "proj-1" }));
  });

  it("drops a deleted project from the cached list even if the refetch fails", async () => {
    mocks.user.default_project_id = "proj-2";
    mocks.deleteProject.mockResolvedValue(undefined);
    const client = new QueryClient();
    client.setQueryData(["/projects"], { data: { projects } });
    renderPanel(client);

    fireEvent.click(screen.getByRole("button", { name: "Delete project" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete Shared lab?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete project" }));

    await waitFor(() =>
      expect(
        client
          .getQueryData<{ data: { projects: ProjectResponse[] } }>(["/projects"])
          ?.data.projects.map((p) => p.project_id),
      ).toEqual(["proj-2"]),
    );
  });

  it("does not show a failed save of one project under another", async () => {
    mocks.updateProject.mockRejectedValue(new Error("Name already taken"));
    const { rerender } = renderPanel();

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Taken" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByRole("alert");

    mocks.projectId = "proj-2";
    rerender();

    expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("Sandbox");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows read-only details to members who do not own the project", () => {
    mocks.projectId = "proj-2";
    mocks.isOwner = false;
    renderPanel();

    expect(screen.queryByRole("button", { name: "Delete project" })).toBeNull();
    expect(screen.queryByLabelText("Name")).toBeNull();
  });
});
