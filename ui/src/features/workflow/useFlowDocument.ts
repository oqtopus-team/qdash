import { zodResolver } from "@hookform/resolvers/zod";
import { useCallback, useEffect, useRef, useState } from "react";
import { useController, useForm, type FieldErrors } from "react-hook-form";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { GetFlowResponse, SaveFlowRequest } from "@/schemas";

import { useGetCurrentUser } from "@/client/auth/auth";
import { useListChips } from "@/client/chip/chip";
import { getListFlowsQueryKey, saveFlow } from "@/client/flow/flow";
import type { JourneyContext } from "@/features/first-calibration/useFirstCalibrationJourney";
import { flowQueryOptions } from "@/features/workflow/workflowQueries";
import {
  flowPropertiesSchema,
  type FlowPropertiesFormData,
  type FlowPropertiesFormInput,
} from "@/features/workflow/flowMetadataSchema";
import { useToast } from "@/components/ui/Toast";

export type FlowPropertyField = keyof FlowPropertiesFormInput;

const EMPTY_PROPERTIES: FlowPropertiesFormInput = {
  description: "",
  flow_function_name: "",
  username: "",
  chip_id: "",
  backend: "",
  tags: "",
  folder: "",
  default_interval: "",
};

const PROPERTY_FIELDS = Object.keys(EMPTY_PROPERTIES) as FlowPropertyField[];

function samePropertyValues(a: FlowPropertiesFormInput, b: FlowPropertiesFormInput): boolean {
  return PROPERTY_FIELDS.every((field) => a[field] === b[field]);
}

/**
 * One workflow open in an editor pane: its saved source, the draft being edited, its
 * properties, and the save that writes them back. The workflow editor holds one per pane,
 * so each pane edits and saves its own workflow. The properties are a React Hook Form form
 * validated by `flowPropertiesSchema`.
 */
export interface FlowDocument {
  /** The workflow this document is for, or null for an empty pane. */
  name: string | null;
  /** The saved workflow, once it has loaded for `name`. */
  flow: GetFlowResponse | undefined;
  isLoading: boolean;
  error: unknown;
  /**
   * The draft and properties below belong to `name`. False while another workflow's values
   * are still in state, so nothing is shown, edited or saved under the wrong name.
   */
  isReady: boolean;
  code: string;
  setCode: (code: string) => void;
  description: string;
  setDescription: (value: string) => void;
  flowFunctionName: string;
  setFlowFunctionName: (value: string) => void;
  username: string;
  setUsername: (value: string) => void;
  chipId: string;
  setChipId: (value: string) => void;
  /** The target backend whose work pool runs the workflow; "" is the deployment default. */
  backend: string;
  setBackend: (value: string) => void;
  tags: string;
  setTags: (value: string) => void;
  folder: string;
  setFolder: (value: string) => void;
  defaultInterval: string;
  setDefaultInterval: (value: string) => void;
  /** Validation errors of the properties from the last save attempt, cleared as they are fixed. */
  propertyErrors: FieldErrors<FlowPropertiesFormInput>;
  /** The draft differs from the saved source. */
  isDirty: boolean;
  /** The properties differ from the ones last loaded or saved. */
  arePropertiesDirty: boolean;
  /**
   * Validate the properties and save them with the draft under `name`. Invalid properties are
   * not saved; `onInvalid` receives their errors. Does nothing while no workflow is ready or a
   * save is in progress.
   *
   * `prepare`, when given, runs after the properties validate and returns the source to save,
   * such as the draft after formatting, or null to save nothing. A workflow reopened while it
   * runs is not saved.
   */
  save: (
    context: JourneyContext,
    onInvalid?: (errors: FieldErrors<FlowPropertiesFormInput>) => void,
    prepare?: (draft: string) => Promise<string | null>,
  ) => void;
  /** A save is being prepared or is pending. */
  isSaving: boolean;
  saveError: unknown;
  resetSave: () => void;
}

/** The save request for a workflow's draft and its validated properties. */
function buildSaveRequest(
  name: string,
  code: string,
  values: FlowPropertiesFormData,
): SaveFlowRequest {
  return {
    name,
    description: values.description,
    code,
    flow_function_name: values.flow_function_name,
    chip_id: values.chip_id,
    tags: values.tags,
    folder: values.folder,
    // "" resets the workflow to the deployment default backend.
    backend: values.backend,
    default_parameters: {
      username: values.username,
      chip_id: values.chip_id,
    },
    default_run_parameters: values.default_interval
      ? {
          interval: {
            value: values.default_interval,
            value_type: "int",
            unit: "ns",
          },
        }
      : {},
  };
}

