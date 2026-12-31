import { useId, useRef, useState } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm, useWatch } from "react-hook-form";

import { useNavigate } from "@tanstack/react-router";

import { useQueryClient } from "@tanstack/react-query";

import {
  getListMetricScriptsQueryKey,
  useCreateMetricScript,
  useListMetricScriptTemplates,
} from "@/client/metric-script/metric-script";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { useToast } from "@/components/ui/Toast";
import { getApiErrorMessage } from "@/lib/utils/apiError";

import {
  BLANK_TEMPLATE_ID,
  newMetricScriptFormSchema,
  toMetricScriptCreateRequest,
  type NewMetricScriptFormData,
  type NewMetricScriptFormInput,
} from "./newMetricScriptForm";

interface NewScriptFormProps {
  onCancel: () => void;
  onCreated: () => void;
}

/** Validates the fields, creates the script, and opens it; unmounting with the dialog resets it. */
function NewScriptForm({ onCancel, onCreated }: NewScriptFormProps) {
  const id = useId();
  const blankRadioRef = useRef<HTMLInputElement>(null);
  // Batched notifications delay the pending render; the lock survives success while the dialog closes.
  const creatingRef = useRef(false);
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { data: templatesResponse, isLoading: templatesLoading } = useListMetricScriptTemplates({
    query: { staleTime: Infinity },
  });
  const templates = templatesResponse?.data?.templates ?? [];
  const createMutation = useCreateMetricScript();

  const [error, setError] = useState<string | null>(null);
  const {
    register,
    handleSubmit,
    control,
    setValue,
    formState: { errors },
  } = useForm<NewMetricScriptFormInput, unknown, NewMetricScriptFormData>({
    resolver: zodResolver(newMetricScriptFormSchema),
    defaultValues: {
      name: "",
      description: "",
      visibility: "private",
      templateId: BLANK_TEMPLATE_ID,
    },
  });

  // Controlled radios avoid reading a checked, unmounted radio from React Hook Form's refs.
  const [templateId, visibility] = useWatch({ control, name: ["templateId", "visibility"] });
  const missingTemplate =
    templateId !== BLANK_TEMPLATE_ID &&
    !templates.some((template) => template.template_id === templateId);
  // A reset can empty the list before the refetch answers; only received data confirms removal.
  const templatesLoaded = templatesResponse !== undefined;
  const waitingForTemplate = missingTemplate && templatesLoading;
  const templateError =
    !missingTemplate || templatesLoading
      ? null
      : templatesLoaded
        ? "The selected template is no longer available. Choose another starting point."
        : "The templates could not be loaded. Choose Blank script to continue.";

  /**
   * Create the validated script and open it after success. A selected template that is not
   * listed blocks the request and moves focus to the template choices. Submissions during a
   * request or after success are ignored.
   */
  const submit = (data: NewMetricScriptFormData) => {
    setError(null);
    if (missingTemplate) {
      blankRadioRef.current?.focus();
      return;
    }
    if (creatingRef.current) return;
    creatingRef.current = true;
    createMutation.mutate(
      { data: toMetricScriptCreateRequest(data) },
      {
        onSuccess: (response) => {
          void queryClient.invalidateQueries({ queryKey: getListMetricScriptsQueryKey() });
          toast.success("Script created");
          onCreated();
          void navigate({ href: `/dashboards/scripts/${response.data.script_id}` });
        },
        onError: (mutationError) => {
          creatingRef.current = false;
          setError(getApiErrorMessage(mutationError, "Failed to create the script"));
        },
      },
    );
  };

  const pending = createMutation.isPending;

  return (
    <form
      className="mt-3 flex flex-col gap-3"
      onSubmit={handleSubmit(submit, () => setError(null))}
      noValidate
    >
      <fieldset className="fieldset">
        <legend className="fieldset-legend">
          <label htmlFor={`${id}-name`}>Name</label>
        </legend>
        <input
          id={`${id}-name`}
          className={`input w-full ${errors.name ? "input-error" : ""}`}
          aria-invalid={Boolean(errors.name)}
          aria-describedby={errors.name ? `${id}-name-error` : undefined}
          maxLength={120}
          placeholder="Script name"
          autoFocus
          {...register("name")}
        />
        {errors.name && (
          <p id={`${id}-name-error`} className="text-xs text-error">
            {errors.name.message}
          </p>
        )}
      </fieldset>

      <fieldset className="fieldset">
        <legend className="fieldset-legend">
          <label htmlFor={`${id}-description`}>Description</label>
        </legend>
        <textarea
          id={`${id}-description`}
          className={`textarea w-full ${errors.description ? "textarea-error" : ""}`}
          aria-invalid={Boolean(errors.description)}
          aria-describedby={errors.description ? `${id}-description-error` : undefined}
          rows={2}
          maxLength={2000}
          placeholder="What the script computes"
          {...register("description")}
        />
        {errors.description && (
          <p id={`${id}-description-error`} className="text-xs text-error">
            {errors.description.message}
          </p>
        )}
      </fieldset>

      <fieldset
        className="fieldset"
        aria-describedby={templateError ? `${id}-template-error` : undefined}
      >
        <legend className="fieldset-legend">Start from</legend>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <label className="choice-field gap-3 rounded-[var(--radius-field)] border border-base-300 p-3">
            <input
              type="radio"
              name={`${id}-template`}
              ref={blankRadioRef}
              className="radio radio-sm"
              checked={templateId === BLANK_TEMPLATE_ID}
              onChange={() => setValue("templateId", BLANK_TEMPLATE_ID)}
            />
            <span>
              <span className="block font-medium">Blank script</span>
              <span className="block text-xs text-base-content/60">
                One qubit metric to start from
              </span>
            </span>
          </label>
          {templates.map((template) => (
            <label
              key={template.template_id}
              className="choice-field gap-3 rounded-[var(--radius-field)] border border-base-300 p-3"
            >
              <input
                type="radio"
                name={`${id}-template`}
                className="radio radio-sm"
                checked={templateId === template.template_id}
                onChange={() => setValue("templateId", template.template_id)}
              />
              <span>
                <span className="block font-medium">{template.name}</span>
                <span className="block text-xs text-base-content/60">{template.description}</span>
              </span>
            </label>
          ))}
        </div>
        {templatesLoading && <p className="label">Loading templates</p>}
        {templateError && (
          <p id={`${id}-template-error`} role="alert" className="text-xs text-error">
            {templateError}
          </p>
        )}
      </fieldset>

      <fieldset className="fieldset">
        <legend className="fieldset-legend">Visibility</legend>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <label className="choice-field gap-3 rounded-[var(--radius-field)] border border-base-300 p-3">
            <input
              type="radio"
              name={`${id}-visibility`}
              className="radio radio-sm"
              checked={visibility === "private"}
              onChange={() => setValue("visibility", "private")}
            />
            <span>
              <span className="block font-medium">Private</span>
              <span className="block text-xs text-base-content/60">Only you can open it</span>
            </span>
          </label>
          <label className="choice-field gap-3 rounded-[var(--radius-field)] border border-base-300 p-3">
            <input
              type="radio"
              name={`${id}-visibility`}
              className="radio radio-sm"
              checked={visibility === "project"}
              onChange={() => setValue("visibility", "project")}
            />
            <span>
              <span className="block font-medium">Shared with project</span>
              <span className="block text-xs text-base-content/60">
                Members can use it on shared dashboards
              </span>
            </span>
          </label>
        </div>
      </fieldset>

      {error && (
        <div role="alert" className="alert alert-error alert-soft text-sm">
          {error}
        </div>
      )}

      <div className="modal-action mt-2">
        <button type="button" className="btn btn-ghost" onClick={onCancel} disabled={pending}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary" disabled={pending || waitingForTemplate}>
          {pending && (
            <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
          )}
          Create script
        </button>
      </div>
    </form>
  );
}

interface NewMetricScriptDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/** Create a metric script from a template or a blank start, then open it in the editor. */
export function NewMetricScriptDialog({ open, onOpenChange }: NewMetricScriptDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogTitle>New metric script</DialogTitle>
        <DialogDescription className="mt-1 text-xs text-base-content/60">
          Scripts compute per-qubit or per-pair values for dashboard panels
        </DialogDescription>
        <NewScriptForm onCancel={() => onOpenChange(false)} onCreated={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}
