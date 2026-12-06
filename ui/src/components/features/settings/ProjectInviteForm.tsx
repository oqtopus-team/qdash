"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";

const projectInviteSchema = z.object({
  username: z.string().trim().min(1, "Enter a username."),
  role: z.enum(["viewer", "editor"]),
});

type ProjectInviteFormInput = z.input<typeof projectInviteSchema>;
export type ProjectInviteFormData = z.output<typeof projectInviteSchema>;

interface ProjectInviteFormProps {
  /** Sends the invite. Reject to keep the entered values; the caller reports the API error. */
  onInvite: (data: ProjectInviteFormData) => Promise<void>;
  disabled?: boolean;
}

const usernameErrorId = "project-invite-username-error";

/** Owner form that adds a member to the current project as a Viewer or Editor. */
export function ProjectInviteForm({ onInvite, disabled = false }: ProjectInviteFormProps) {
  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<ProjectInviteFormInput, unknown, ProjectInviteFormData>({
    resolver: zodResolver(projectInviteSchema),
    defaultValues: { username: "", role: "viewer" },
  });

  const submit = async (data: ProjectInviteFormData) => {
    try {
      await onInvite(data);
      reset();
    } catch {
      // The caller renders the API error; keep the values so the owner can retry.
    }
  };

  return (
    <form
      className="mt-4 grid items-start gap-3 rounded-lg bg-base-100 p-4 md:grid-cols-[1fr_160px_auto]"
      onSubmit={handleSubmit(submit)}
      noValidate
    >
      <div>
        <input
          className={`input input-bordered w-full ${errors.username ? "input-error" : ""}`}
          placeholder="Username"
          aria-label="Username"
          autoComplete="off"
          aria-invalid={Boolean(errors.username)}
          aria-describedby={errors.username ? usernameErrorId : undefined}
          {...register("username")}
        />
        {errors.username && (
          <p id={usernameErrorId} className="mt-1 text-sm text-error">
            {errors.username.message}
          </p>
        )}
      </div>
      <select className="select select-bordered w-full" aria-label="Role" {...register("role")}>
        <option value="viewer">Viewer</option>
        <option value="editor">Editor</option>
      </select>
      <button type="submit" className="btn btn-primary" disabled={disabled || isSubmitting}>
        Add Member
      </button>
    </form>
  );
}
