import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { CreateChipModal } from "@/features/chip/modals/CreateChipModal";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

const EMULATOR_PRESET = {
  preset_id: "qubex_emulator",
  name: "Virtual Qubex emulator device",
  description: "16 simulated qubits on 4 MUXes.",
  topology_id: "square-lattice-mux-16",
  n_qubits: 16,
  mux_count: 4,
  workflow_template_id: "qubex_emulator_calibration",
};

const SOURCE_64Q = {
  system_id: "64Qv3",
  backend: "quel1",
  mux_count: 16,
  files: ["box.yaml"],
};

const SOURCE_16Q = {
  system_id: "16Qv1",
  backend: "quel3",
  mux_count: 4,
  files: ["box.yaml"],
};

const SOURCE_8Q = {
  system_id: "8Qv1",
  backend: "quel1",
  mux_count: 2,
  files: ["box.yaml"],
};

const mocks = vi.hoisted(() => ({
  mutate: vi.fn(),
  toastSuccess: vi.fn(),
  mutationOptions: undefined as
    | { onSuccess: (data: unknown) => void; onError: (err: Error) => void }
    | undefined,
  isLoadingSources: false,
  isConfigSourcesError: false,
  configSources: {
    available: true,
    sources: [
      {
        system_id: "64Qv3",
        backend: "quel1",
        mux_count: 16,
        files: ["box.yaml"],
      },
    ] as { system_id: string; backend: string; mux_count: number; files: string[] }[],
    presets: [] as unknown[],
    deployment_backend: "qubex" as string | undefined,
    controller_backends: ["quel1", "quel3"],
    default_controller_backend: "quel1" as string | null,
  },
}));

vi.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));

vi.mock("@/client/chip/chip", () => ({
  getListChipsQueryKey: () => ["chips"],
  useCreateChip: (options: { mutation: typeof mocks.mutationOptions }) => {
    mocks.mutationOptions = options.mutation;
    return { mutate: mocks.mutate, isPending: false };
  },
  useListChipConfigSources: () => ({
    isLoading: mocks.isLoadingSources,
    isError: mocks.isConfigSourcesError,
    data:
      mocks.isLoadingSources || mocks.isConfigSourcesError
        ? undefined
        : { data: mocks.configSources },
  }),
}));

vi.mock("@/components/ui/Toast/useToast", () => ({
  useToast: () => ({ success: mocks.toastSuccess, info: vi.fn() }),
}));

vi.mock("@/client/topology/topology", () => ({
  useListTopologies: () => ({
    isLoading: false,
    data: {
      data: {
        topologies: [
          { id: "grid-64", name: "64-qubit grid", num_qubits: 64 },
          {
            id: "square-lattice-mux-16",
            name: "16-qubit lattice",
            num_qubits: 16,
          },
          {
            id: "square-lattice-mux-64",
            name: "Square Lattice with MUX",
            num_qubits: 64,
          },
          { id: "ring-8", name: "8-qubit ring", num_qubits: 8 },
        ],
      },
    },
  }),
}));

