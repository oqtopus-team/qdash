import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { MAX_FOCUS_LENGTH } from "@/features/chat/useChatContext";

const handoffSchema = z.object({
  goal: z.string().trim().max(MAX_FOCUS_LENGTH, `Keep it under ${MAX_FOCUS_LENGTH} characters.`),
});

type HandoffForm = z.infer<typeof handoffSchema>;

/**
 * Starts a new chat from this one: the model writes a brief of the goal, progress, and next
 * steps, and the new chat opens with it in the composer for the user to review and send.
 * The current chat stays as it is.
 */
export function ChatHandoffDialog({
  open,
  onOpenChange,
  onHandoff,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Writes the brief and opens the new chat; rejects with a message to show. */
  onHandoff: (goal: string | undefined) => Promise<void>;
}) {
  const {
    register,
    handleSubmit,
    reset,
    setError,
    formState: { errors, isSubmitting },
  } = useForm<HandoffForm>({ resolver: zodResolver(handoffSchema), defaultValues: { goal: "" } });

  const submit = handleSubmit(async ({ goal }) => {
    try {
      await onHandoff(goal || undefined);
      reset();
    } catch (error) {
      setError("root", {
        message: error instanceof Error ? error.message : "Could not write the brief.",
      });
    }
  });

  // Escape, the overlay, and Cancel all close through here, so a reopened dialog starts clean.
  const changeOpen = (next: boolean) => {
    if (isSubmitting) return;
    if (!next) reset();
    onOpenChange(next);
  };

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent>
        <DialogTitle>Continue in a new chat</DialogTitle>
        <DialogDescription className="mt-2 text-sm text-base-content/70">
          The model writes a brief of this chat&apos;s goal, progress, and next steps. A new chat
          opens with the brief in the message box, so you can review it before sending. This chat is
          not changed.
        </DialogDescription>
        <form className="mt-4 space-y-3" onSubmit={(e) => void submit(e)} noValidate>
          <label className="block space-y-1">
            <span className="text-sm">What should the new chat focus on?</span>
            <textarea
              {...register("goal")}
              rows={3}
              placeholder="Optional, e.g. fit the T1 trend of Q12"
              className="textarea textarea-sm w-full"
              aria-invalid={errors.goal ? true : undefined}
              disabled={isSubmitting}
            />
          </label>
          {errors.goal && <p className="text-xs text-error">{errors.goal.message}</p>}
          {errors.root && (
            <p role="alert" className="text-xs text-error">
              {errors.root.message}
            </p>
          )}
          <div className="flex justify-end gap-2 pt-1">
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              disabled={isSubmitting}
              onClick={() => changeOpen(false)}
            >
              Cancel
            </button>
            <button type="submit" className="btn btn-primary btn-sm" disabled={isSubmitting}>
              {isSubmitting && (
                <span className="loading loading-spinner loading-xs" data-icon="inline-start" />
              )}
              {isSubmitting ? "Writing brief…" : "Start new chat"}
            </button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
