import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

import { projectFormSchema, type ProjectFormData, type ProjectFormInput } from "./projectForm";

interface CreateProjectDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Creates the project. Reject to keep the entered values; `error` then explains why. */
  onCreate: (data: ProjectFormData) => Promise<void>;
  error?: string | null;
}

const nameErrorId = "create-project-name-error";
const descriptionErrorId = "create-project-description-error";

/** Dialog in which a user creates a project they own. */
export function CreateProjectDialog({
  open,
  onOpenChange,
  onCreate,
  error = null,
}: CreateProjectDialogProps) {
  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<ProjectFormInput, unknown, ProjectFormData>({
    resolver: zodResolver(projectFormSchema),
    defaultValues: { name: "", description: "" },
  });

  const submit = async (data: ProjectFormData) => {
    try {
      await onCreate(data);
      reset();
    } catch {
      // The caller renders the API error; keep the values so the user can retry.
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !isSubmitting && onOpenChange(next)}>
      <DialogContent className="max-w-md">
        <DialogTitle className="text-base">New project</DialogTitle>
        <DialogDescription className="mt-1 text-sm text-base-content/70">
          You become the owner and can invite others. Its calibration data starts empty and stays
          separate from your other projects.
        </DialogDescription>

        <form className="mt-4 flex flex-col gap-4" onSubmit={handleSubmit(submit)} noValidate>
          <div className="flex flex-col gap-1">
            <label className="text-sm font-medium" htmlFor="create-project-name">
              Name
            </label>
            <input
              id="create-project-name"
              className={`input input-bordered w-full ${errors.name ? "input-error" : ""}`}
              autoComplete="off"
              aria-invalid={Boolean(errors.name)}
              aria-describedby={errors.name ? nameErrorId : undefined}
              {...register("name")}
            />
            {errors.name && (
              <p id={nameErrorId} className="text-sm text-error">
                {errors.name.message}
              </p>
            )}
          </div>

          <div className="flex flex-col gap-1">
            <label className="text-sm font-medium" htmlFor="create-project-description">
              Description <span className="font-normal text-base-content/60">(optional)</span>
            </label>
            <textarea
              id="create-project-description"
              className={`textarea textarea-bordered w-full ${
                errors.description ? "textarea-error" : ""
              }`}
              rows={3}
              aria-invalid={Boolean(errors.description)}
              aria-describedby={errors.description ? descriptionErrorId : undefined}
              {...register("description")}
            />
            {errors.description && (
              <p id={descriptionErrorId} className="text-sm text-error">
                {errors.description.message}
              </p>
            )}
          </div>

          {error && (
            <div role="alert" className="alert alert-error text-sm">
              <span>{error}</span>
            </div>
          )}

          <div className="modal-action mt-0">
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => onOpenChange(false)}
              disabled={isSubmitting}
            >
              Cancel
            </button>
            <button type="submit" className="btn btn-primary" disabled={isSubmitting}>
              {isSubmitting && (
                <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
              )}
              Create project
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