export function useFlowDocument(name: string | null): FlowDocument {
  const queryClient = useQueryClient();
  const toast = useToast();
  const { data: userData } = useGetCurrentUser();
  const { data: chipsData } = useListChips();

  const [loadedName, setLoadedName] = useState<string | null>(null);
  // Read by a save that answers later, to tell whether the pane still shows the saved workflow.
  const loadedNameRef = useRef<string | null>(null);
  // Counts each time a workflow is opened, so a save that answers after the pane reopened its
  // workflow does not move the new draft's baseline.
  const openCountRef = useRef(0);
  const [code, setCode] = useState("");
  const [originalCode, setOriginalCode] = useState("");
  // True from a save's start until its request is sent, so a second save waits for it.
  const preparingRef = useRef(false);
  const [isPreparing, setIsPreparing] = useState(false);

  const {
    control,
    handleSubmit,
    reset,
    setValue,
    getValues,
    formState: { errors: propertyErrors },
  } = useForm<FlowPropertiesFormInput, unknown, FlowPropertiesFormData>({
    resolver: zodResolver(flowPropertiesSchema),
    defaultValues: EMPTY_PROPERTIES,
    shouldFocusError: false,
  });
  const { field: descriptionField } = useController({ control, name: "description" });
  const { field: flowFunctionNameField } = useController({ control, name: "flow_function_name" });
  const { field: usernameField } = useController({ control, name: "username" });
  const { field: chipIdField } = useController({ control, name: "chip_id" });
  const { field: backendField } = useController({ control, name: "backend" });
  const { field: tagsField } = useController({ control, name: "tags" });
  const { field: folderField } = useController({ control, name: "folder" });
  const { field: defaultIntervalField } = useController({ control, name: "default_interval" });
  const username = usernameField.value;
  const chipId = chipIdField.value;
  // The properties as last loaded or saved, the baseline of `arePropertiesDirty`.
  const [savedProperties, setSavedProperties] = useState<FlowPropertiesFormInput>(EMPTY_PROPERTIES);

  const { data, isLoading, error } = useQuery(flowQueryOptions(name));
  const flow = name ? data?.data : undefined;

  // The signed-in user, read when a workflow loads without a saved username.
  const currentUsername = useRef<string | undefined>(undefined);
  useEffect(() => {
    currentUsername.current = userData?.data?.username;
  });

  // Load the saved workflow into the draft only when it is opened. A refetch of the open
  // workflow, such as the one after a save, never replaces the draft, so edits made while a save
  // was pending survive. When the query drops its data (a project switch resets it), the next
  // answer opens the workflow again.
  useEffect(() => {
    if (!name || !flow) {
      if (loadedNameRef.current !== null) {
        loadedNameRef.current = null;
        setLoadedName(null);
      }
      return;
    }
    if (loadedNameRef.current === name) return;
    setCode(flow.code);
    setOriginalCode(flow.code);

    // Set username from flow or fallback to current user
    const flowUsername = (flow.default_parameters?.username as string) || "";
    const runParams = flow.default_run_parameters as
      | Record<string, { value?: string | number }>
      | undefined;
    const loaded: FlowPropertiesFormInput = {
      description: flow.description,
      flow_function_name: flow.flow_function_name,
      username: flowUsername || currentUsername.current || "",
      chip_id: flow.chip_id,
      backend: flow.backend ?? "",
      tags: flow.tags?.join(", ") || "",
      folder: flow.folder ?? "",
      default_interval: runParams?.interval?.value != null ? String(runParams.interval.value) : "",
    };
    reset(loaded);
    setSavedProperties(loaded);
    openCountRef.current += 1;
    loadedNameRef.current = name;
    setLoadedName(name);
  }, [name, flow, reset]);

  // Set default username if not set by flow data
  useEffect(() => {
    if (userData?.data?.username && !username && !flow) {
      setValue("username", userData.data.username);
    }
  }, [userData, username, flow, setValue]);

  // Set default chip_id if not set by flow data
  useEffect(() => {
    if (chipsData?.data?.chips && chipsData.data.chips.length > 0 && !chipId && !flow) {
      // Get the latest chip (sort by installed_at descending)
      const sortedChips = [...chipsData.data.chips].sort((a, b) => {
        const dateA = a.installed_at ? new Date(a.installed_at).getTime() : 0;
        const dateB = b.installed_at ? new Date(b.installed_at).getTime() : 0;
        return dateB - dateA;
      });
      setValue("chip_id", sortedChips[0].chip_id);
    }
  }, [chipsData, chipId, flow, setValue]);

  const isReady = Boolean(name && flow && loadedName === name);

  // A save answers for the user and project it was submitted in; one that lands after a
  // project switch is dropped. The stored source becomes the baseline only while the pane
  // still holds the workflow it was submitted from, so edits made after submitting stay
  // unsaved. The server stores the source formatted; a draft still equal to the submitted
  // source is replaced by the stored text, so the editor shows what was saved.
  const saveMutation = useMutation({
    mutationFn: ({
      request,
    }: {
      request: SaveFlowRequest;
      context: JourneyContext;
      openCount: number;
      properties: FlowPropertiesFormInput;
    }) => saveFlow(request),
    onSuccess: (response, { request, context, openCount, properties }) => {
      if (!context.isCurrent()) return;
      queryClient.invalidateQueries({ queryKey: ["flow", request.name] });
      // The Workflow page lists under ["flows"]; the editor's Explorer uses the generated key.
      queryClient.invalidateQueries({ queryKey: ["flows"] });
      queryClient.invalidateQueries({ queryKey: getListFlowsQueryKey() });
      queryClient.invalidateQueries({ queryKey: ["execution-availability"] });
      if (loadedNameRef.current === request.name && openCountRef.current === openCount) {
        const stored = response.data?.code ?? request.code;
        setOriginalCode(stored);
        setSavedProperties(properties);
        if (stored !== request.code) {
          setCode((current) => (current === request.code ? stored : current));
        }
      }
      toast.success(`${request.name} saved successfully!`);
    },
  });
  const mutateSave = saveMutation.mutate;

  const isMutating = saveMutation.isPending;
  const save = useCallback(
    (
      context: JourneyContext,
      onInvalid?: (errors: FieldErrors<FlowPropertiesFormInput>) => void,
      prepare?: (draft: string) => Promise<string | null>,
    ) => {
      if (!name || !isReady || preparingRef.current || isMutating) return;
      void handleSubmit(async (values) => {
        if (preparingRef.current) return;
        const openCount = openCountRef.current;
        // The form input these validated values came from, the baseline once they are saved.
        const properties = getValues();
        let source = code;
        if (prepare) {
          preparingRef.current = true;
          setIsPreparing(true);
          try {
            const prepared = await prepare(code);
            if (prepared === null) return;
            source = prepared;
          } finally {
            preparingRef.current = false;
            setIsPreparing(false);
          }
          // The pane opened another workflow, or reopened this one, while preparing.
          if (loadedNameRef.current !== name || openCountRef.current !== openCount) return;
          if (!context.isCurrent()) return;
        }
        mutateSave({
          request: buildSaveRequest(name, source, values),
          context,
          openCount,
          properties,
        });
      }, onInvalid)();
    },
    [name, isReady, isMutating, code, handleSubmit, getValues, mutateSave],
  );

  return {
    name,
    flow,
    isLoading: Boolean(name) && isLoading,
    error: name ? error : null,
    isReady,
    code,
    setCode,
    description: descriptionField.value,
    setDescription: descriptionField.onChange,
    flowFunctionName: flowFunctionNameField.value,
    setFlowFunctionName: flowFunctionNameField.onChange,
    username,
    setUsername: usernameField.onChange,
    chipId,
    setChipId: chipIdField.onChange,
    backend: backendField.value,
    setBackend: backendField.onChange,
    tags: tagsField.value,
    setTags: tagsField.onChange,
    folder: folderField.value,
    setFolder: folderField.onChange,
    defaultInterval: defaultIntervalField.value,
    setDefaultInterval: defaultIntervalField.onChange,
    propertyErrors,
    isDirty: isReady && code !== originalCode,
    arePropertiesDirty:
      isReady &&
      !samePropertyValues(
        {
          description: descriptionField.value,
          flow_function_name: flowFunctionNameField.value,
          username,
          chip_id: chipId,
          backend: backendField.value,
          tags: tagsField.value,
          folder: folderField.value,
          default_interval: defaultIntervalField.value,
        },
        savedProperties,
      ),
    save,
    isSaving: isPreparing || saveMutation.isPending,
    saveError: saveMutation.error,
    resetSave: saveMutation.reset,
  };
}
