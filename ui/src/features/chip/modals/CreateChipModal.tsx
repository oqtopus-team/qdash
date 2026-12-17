import { zodResolver } from "@hookform/resolvers/zod";
import { useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { useQueryClient } from "@tanstack/react-query";

import { useCreateChip, getListChipsQueryKey, useListChipConfigSources } from "@/client/chip/chip";
import { useListTopologies } from "@/client/topology/topology";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/Dialog";
import { SelectedLabel } from "@/components/ui/SelectedLabel";
import { useToast } from "@/components/ui/Toast/useToast";
import { ViewSwitch, type ViewSwitchItem } from "@/components/ui/ViewSwitch";
import { newFlowTemplateHref } from "@/lib/flowTemplates";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import type { ChipCreateSubmission } from "@/features/first-calibration/useChipPageJourney";
import type { ChipConfigResult, ConfigPresetResponse } from "@/schemas";

import { canCreatePresetChip, resolveChipSetupMode } from "../chipSetupMode";

interface TopologyItem {
  id: string;
  name: string;
  num_qubits: number;
}

interface CreateChipModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: (
    chipId: string,
    config: ChipConfigResult | null,
    submission?: ChipCreateSubmission,
  ) => void;
  /**
   * Snapshot taken when Create Chip is submitted and handed back with that submission's answer,
   * so the answer is judged by the guide, user and project it was submitted in.
   */
  captureSubmission?: () => ChipCreateSubmission;
  /**
   * The first calibration guide takes the user on from the new chip, so the success message
   * leaves out its Open template shortcut, which would bypass the guide.
   */
  guidedByJourney?: boolean;
  /** Chip IDs already registered in the current project; their configurations cannot be reused. */
  existingChipIds?: string[];
}

const EMPTY_WIRING = "";

/** Whether the dialog creates a new configuration or registers a chip for an existing one. */
type SetupSource = "new" | "existing";

const SETUP_SOURCE_ITEMS: readonly ViewSwitchItem<SetupSource>[] = [
  { value: "new", label: "Create new" },
  { value: "existing", label: "Use existing config" },
];

const NO_EXISTING_CONFIG = "";

/** The topology that fits a configuration of `muxCount` MUXes, 4 qubits each, if any. */
function matchTopologyForMux(
  topologies: TopologyItem[],
  muxCount: number,
): TopologyItem | undefined {
  const qubits = muxCount * 4;
  return (
    topologies.find((t) => t.id === `square-lattice-mux-${qubits}`) ??
    topologies.find((t) => t.num_qubits === qubits)
  );
}

// The topology is required only for a hardware chip; submit() checks it there.
const createChipSchema = z.object({
  chipId: z.string().trim().min(1, "Chip ID is required"),
  topologyId: z.string(),
  createConfig: z.boolean(),
  wiringSource: z.string(),
  // Empty until the user picks one; the deployment's default controller backend applies.
  controllerBackend: z.string(),
});

type CreateChipFormData = z.infer<typeof createChipSchema>;