describe("CreateChipModal", () => {
  afterEach(() => {
    cleanup();
    mocks.mutate.mockReset();
    mocks.toastSuccess.mockReset();
    mocks.configSources.available = true;
    mocks.configSources.sources = [SOURCE_64Q];
    mocks.configSources.presets = [];
    mocks.configSources.deployment_backend = "qubex";
    mocks.configSources.controller_backends = ["quel1", "quel3"];
    mocks.configSources.default_controller_backend = "quel1";
    mocks.isLoadingSources = false;
    mocks.isConfigSourcesError = false;
  });

  it("validates the chip ID inline", async () => {
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));

    expect(await screen.findByText("Chip ID is required")).toBeTruthy();
    expect(mocks.mutate).not.toHaveBeenCalled();
  });

  it("waits for configuration availability before submitting", async () => {
    mocks.isLoadingSources = true;
    const onClose = vi.fn();
    const { rerender } = renderWithRouter(<CreateChipModal isOpen onClose={onClose} />);
    const input = screen.getByPlaceholderText("e.g., 64Q, Chip001");
    fireEvent.change(input, { target: { value: "chip-01" } });
    expect(screen.getByRole("button", { name: "Create Chip" })).toBeDisabled();
    // The deployment may run the emulator, so no hardware setting is offered yet.
    expect(screen.queryByLabelText("Topology Template")).toBeNull();
    expect(screen.queryByLabelText("Wiring")).toBeNull();
    expect(screen.getByText("Checking the deployment...")).toBeTruthy();
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
    });
    expect(mocks.mutate).not.toHaveBeenCalled();

    mocks.isLoadingSources = false;
    rerender(<CreateChipModal isOpen onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "chip-01",
          size: 64,
          topology_id: "grid-64",
          config: { backend: "quel1" },
        },
      }),
    );
  });

  it("blocks submission on configuration errors and recovers after a successful query", async () => {
    mocks.isConfigSourcesError = true;
    const onClose = vi.fn();
    const { rerender } = renderWithRouter(<CreateChipModal isOpen onClose={onClose} />);
    const input = screen.getByPlaceholderText("e.g., 64Q, Chip001");
    fireEvent.change(input, { target: { value: "chip-01" } });
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Unable to check how this deployment creates chips",
    );
    expect(screen.queryByText(/No backend configuration tree is mounted/)).toBeNull();
    expect(screen.queryByLabelText("Topology Template")).toBeNull();
    expect(screen.queryByText(/Virtual device/)).toBeNull();
    expect(screen.getByRole("button", { name: "Create Chip" })).toBeDisabled();
    await act(async () => {
      fireEvent.submit(input.closest("form")!);
    });
    expect(mocks.mutate).not.toHaveBeenCalled();

    mocks.isConfigSourcesError = false;
    rerender(<CreateChipModal isOpen onClose={onClose} />);
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "chip-01",
          size: 64,
          topology_id: "grid-64",
          config: { backend: "quel1" },
        },
      }),
    );
  });

  it("submits the normalized chip and selected topology", async () => {
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
      target: { value: "  chip-01  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));

    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "chip-01",
          size: 64,
          topology_id: "grid-64",
          config: { backend: "quel1" },
        },
      }),
    );
  });

  it("creates configuration from the selected backend template", async () => {
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    expect(screen.getByRole("option", { name: "Start from template" })).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
      target: { value: "new-chip" },
    });
    fireEvent.change(screen.getByLabelText("Backend"), {
      target: { value: "quel3" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "new-chip",
          size: 64,
          topology_id: "grid-64",
          config: { backend: "quel3" },
        },
      }),
    );
  });

  it("offers the controller backends the deployment lists, starting at its default", async () => {
    mocks.configSources.controller_backends = ["lab_a", "lab_b"];
    mocks.configSources.default_controller_backend = "lab_b";
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    const select = screen.getByLabelText("Backend");
    expect(select).toHaveValue("lab_b");
    expect(
      screen.getAllByRole("option").filter((option) => option.closest("#backend-select")),
    ).toHaveLength(2);
    fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
      target: { value: "lab-chip" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "lab-chip",
          size: 64,
          topology_id: "grid-64",
          config: { backend: "lab_b" },
        },
      }),
    );
    await expectNoA11yViolations();
  });

  it("omits the controller backend when the deployment lists none", async () => {
    mocks.configSources.controller_backends = [];
    mocks.configSources.default_controller_backend = null;
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    expect(screen.queryByLabelText("Backend")).toBeNull();
    fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
      target: { value: "lab-chip" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: { chip_id: "lab-chip", size: 64, topology_id: "grid-64", config: {} },
      }),
    );
  });

  it("copies wiring from the selected system", async () => {
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
      target: { value: "64Qv4" },
    });
    fireEvent.change(screen.getByLabelText("Wiring"), {
      target: { value: "64Qv3" },
    });
    expect(screen.queryByLabelText("Backend")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));

    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "64Qv4",
          size: 64,
          topology_id: "grid-64",
          config: { source_system_id: "64Qv3" },
        },
      }),
    );
  });

  it("creates only the chip record when configuration is turned off", async () => {
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
    fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
      target: { value: "64Qv4" },
    });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));

    await waitFor(() =>
      expect(mocks.mutate).toHaveBeenCalledWith({
        data: {
          chip_id: "64Qv4",
          size: 64,
          topology_id: "grid-64",
          config: { create: false },
        },
      }),
    );
  });

  it("explains when no configuration tree is mounted", async () => {
    mocks.configSources.available = false;
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);

    expect(screen.getByText(/No backend configuration tree is mounted/)).toBeTruthy();
    expect(screen.queryByLabelText("Wiring")).toBeNull();
    // Without a configuration tree there is no existing configuration to register.
    expect(screen.queryByRole("tab", { name: "Use existing config" })).toBeNull();
  });

  describe("with an existing configuration", () => {
    function useExistingConfig() {
      fireEvent.click(screen.getByRole("tab", { name: "Use existing config" }));
    }

    it("starts in Create new mode", () => {
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);

      expect(screen.getByRole("tab", { name: "Create new" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByPlaceholderText("e.g., 64Q, Chip001")).toBeTruthy();
      expect(screen.queryByLabelText("Existing configuration")).toBeNull();
    });

    it("registers the selected system as the chip without creating configuration", async () => {
      const onClose = vi.fn();
      const onSuccess = vi.fn();
      renderWithRouter(<CreateChipModal isOpen onClose={onClose} onSuccess={onSuccess} />);
      useExistingConfig();

      // The system ID is the chip ID, so no Chip ID field or wiring controls are offered.
      expect(screen.queryByPlaceholderText("e.g., 64Q, Chip001")).toBeNull();
      expect(screen.queryByLabelText("Wiring")).toBeNull();
      expect(screen.queryByRole("checkbox")).toBeNull();
      expect(screen.getByLabelText("Existing configuration")).toHaveValue("64Qv3");
      expect(screen.getByRole("option", { name: "64Qv3 (quel1, 16 MUX)" })).toBeTruthy();
      expect(screen.getByText(/no files are copied or modified/)).toBeTruthy();
      expect(screen.getByLabelText("Topology Template")).toHaveValue("square-lattice-mux-64");

      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "64Qv3",
            size: 64,
            topology_id: "square-lattice-mux-64",
            config: { create: false },
          },
        }),
      );

      act(() =>
        mocks.mutationOptions?.onSuccess({
          data: { chip_id: "64Qv3", config: null },
        }),
      );
      expect(mocks.toastSuccess).toHaveBeenCalledTimes(1);
      expect(mocks.toastSuccess.mock.calls[0][0]).toContain("64Qv3");
      expect(onSuccess).toHaveBeenCalledWith("64Qv3", null, undefined);
      expect(onClose).toHaveBeenCalled();
      // The dialog opens in Create new mode again.
      expect(screen.getByRole("tab", { name: "Create new" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByPlaceholderText("e.g., 64Q, Chip001")).toBeTruthy();
    });

    it("returns to Create new mode when the dialog closes", () => {
      const onClose = vi.fn();
      renderWithRouter(<CreateChipModal isOpen onClose={onClose} />);
      useExistingConfig();
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

      expect(onClose).toHaveBeenCalled();
      expect(screen.getByRole("tab", { name: "Create new" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    it("disables configurations already registered in the project", async () => {
      mocks.configSources.sources = [SOURCE_64Q, SOURCE_16Q];
      renderWithRouter(
        <CreateChipModal isOpen onClose={vi.fn()} existingChipIds={["64Qv3", "other"]} />,
      );
      useExistingConfig();

      const registered = screen.getByRole("option", {
        name: "64Qv3 (quel1, 16 MUX) (already registered)",
      });
      expect(registered).toBeDisabled();
      expect(screen.getByRole("option", { name: "16Qv1 (quel3, 4 MUX)" })).not.toBeDisabled();
      // The first unregistered configuration is selected.
      expect(screen.getByLabelText("Existing configuration")).toHaveValue("16Qv1");
      expect(screen.getByLabelText("Topology Template")).toHaveValue("square-lattice-mux-16");

      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "16Qv1",
            size: 16,
            topology_id: "square-lattice-mux-16",
            config: { create: false },
          },
        }),
      );
    });

    it("clears a failed registration's error when another configuration is chosen", async () => {
      mocks.configSources.sources = [SOURCE_64Q, SOURCE_16Q];
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
      useExistingConfig();
      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() => expect(mocks.mutate).toHaveBeenCalledTimes(1));

      act(() => mocks.mutationOptions?.onError(new Error("Chip 64Qv3 already exists")));
      expect(screen.getByRole("alert")).toHaveTextContent("Chip 64Qv3 already exists");

      fireEvent.change(screen.getByLabelText("Existing configuration"), {
        target: { value: "16Qv1" },
      });
      expect(screen.queryByRole("alert")).toBeNull();
    });

    it("blocks submission when every configuration is already registered", async () => {
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} existingChipIds={["64Qv3"]} />);
      useExistingConfig();

      expect(screen.getByRole("alert")).toHaveTextContent(
        "Every existing configuration is already registered",
      );
      expect(screen.getByLabelText("Existing configuration")).toBeDisabled();
      expect(screen.queryByLabelText("Topology Template")).toBeNull();
      const submit = screen.getByRole("button", { name: "Create Chip" });
      expect(submit).toBeDisabled();
      await act(async () => {
        fireEvent.submit(submit.closest("form")!);
      });
      expect(mocks.mutate).not.toHaveBeenCalled();
    });

    it("picks the topology that fits the selected configuration and keeps manual choices", async () => {
      mocks.configSources.sources = [SOURCE_64Q, SOURCE_16Q, SOURCE_8Q];
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
      useExistingConfig();
      const configSelect = screen.getByLabelText("Existing configuration");
      const topologySelect = screen.getByLabelText("Topology Template");
      expect(topologySelect).toHaveValue("square-lattice-mux-64");

      // A square lattice of the configuration's size is preferred.
      fireEvent.change(configSelect, { target: { value: "16Qv1" } });
      await waitFor(() => expect(topologySelect).toHaveValue("square-lattice-mux-16"));

      // Otherwise the first topology of the configuration's size is used.
      fireEvent.change(configSelect, { target: { value: "8Qv1" } });
      await waitFor(() => expect(topologySelect).toHaveValue("ring-8"));

      // The user can still choose another topology.
      fireEvent.change(topologySelect, { target: { value: "grid-64" } });
      expect(topologySelect).toHaveValue("grid-64");
      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "8Qv1",
            size: 64,
            topology_id: "grid-64",
            config: { create: false },
          },
        }),
      );
    });
  });

  it("keeps the hardware form unless the deployment runs the emulator", () => {
    renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);

    expect(screen.getByLabelText("Topology Template")).toBeTruthy();
    expect(screen.queryByText("Qubex emulator")).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
  });

  describe("on an emulator deployment", () => {
    function emulatorDeployment() {
      mocks.configSources.deployment_backend = "qubex_emulator";
      mocks.configSources.presets = [EMULATOR_PRESET];
    }

    it("creates the fixed 16-qubit virtual chip from the chip ID alone", async () => {
      emulatorDeployment();
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);

      // No hardware choice, topology picker, wiring or backend control
      expect(screen.queryByRole("radio")).toBeNull();
      expect(screen.queryByRole("combobox")).toBeNull();
      expect(screen.queryByLabelText("Topology Template")).toBeNull();
      expect(screen.queryByLabelText("Wiring")).toBeNull();
      expect(screen.queryByRole("checkbox")).toBeNull();
      // The fixed device is shown as information
      expect(screen.getByText("Virtual Qubex emulator device")).toBeTruthy();
      expect(screen.getByText("qubex_emulator")).toBeTruthy();
      expect(screen.getByTestId("preset-device-topology")).toHaveTextContent(
        "16-qubit lattice square-lattice-mux-16",
      );
      expect(screen.getByText("16 qubits, 4 MUX")).toBeTruthy();
      expect(screen.getByText("qubex_emulator_calibration")).toBeTruthy();

      fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
        target: { value: " emu-16q " },
      });
      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "emu-16q",
            size: 16,
            topology_id: "square-lattice-mux-16",
            config: { preset: "qubex_emulator" },
          },
        }),
      );
    });

    it("registers an existing configuration as is, while Create new keeps the preset", async () => {
      emulatorDeployment();
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);

      // Create new is the default and creates the virtual device from its preset.
      expect(screen.getByText("Virtual Qubex emulator device")).toBeTruthy();
      fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
        target: { value: "emu-16q" },
      });
      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "emu-16q",
            size: 16,
            topology_id: "square-lattice-mux-16",
            config: { preset: "qubex_emulator" },
          },
        }),
      );
      mocks.mutate.mockReset();

      fireEvent.click(screen.getByRole("tab", { name: "Use existing config" }));
      expect(screen.queryByText("Virtual Qubex emulator device")).toBeNull();
      expect(screen.getByLabelText("Existing configuration")).toHaveValue("64Qv3");
      expect(screen.getByLabelText("Topology Template")).toHaveValue("square-lattice-mux-64");
      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "64Qv3",
            size: 64,
            topology_id: "square-lattice-mux-64",
            config: { create: false },
          },
        }),
      );
    });

    it("wraps a long chip ID in the generated directory name", () => {
      emulatorDeployment();
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
      const longId = "emu-chip-with-a-very-long-identifier-that-must-wrap-0123456789";
      fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
        target: { value: longId },
      });

      const directory = screen.getByText(`${longId}/`);
      expect(directory.tagName).toBe("CODE");
      expect(directory).toHaveClass("break-all");
      expect(directory.closest("fieldset")).toHaveClass("min-w-0");
      expect(directory.closest(".label")).toBeNull();
    });

    it("blocks creation when no configuration tree is mounted", async () => {
      emulatorDeployment();
      mocks.configSources.available = false;
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
      const input = screen.getByPlaceholderText("e.g., 64Q, Chip001");
      fireEvent.change(input, { target: { value: "emu-16q" } });

      expect(screen.getByRole("alert")).toHaveTextContent(
        "the preset's configuration cannot be generated",
      );
      expect(screen.queryByLabelText("Topology Template")).toBeNull();
      expect(screen.queryByText(/only the chip record is created/)).toBeNull();
      expect(screen.getByRole("button", { name: "Create Chip" })).toBeDisabled();
      await act(async () => {
        fireEvent.submit(input.closest("form")!);
      });
      expect(mocks.mutate).not.toHaveBeenCalled();
    });

    it("offers the emulator calibration template for the created chip", () => {
      emulatorDeployment();
      const onSuccess = vi.fn();
      const { navigate } = renderWithRouter(
        <CreateChipModal isOpen onClose={vi.fn()} onSuccess={onSuccess} />,
      );
      const config = {
        status: "created",
        path: "emu-16q",
        preset: "qubex_emulator",
        files: [],
        message: "Created emu-16q/ for the virtual 16-qubit, 4-MUX Qubex emulator device.",
      };

      act(() =>
        mocks.mutationOptions?.onSuccess({
          data: { chip_id: "emu-16q", config },
        }),
      );

      expect(onSuccess).toHaveBeenCalledWith("emu-16q", config, undefined);
      const [message, options] = mocks.toastSuccess.mock.calls[0];
      expect(message).toBe(config.message);
      expect(options.action.label).toBe("Open template");
      options.action.onClick();
      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({
          href: "/workflow/new?backend=qubex_emulator&template=qubex_emulator_calibration&chip_id=emu-16q",
        }),
      );
    });

    it("leaves the next step to the first calibration guide when it adopts the chip", () => {
      emulatorDeployment();
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} guidedByJourney />);
      const config = {
        status: "created",
        path: "emu-16q",
        preset: "qubex_emulator",
        files: [],
        message: "Created emu-16q/ for the virtual 16-qubit, 4-MUX Qubex emulator device.",
      };

      act(() =>
        mocks.mutationOptions?.onSuccess({
          data: { chip_id: "emu-16q", config },
        }),
      );

      // The message stays; its shortcut, which would open the editor outside the guide, does not.
      expect(mocks.toastSuccess).toHaveBeenCalledWith(config.message, undefined);
    });
  });

  describe("on a deployment whose backend publishes another preset", () => {
    const SIMULATOR_PRESET = {
      preset_id: "my_sim_preset",
      name: "Lab simulator device",
      description: "8 simulated qubits.",
      topology_id: "square-lattice-mux-16",
      n_qubits: 16,
      mux_count: 4,
      workflow_template_id: "my_sim_calibration",
    };

    function simulatorDeployment() {
      mocks.configSources.deployment_backend = "my_sim";
      mocks.configSources.presets = [SIMULATOR_PRESET];
    }

    it("creates the preset's chip and names its backend and template", async () => {
      simulatorDeployment();
      renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);

      expect(screen.queryByLabelText("Topology Template")).toBeNull();
      expect(screen.getByText("Lab simulator device")).toBeTruthy();
      expect(screen.getByText("my_sim")).toBeTruthy();
      expect(screen.getByText("my_sim_calibration")).toBeTruthy();
      await expectNoA11yViolations();

      fireEvent.change(screen.getByPlaceholderText("e.g., 64Q, Chip001"), {
        target: { value: "sim-16q" },
      });
      fireEvent.click(screen.getByRole("button", { name: "Create Chip" }));
      await waitFor(() =>
        expect(mocks.mutate).toHaveBeenCalledWith({
          data: {
            chip_id: "sim-16q",
            size: 16,
            topology_id: "square-lattice-mux-16",
            config: { preset: "my_sim_preset" },
          },
        }),
      );
    });

    it("offers the preset's template on its backend for the created chip", () => {
      simulatorDeployment();
      const { navigate } = renderWithRouter(<CreateChipModal isOpen onClose={vi.fn()} />);
      const config = {
        status: "created",
        path: "sim-16q",
        preset: "my_sim_preset",
        files: [],
        message: "Created sim-16q/.",
      };

      act(() => mocks.mutationOptions?.onSuccess({ data: { chip_id: "sim-16q", config } }));

      const [, options] = mocks.toastSuccess.mock.calls[0];
      options.action.onClick();
      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({
          href: "/workflow/new?backend=my_sim&template=my_sim_calibration&chip_id=sim-16q",
        }),
      );
    });
  });
});
