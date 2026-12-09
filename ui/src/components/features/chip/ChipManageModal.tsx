"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { AlertTriangle, Save, Trash2, X } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";

import {
  getGetChipDeletionImpactQueryOptions,
  getGetChipQueryKey,
  getListChipsQueryKey,
  useDeleteChip,
  useGetChip,
  useGetChipDeletionImpact,
  useUpdateChip,
} from "@/client/chip/chip";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { getApiErrorMessage } from "@/lib/utils/apiError";
import { formatDateTime } from "@/lib/utils/datetime";
import {
  UpdateChipRequestActivityStatus,
  type ChipResponse,
  type UpdateChipRequest,
} from "@/schemas";

interface ChipManageModalProps {
  chipId: string;
  onClose: () => void;
  /** Called after a successful delete — caller should clear the selected chip. */
  onDeleted?: () => void;
}

/** Maximum note length accepted by `UpdateChipRequest`. */
const NOTE_MAX_LENGTH = 5000;

/** Zod schema for the chip settings form; output matches `UpdateChipRequest`. */
const chipSettingsSchema = z.object({
  topologyId: z
    .string()
    .trim()
    .transform((value) => (value === "" ? null : value)),
  activityStatus: z.enum(UpdateChipRequestActivityStatus, {
    error: "Select an activity status",
  }),
  note: z.string().max(NOTE_MAX_LENGTH, `Note must be ${NOTE_MAX_LENGTH} characters or fewer`),
});

type ChipSettingsFormInput = z.input<typeof chipSettingsSchema>;
type ChipSettingsFormData = z.output<typeof chipSettingsSchema>;

/** Builds the settings form values from the stored chip. */
function toFormValues(chip: ChipResponse | undefined): ChipSettingsFormInput {
  return {
    topologyId: chip?.topology_id ?? "",
    activityStatus: chip?.activity_status ?? "active",
    note: chip?.note?.content ?? "",
  };
}