export function CreateChipModal({
  isOpen,
  onClose,
  onSuccess,
  guidedByJourney = false,
  captureSubmission,
  existingChipIds = [],
}: CreateChipModalProps) {
  const [serverError, setServerError] = useState<string | null>(null);
  const [setupSource, setSetupSource] = useState<SetupSource>("new");
  const [existingSystemId, setExistingSystemId] = useState(NO_EXISTING_CONFIG);
  const {
    register,
    handleSubmit,
    reset,
    setError,
    setValue,
    watch,
    formState: { errors },
  } = useForm<CreateChipFormData>({
    resolver: zodResolver(createChipSchema),
    defaultValues: {
      chipId: "",
      topologyId: "",
      createConfig: true,
      wiringSource: EMPTY_WIRING,
      controllerBackend: "",
    },
  });
  const selectedTopologyId = watch("topologyId");
  const chipIdValue = watch("chipId");
  const createConfig = watch("createConfig");
  const wiringSource = watch("wiringSource");
  const chosenControllerBackend = watch("controllerBackend");
  const toast = useToast();
  const navigate = useNavigate();

  // Systems in the backend configuration tree whose wiring a new chip can copy
  const { data: configSourcesData, isError: isConfigSourcesError } = useListChipConfigSources(
    undefined,
    { query: { enabled: isOpen } },
  );
  const configAvailable = configSourcesData?.data?.available ?? false;
  const configSources = configSourcesData?.data?.sources ?? [];
  // Controller backends a new chip may run come from the deployment backend, such as the
  // control hardware families its templates cover; none are listed when it has no such choice.
  const controllerBackends = configSourcesData?.data?.controller_backends ?? [];
  const defaultControllerBackend = configSourcesData?.data?.default_controller_backend ?? "";
  const selectedControllerBackend = chosenControllerBackend || defaultControllerBackend;
  // A preset deployment, such as the Qubex emulator, creates only its preset's device; until the
  // deployment is known, no setup controls are shown so it never offers hardware settings.
  const setupMode = resolveChipSetupMode(configSourcesData?.data, {
    isError: isConfigSourcesError,
  });
  const presetSetup = setupMode.kind === "preset" ? setupMode : null;

  // A chip can be registered for a configuration already in the tree (system_id == chip_id);
  // the directory is used as is, on hardware and emulator deployments alike.
  const canUseExistingConfig =
    setupMode.kind !== "pending" && configAvailable && configSources.length > 0;
  const usesExistingConfig = canUseExistingConfig && setupSource === "existing";
  const registeredChipIds = useMemo(() => new Set(existingChipIds), [existingChipIds]);
  const unregisteredSources = configSources.filter(
    (source) => !registeredChipIds.has(source.system_id),
  );
  const selectedExistingSource = unregisteredSources.find(
    (source) => source.system_id === existingSystemId,
  );

  // Fetch available topologies
  const { data: topologiesData, isLoading: isLoadingTopologies } = useListTopologies(undefined, {
    query: {
      staleTime: Infinity,
    },
  });

  // Parse topologies from API response (Axios wraps in .data)
  const topologies = useMemo(() => {
    const axiosResponse = topologiesData as { data?: { topologies?: TopologyItem[] } } | undefined;
    return axiosResponse?.data?.topologies ?? [];
  }, [topologiesData]);

  // Group topologies by size for better UX
  const groupedTopologies = useMemo(() => {
    const grouped = new Map<number, TopologyItem[]>();
    topologies.forEach((t) => {
      const existing = grouped.get(t.num_qubits) ?? [];
      existing.push(t);
      grouped.set(t.num_qubits, existing);
    });
    // Sort by size
    return Array.from(grouped.entries()).sort(([a], [b]) => a - b);
  }, [topologies]);

  // Get selected topology details
  const selectedTopology = useMemo(
    () => topologies.find((t) => t.id === selectedTopologyId),
    [topologies, selectedTopologyId],
  );

  // Set default topology when data loads
  useEffect(() => {
    if (!selectedTopologyId && topologies.length > 0) {
      // Default to first 64-qubit topology or first available
      const default64 = topologies.find((t) => t.num_qubits === 64);
      setValue("topologyId", default64?.id ?? topologies[0].id, {
        shouldValidate: true,
      });
    }
  }, [setValue, topologies, selectedTopologyId]);

  // Choosing an existing configuration picks the topology that fits its MUX count; the user can
  // still change it. Each selection is matched once, so a manual topology choice is not
  // overwritten until another configuration is chosen.
  const autoMatchedSystemId = useRef<string | null>(null);
  const existingSelection = usesExistingConfig ? selectedExistingSource : undefined;
  const existingSelectionId = existingSelection?.system_id;
  const existingSelectionMuxCount = existingSelection?.mux_count;
  useEffect(() => {
    if (existingSelectionId === undefined || existingSelectionMuxCount === undefined) {
      autoMatchedSystemId.current = null;
      return;
    }
    if (autoMatchedSystemId.current === existingSelectionId) return;
    const match = matchTopologyForMux(topologies, existingSelectionMuxCount);
    if (!match) return;
    autoMatchedSystemId.current = existingSelectionId;
    setValue("topologyId", match.id, { shouldValidate: true });
  }, [setValue, topologies, existingSelectionId, existingSelectionMuxCount]);

  const resetDialog = () => {
    autoMatchedSystemId.current = null;
    reset();
    setServerError(null);
    setSetupSource("new");
    setExistingSystemId(NO_EXISTING_CONFIG);
  };

  const changeSetupSource = (source: SetupSource) => {
    setSetupSource(source);
    setServerError(null);
    if (source === "existing" && !selectedExistingSource) {
      setExistingSystemId(unregisteredSources[0]?.system_id ?? NO_EXISTING_CONFIG);
    }
  };

  const queryClient = useQueryClient();

  // The snapshot of the submission whose answer is pending; the submit button stays disabled
  // until it answers, so one submission is in flight at a time.
  const pendingSubmission = useRef<ChipCreateSubmission | undefined>(undefined);
  // Whether the pending submission registers an existing configuration rather than creating one.
  const pendingUsesExistingConfig = useRef(false);

  const createChipMutation = useCreateChip({
    mutation: {
      onSuccess: (data) => {
        // Invalidate chips list to refresh
        queryClient.invalidateQueries({ queryKey: getListChipsQueryKey() });

        const config = data.data?.config;
        const registeredExisting = pendingUsesExistingConfig.current;
        pendingUsesExistingConfig.current = false;
        if (registeredExisting && data.data) {
          // No configuration is created, so the API returns no config message.
          toast.success(
            `Registered chip ${data.data.chip_id} with its existing configuration ${data.data.chip_id}/.`,
          );
        } else if (config?.message) {
          if (config.status === "created") {
            const templateId =
              !guidedByJourney &&
              presetSetup !== null &&
              config.preset === presetSetup.preset.preset_id &&
              presetSetup.preset.workflow_template_id;
            toast.success(
              config.message,
              templateId
                ? {
                    action: {
                      label: "Open template",
                      onClick: () =>
                        void navigate({
                          href: newFlowTemplateHref(
                            presetSetup.backend,
                            templateId,
                            data.data.chip_id,
                          ),
                        }),
                    },
                  }
                : undefined,
            );
          } else {
            toast.info(config.message);
          }
        }

        // The success callback goes first, so a page that leaves for another route has done so
        // before the dialog reports its close.
        const submission = pendingSubmission.current;
        pendingSubmission.current = undefined;
        if (onSuccess && data.data) {
          onSuccess(data.data.chip_id, config ?? null, submission);
        }

        // Reset form and close modal
        resetDialog();
        onClose();
      },
      onError: (err: Error) => {
        pendingSubmission.current = undefined;
        pendingUsesExistingConfig.current = false;
        setServerError(getApiErrorMessage(err, "Failed to create chip"));
      },
    },
  });

  const create = (
    request: Parameters<typeof createChipMutation.mutate>[0],
    { existingConfig = false }: { existingConfig?: boolean } = {},
  ) => {
    pendingSubmission.current = captureSubmission?.();
    pendingUsesExistingConfig.current = existingConfig;
    createChipMutation.mutate(request);
  };

  const submit = (data: CreateChipFormData) => {
    if (setupMode.kind === "pending") return;
    setServerError(null);
    if (setupMode.kind === "preset") {
      // Never fall back to a hardware chip on a preset deployment.
      if (!canCreatePresetChip(setupMode)) return;
      create({
        data: {
          chip_id: data.chipId,
          size: setupMode.preset.n_qubits,
          topology_id: setupMode.preset.topology_id,
          config: { preset: setupMode.preset.preset_id },
        },
      });
      return;
    }
    if (!selectedTopology) {
      setError("topologyId", { message: "Please select a topology template" });
      return;
    }

    const withConfig = configAvailable && data.createConfig;
    const controllerBackend = data.controllerBackend || defaultControllerBackend;
    create({
      data: {
        chip_id: data.chipId,
        size: selectedTopology.num_qubits,
        topology_id: data.topologyId,
        config: withConfig
          ? data.wiringSource
            ? { source_system_id: data.wiringSource }
            : controllerBackend
              ? { backend: controllerBackend }
              : {}
          : { create: false },
      },
    });
  };

  // An existing configuration names the chip, so the Chip ID field and its validation are skipped.
  const submitExisting = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selectedExistingSource) return;
    setServerError(null);
    if (!selectedTopology) {
      setError("topologyId", { message: "Please select a topology template" });
      return;
    }
    create(
      {
        data: {
          chip_id: selectedExistingSource.system_id,
          size: selectedTopology.num_qubits,
          topology_id: selectedTopology.id,
          config: { create: false },
        },
      },
      { existingConfig: true },
    );
  };

  const handleClose = () => {
    if (!createChipMutation.isPending) {
      resetDialog();
      onClose();
    }
  };

  const topologyField = (
    <div className="form-control">
      <label className="label" htmlFor="topology-select">
        <span className="label-text">Topology Template</span>
      </label>
      {isLoadingTopologies ? (
        <div className="flex items-center gap-2 h-12">
          <span className="loading loading-spinner loading-sm"></span>
          <span className="text-sm text-base-content/60">Loading templates...</span>
        </div>
      ) : (
        <select
          id="topology-select"
          className={`select select-bordered w-full ${errors.topologyId ? "select-error" : ""}`}
          disabled={createChipMutation.isPending}
          aria-invalid={Boolean(errors.topologyId)}
          aria-describedby={errors.topologyId ? "topology-error" : undefined}
          {...register("topologyId")}
        >
          <SelectedLabel />
          {groupedTopologies.map(([size, topos]) => (
            <optgroup key={size} label={`${size} Qubits`}>
              {topos.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      )}
      {errors.topologyId && (
        <p id="topology-error" className="mt-1 text-sm text-error">
          {errors.topologyId.message}
        </p>
      )}
      {selectedTopology && (
        <p className="mt-1 text-xs text-base-content/60">{selectedTopology.num_qubits} qubits</p>
      )}
    </div>
  );

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && handleClose()}>
      <DialogContent>
        <DialogTitle className="mb-4">Create New Chip</DialogTitle>

        <form
          onSubmit={usesExistingConfig ? submitExisting : handleSubmit(submit)}
          className="space-y-4"
          noValidate
        >
          {canUseExistingConfig && (
            <ViewSwitch
              items={SETUP_SOURCE_ITEMS}
              value={usesExistingConfig ? "existing" : "new"}
              onValueChange={(source) => {
                if (!createChipMutation.isPending) changeSetupSource(source);
              }}
              ariaLabel="Chip configuration source"
              size="sm"
            />
          )}

          {usesExistingConfig ? (
            <>
              <ExistingConfigSetup
                sources={configSources}
                registeredChipIds={registeredChipIds}
                selectedSystemId={selectedExistingSource?.system_id ?? NO_EXISTING_CONFIG}
                onSelect={(systemId) => {
                  setServerError(null);
                  setExistingSystemId(systemId);
                }}
                disabled={createChipMutation.isPending}
              />
              {unregisteredSources.length > 0 && topologyField}
            </>
          ) : (
            <>
              {/* Chip ID Input */}
              <div className="form-control">
                <label className="label" htmlFor="chip-id-input">
                  <span className="label-text">Chip ID</span>
                </label>
                <input
                  id="chip-id-input"
                  type="text"
                  placeholder="e.g., 64Q, Chip001"
                  className={`input input-bordered w-full ${errors.chipId ? "input-error" : ""}`}
                  disabled={createChipMutation.isPending}
                  aria-invalid={Boolean(errors.chipId)}
                  aria-describedby={errors.chipId ? "chip-id-error" : undefined}
                  {...register("chipId")}
                />
                {errors.chipId && (
                  <p id="chip-id-error" className="mt-1 text-sm text-error">
                    {errors.chipId.message}
                  </p>
                )}
              </div>

              {setupMode.kind === "pending" ? (
                setupMode.failed ? (
                  <div className="alert alert-error alert-soft" role="alert">
                    <span className="min-w-0 break-words">
                      Unable to check how this deployment creates chips. Close and reopen this
                      dialog to retry.
                    </span>
                  </div>
                ) : (
                  <div className="flex items-center gap-2">
                    <span className="loading loading-spinner loading-sm shrink-0"></span>
                    <span className="text-sm text-base-content/60">Checking the deployment...</span>
                  </div>
                )
              ) : setupMode.kind === "preset" ? (
                <PresetDeviceSetup
                  backend={setupMode.backend}
                  preset={setupMode.preset}
                  configAvailable={setupMode.configAvailable}
                  chipId={chipIdValue.trim()}
                  topologyName={
                    topologies.find((topology) => topology.id === setupMode.preset.topology_id)
                      ?.name
                  }
                />
              ) : (
                <>
                  {topologyField}

                  {/* Backend configuration directory (system_id == chip_id) */}
                  <fieldset
                    className="min-w-0 space-y-2 rounded-lg border border-base-300 p-3"
                    data-coachmark="chip-config"
                  >
                    <legend className="px-1 text-sm font-medium">Backend configuration</legend>
                    {!configAvailable ? (
                      <p className="text-sm text-base-content/60">
                        No backend configuration tree is mounted, so only the chip record is
                        created.
                      </p>
                    ) : (
                      <>
                        <label className="choice-field text-sm">
                          <input
                            type="checkbox"
                            className="checkbox checkbox-sm"
                            disabled={createChipMutation.isPending}
                            {...register("createConfig")}
                          />
                          <span className="min-w-0 flex-1">
                            Create{" "}
                            <code className="break-all">{chipIdValue.trim() || "<chip_id>"}/</code>{" "}
                            with system ID = chip ID
                          </span>
                        </label>
                        {createConfig && (
                          <>
                            <div className="form-control">
                              <label className="label" htmlFor="wiring-source-select">
                                <span className="label-text">Wiring</span>
                              </label>
                              <select
                                id="wiring-source-select"
                                className="select select-bordered select-sm w-full"
                                disabled={createChipMutation.isPending}
                                {...register("wiringSource")}
                              >
                                <option value={EMPTY_WIRING}>Start from template</option>
                                {configSources.map((source) => (
                                  <option key={source.system_id} value={source.system_id}>
                                    Copy from {source.system_id} ({source.backend},{" "}
                                    {source.mux_count} MUX)
                                  </option>
                                ))}
                              </select>
                            </div>
                            {wiringSource === EMPTY_WIRING && controllerBackends.length > 0 && (
                              <div className="form-control">
                                <label className="label" htmlFor="backend-select">
                                  <span className="label-text">Backend</span>
                                </label>
                                <select
                                  id="backend-select"
                                  className="select select-bordered select-sm w-full"
                                  disabled={createChipMutation.isPending}
                                  value={selectedControllerBackend}
                                  onChange={(event) =>
                                    setValue("controllerBackend", event.target.value)
                                  }
                                >
                                  {controllerBackends.map((backend) => (
                                    <option key={backend} value={backend}>
                                      {backend}
                                    </option>
                                  ))}
                                </select>
                              </div>
                            )}
                            <p className="text-xs break-words text-base-content/60">
                              {wiringSource === EMPTY_WIRING
                                ? "Config templates include commented examples. Edit hardware settings on the Config page before running."
                                : `Wiring, boxes and other hardware files are copied from ${wiringSource}.`}{" "}
                              Parameter files start from templates. An existing directory is kept as
                              is. Push the new files from the Config page.
                            </p>
                          </>
                        )}
                      </>
                    )}
                  </fieldset>
                </>
              )}
            </>
          )}

          {/* Error Message */}
          {serverError && (
            <div id="chip-error" className="alert alert-error" role="alert">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                className="stroke-current shrink-0 h-6 w-6"
                fill="none"
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth="2"
                  d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z"
                />
              </svg>
              <span>{serverError}</span>
            </div>
          )}

          {/* Action Buttons */}
          <div className="modal-action">
            <button
              type="button"
              className="btn"
              onClick={handleClose}
              disabled={createChipMutation.isPending}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              data-coachmark="create-chip-submit"
              disabled={
                createChipMutation.isPending ||
                setupMode.kind === "pending" ||
                (usesExistingConfig
                  ? !selectedExistingSource
                  : setupMode.kind === "preset" && !canCreatePresetChip(setupMode))
              }
            >
              {createChipMutation.isPending ? (
                <>
                  <span
                    data-icon="inline-start"
                    className="loading loading-spinner loading-sm"
                    aria-hidden="true"
                  ></span>
                  Creating...
                </>
              ) : (
                "Create Chip"
              )}
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

interface ExistingConfigSetupProps {
  sources: { system_id: string; backend: string; mux_count: number }[];
  registeredChipIds: ReadonlySet<string>;
  selectedSystemId: string;
  onSelect: (systemId: string) => void;
  disabled: boolean;
}

/** Choose a directory in the backend configuration tree to register as a chip, used as is. */
function ExistingConfigSetup({
  sources,
  registeredChipIds,
  selectedSystemId,
  onSelect,
  disabled,
}: ExistingConfigSetupProps) {
  const allRegistered = sources.every((source) => registeredChipIds.has(source.system_id));
  return (
    <fieldset className="min-w-0 space-y-2 rounded-lg border border-base-300 p-3">
      <legend className="px-1 text-sm font-medium">Backend configuration</legend>
      <div className="form-control">
        <label className="label" htmlFor="existing-config-select">
          <span className="label-text">Existing configuration</span>
        </label>
        <select
          id="existing-config-select"
          className="select select-bordered select-sm w-full"
          value={selectedSystemId}
          disabled={disabled || allRegistered}
          onChange={(event) => onSelect(event.target.value)}
        >
          {selectedSystemId === NO_EXISTING_CONFIG && (
            <option value={NO_EXISTING_CONFIG} disabled>
              Select a configuration
            </option>
          )}
          {sources.map((source) => {
            const registered = registeredChipIds.has(source.system_id);
            return (
              <option key={source.system_id} value={source.system_id} disabled={registered}>
                {source.system_id} ({source.backend}, {source.mux_count} MUX)
                {registered ? " (already registered)" : ""}
              </option>
            );
          })}
        </select>
      </div>
      {allRegistered ? (
        <div className="alert alert-warning alert-soft" role="alert">
          <span className="min-w-0 break-words">
            Every existing configuration is already registered as a chip in this project. Switch to
            Create new to add a chip with a new configuration.
          </span>
        </div>
      ) : (
        <p className="text-xs break-words text-base-content/60">
          {selectedSystemId ? (
            <>
              The chip ID is <code className="break-all">{selectedSystemId}</code>. The existing{" "}
              <code className="break-all">{selectedSystemId}/</code> directory
            </>
          ) : (
            "The selected directory"
          )}{" "}
          is used as is; no files are copied or modified.
        </p>
      )}
    </fieldset>
  );
}

interface PresetDeviceSetupProps {
  backend: string;
  preset: ConfigPresetResponse;
  configAvailable: boolean;
  chipId: string;
  topologyName?: string;
}

/** The fixed device every chip of a preset deployment is; nothing to choose. */
function PresetDeviceSetup({
  backend,
  preset,
  configAvailable,
  chipId,
  topologyName,
}: PresetDeviceSetupProps) {
  return (
    <fieldset
      className="min-w-0 space-y-2 rounded-lg border border-base-300 p-3"
      aria-describedby="preset-device-summary"
    >
      <legend className="px-1 text-sm font-medium">{preset.name}</legend>
      <p id="preset-device-summary" className="text-xs break-words text-base-content/60">
        {preset.description}
      </p>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
        <dt className="text-base-content/60">Backend</dt>
        <dd className="min-w-0">
          <code className="break-all">{backend}</code>
        </dd>
        <dt className="text-base-content/60">Topology</dt>
        <dd className="min-w-0 break-words" data-testid="preset-device-topology">
          {topologyName ? `${topologyName} ` : ""}
          <code className="break-all text-xs">{preset.topology_id}</code>
        </dd>
        <dt className="text-base-content/60">Size</dt>
        <dd className="min-w-0">
          {preset.n_qubits} qubits, {preset.mux_count} MUX
        </dd>
        <dt className="text-base-content/60">Configuration</dt>
        <dd className="min-w-0 break-words">
          <code className="break-all">{chipId || "<chip_id>"}/</code> generated from the chip ID
        </dd>
      </dl>
      {configAvailable ? (
        <p className="text-xs break-words text-base-content/60">
          Writes the preset&apos;s configuration files and keeps an existing directory as is.
          Calibrate it with the <code className="break-all">{preset.workflow_template_id}</code>{" "}
          template.
        </p>
      ) : (
        <div className="alert alert-warning alert-soft" role="alert">
          <span className="min-w-0 break-words">
            No configuration tree is mounted, so the preset&apos;s configuration cannot be generated
            and no chip can be created. Mount the configuration tree for this deployment, then
            reopen this dialog.
          </span>
        </div>
      )}
    </fieldset>
  );
}