/** Manages the selected chip's settings and deletion. */
export function ChipManageModal({ chipId, onClose, onDeleted }: ChipManageModalProps) {
  const queryClient = useQueryClient();
  const { data: chipData } = useGetChip(chipId);
  const { data: impactData, refetch: refetchImpact } = useGetChipDeletionImpact(chipId);
  const updateChip = useUpdateChip();
  const deleteChip = useDeleteChip();

  const chip = chipData?.data;
  const impact = impactData?.data;

  const [serverError, setServerError] = useState<string | null>(null);
  const formGenerationRef = useRef(0);
  const [forceDelete, setForceDelete] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<ChipSettingsFormInput, unknown, ChipSettingsFormData>({
    resolver: zodResolver(chipSettingsSchema),
    defaultValues: toFormValues(chip),
  });
  const isSaving = isSubmitting || updateChip.isPending;
  const isPending = isSaving || deleteChip.isPending;

  useEffect(() => {
    if (chip) {
      reset(toFormValues(chip));
      // A save failure belongs to the values it was submitted with, not to the reloaded chip.
      formGenerationRef.current += 1;
      setServerError(null);
    }
  }, [chip, reset]);

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: getListChipsQueryKey() });
    queryClient.invalidateQueries({ queryKey: getGetChipQueryKey(chipId) });
    queryClient.invalidateQueries({
      queryKey: getGetChipDeletionImpactQueryOptions(chipId).queryKey,
    });
  };

  /** Saves the validated settings and surfaces an API failure as a server error. */
  const handleSave = async (data: ChipSettingsFormData) => {
    setServerError(null);
    const generation = formGenerationRef.current;
    const body: UpdateChipRequest = {
      topology_id: data.topologyId,
      activity_status: data.activityStatus,
      note: data.note,
    };
    try {
      await updateChip.mutateAsync({ chipId, data: body });
    } catch (err) {
      // A reset replaces the submitted values, so their failure no longer applies.
      if (formGenerationRef.current === generation) {
        setServerError(getApiErrorMessage(err, "Failed to update chip."));
      }
      return;
    }
    invalidate();
  };

  const handleDelete = async () => {
    if (!confirmDelete) {
      setConfirmDelete(true);
      await refetchImpact();
      return;
    }
    await deleteChip.mutateAsync({
      chipId,
      params: { force: forceDelete },
    });
    invalidate();
    onDeleted?.();
    onClose();
  };

  return (
    <Dialog open onOpenChange={(open) => !open && !isPending && onClose()}>
      <DialogContent className="max-w-2xl">
        <div className="flex items-center justify-between mb-4">
          <DialogTitle>Manage chip · {chipId}</DialogTitle>
          <button
            type="button"
            className="btn btn-ghost btn-sm btn-square"
            onClick={onClose}
            disabled={isPending}
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <DialogDescription className="sr-only">
          Update chip metadata or permanently delete this chip.
        </DialogDescription>

        {!chip ? (
          <div className="text-base-content/60 text-sm">Loading…</div>
        ) : (
          <div className="space-y-5">
            {/* Read-only meta */}
            <div className="text-xs text-base-content/60 grid grid-cols-2 gap-2">
              <div>
                <span className="opacity-60">Size:</span> {chip.size} qubits
              </div>
              <div>
                <span className="opacity-60">Installed:</span> {formatDateTime(chip.installed_at)}
              </div>
              <div>
                <span className="opacity-60">Status:</span>{" "}
                <span
                  className={
                    chip.activity_status === "inactive"
                      ? "badge badge-ghost badge-sm"
                      : "badge badge-success badge-sm"
                  }
                >
                  {chip.activity_status ?? "active"}
                </span>
              </div>
              <div>
                <span className="opacity-60">Current cool-down:</span>{" "}
                {chip.current_cooldown_id ?? (
                  <span className="italic text-base-content/40">none</span>
                )}
              </div>
            </div>

            {/* Edit form */}
            <form className="space-y-3" onSubmit={handleSubmit(handleSave)} noValidate>
              <Field label="Topology ID" htmlFor="chip-manage-topology-id">
                <input
                  id="chip-manage-topology-id"
                  className={`input input-sm input-bordered w-full ${errors.topologyId ? "input-error" : ""}`}
                  placeholder={`square-lattice-mux-${chip.size}`}
                  aria-invalid={Boolean(errors.topologyId)}
                  aria-describedby={describedBy("chip-manage-topology-id", errors.topologyId)}
                  {...register("topologyId")}
                />
                <FieldError
                  id="chip-manage-topology-id-error"
                  message={errors.topologyId?.message}
                />
                <p id="chip-manage-topology-id-hint" className="text-xs text-base-content/50 mt-1">
                  Topology template applied to qubit/coupling layout.
                </p>
              </Field>
              <Field label="Activity status" htmlFor="chip-manage-activity-status">
                <select
                  id="chip-manage-activity-status"
                  className={`select select-sm select-bordered w-full ${errors.activityStatus ? "select-error" : ""}`}
                  aria-invalid={Boolean(errors.activityStatus)}
                  aria-describedby={describedBy(
                    "chip-manage-activity-status",
                    errors.activityStatus,
                  )}
                  {...register("activityStatus")}
                >
                  <option value="active">Active</option>
                  <option value="inactive">Inactive</option>
                </select>
                <FieldError
                  id="chip-manage-activity-status-error"
                  message={errors.activityStatus?.message}
                />
                <p
                  id="chip-manage-activity-status-hint"
                  className="text-xs text-base-content/50 mt-1"
                >
                  Inactive chips remain available but are de-emphasized in chip selection.
                </p>
              </Field>
              <Field label="Note" htmlFor="chip-manage-note">
                <textarea
                  id="chip-manage-note"
                  className={`textarea textarea-bordered w-full text-sm ${errors.note ? "textarea-error" : ""}`}
                  rows={3}
                  placeholder="Serial number, fabrication batch, design doc link…"
                  aria-invalid={Boolean(errors.note)}
                  aria-describedby={
                    [
                      chip.note?.updated_by && "chip-manage-note-hint",
                      errors.note && "chip-manage-note-error",
                    ]
                      .filter(Boolean)
                      .join(" ") || undefined
                  }
                  {...register("note")}
                />
                <FieldError id="chip-manage-note-error" message={errors.note?.message} />
                {chip.note?.updated_by && (
                  <p id="chip-manage-note-hint" className="text-xs text-base-content/50 mt-1">
                    Last edited by {chip.note.updated_by}
                    {chip.note.updated_at && (
                      <>
                        {" · "}
                        {formatDateTime(chip.note.updated_at)}
                      </>
                    )}
                  </p>
                )}
              </Field>
              {serverError && (
                <div className="alert alert-error py-2" role="alert">
                  <span className="text-sm">{serverError}</span>
                </div>
              )}
              <div className="flex justify-end">
                <button type="submit" className="btn btn-sm btn-primary" disabled={isPending}>
                  <Save data-icon="inline-start" />
                  {isSaving ? "Saving…" : "Save changes"}
                </button>
              </div>
            </form>

            {/* Danger zone */}
            <div className="rounded-lg border border-error/40 bg-error/5 p-3 space-y-3">
              <div className="flex items-center gap-2 text-sm font-medium text-error">
                <AlertTriangle className="h-4 w-4" />
                Danger zone
              </div>

              {impact && (
                <div className="text-xs space-y-1">
                  <div>
                    <span className="font-medium">Hard-deleted:</span> {impact.qubits} qubit
                    {impact.qubits !== 1 ? "s" : ""}, {impact.couplings} coupling
                    {impact.couplings !== 1 ? "s" : ""}
                  </div>
                  <div className="text-base-content/60">
                    <span className="font-medium">Retained for audit:</span> {impact.task_results}{" "}
                    task result
                    {impact.task_results !== 1 ? "s" : ""}, {impact.qubit_history_snapshots} qubit
                    snapshot
                    {impact.qubit_history_snapshots !== 1 ? "s" : ""},{" "}
                    {impact.coupling_history_snapshots} coupling snapshot
                    {impact.coupling_history_snapshots !== 1 ? "s" : ""}
                  </div>
                  {impact.cooldowns_referencing > 0 && (
                    <div>
                      <span className="font-medium">Detached from:</span>{" "}
                      {impact.cooldowns_referencing} cool-down
                      {impact.cooldowns_referencing !== 1 ? "s" : ""}
                    </div>
                  )}
                  {!impact.can_delete_safely && (
                    <label className="choice-field mt-1">
                      <input
                        type="checkbox"
                        className="checkbox checkbox-sm checkbox-error"
                        checked={forceDelete}
                        onChange={(e) => setForceDelete(e.target.checked)}
                      />
                      <span>
                        I understand this will cascade-delete the chip&apos;s qubits and couplings.
                      </span>
                    </label>
                  )}
                </div>
              )}

              <div className="flex justify-end gap-2">
                {confirmDelete && (
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => {
                      setConfirmDelete(false);
                      setForceDelete(false);
                    }}
                  >
                    Cancel
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn-sm btn-error"
                  onClick={handleDelete}
                  disabled={
                    deleteChip.isPending ||
                    (confirmDelete &&
                      impact !== undefined &&
                      !impact.can_delete_safely &&
                      !forceDelete)
                  }
                >
                  <Trash2 data-icon="inline-start" />
                  {deleteChip.isPending
                    ? "Deleting…"
                    : confirmDelete
                      ? "Confirm delete"
                      : "Delete chip"}
                </button>
              </div>
              {deleteChip.error && (
                <div className="text-xs text-error mt-1">
                  {getApiErrorMessage(deleteChip.error, "Failed to delete chip.")}
                </div>
              )}
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** Joins a field's hint ID with its error ID when the field has an error. */
function describedBy(fieldId: string, error: unknown): string {
  return error ? `${fieldId}-hint ${fieldId}-error` : `${fieldId}-hint`;
}

/** Associates a settings control with its label. */
function Field({
  label,
  htmlFor,
  children,
}: {
  label: string;
  htmlFor: string;
  children: React.ReactNode;
}) {
  return (
    <div>
      <label className="block text-xs text-base-content/60 mb-1" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
    </div>
  );
}

/** Displays a validation message when one is available. */
function FieldError({ id, message }: { id: string; message?: string }) {
  if (!message) return null;
  return (
    <p id={id} className="mt-1 text-xs text-error">
      {message}
    </p>
  );
}
