"use client";

import type { ReactNode } from "react";
import { twMerge } from "tailwind-merge";

import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";

type ConfirmTone = "primary" | "error" | "warning";

const TONE_BUTTON_CLASS: Record<ConfirmTone, string> = {
  primary: "btn-primary",
  error: "btn-error",
  warning: "btn-warning",
};

interface ConfirmDialogProps {
  open: boolean;
  title: string;
  description: ReactNode;
  confirmLabel: string;
  onConfirm: () => void;
  onOpenChange: (open: boolean) => void;
  pending?: boolean;
  /** Shorthand for `tone="error"`; an explicit `tone` wins. */
  destructive?: boolean;
  tone?: ConfirmTone;
  cancelLabel?: string;
  /** Disables the confirm button in addition to `pending`, e.g. when nothing is selected. */
  confirmDisabled?: boolean;
  /** Leading icon for the confirm button; replaced by a spinner while pending. */
  confirmIcon?: ReactNode;
  /** Confirm button label while pending; defaults to `confirmLabel`. */
  pendingLabel?: string;
  /** Leading element beside the title and body, such as a warning icon. */
  titlePrefix?: ReactNode;
  /** Extra body content below the description: target lists, previews, inputs, progress. */
  children?: ReactNode;
  contentClassName?: string;
}

export function ConfirmDialog({
  open,
  title,
  description,
  confirmLabel,
  onConfirm,
  onOpenChange,
  pending = false,
  destructive = false,
  tone,
  cancelLabel = "Cancel",
  confirmDisabled = false,
  confirmIcon,
  pendingLabel,
  titlePrefix,
  children,
  contentClassName,
}: ConfirmDialogProps) {
  const resolvedTone = tone ?? (destructive ? "error" : "primary");

  const body = (
    <>
      <DialogTitle>{title}</DialogTitle>
      <DialogDescription className="mt-2 text-sm text-base-content/70">
        {description}
      </DialogDescription>
      {children}
    </>
  );

  return (
    <Dialog open={open} onOpenChange={(nextOpen) => !pending && onOpenChange(nextOpen)}>
      <DialogContent
        className={twMerge("max-w-md", contentClassName)}
        // Radix closes through onOpenChange, but blocking the events themselves keeps an
        // in-flight request from being dismissed by Escape or an outside click.
        onEscapeKeyDown={(event) => {
          if (pending) event.preventDefault();
        }}
        onPointerDownOutside={(event) => {
          if (pending) event.preventDefault();
        }}
      >
        {titlePrefix ? (
          <div className="flex items-start gap-3">
            <div className="flex-shrink-0">{titlePrefix}</div>
            <div className="min-w-0 flex-1">{body}</div>
          </div>
        ) : (
          body
        )}
        <div className="modal-action">
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => onOpenChange(false)}
            disabled={pending}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className={`btn ${TONE_BUTTON_CLASS[resolvedTone]}`}
            onClick={onConfirm}
            disabled={pending || confirmDisabled}
          >
            {pending ? (
              <span data-icon="inline-start" className="loading loading-spinner loading-xs" />
            ) : (
              confirmIcon
            )}
            {pending ? (pendingLabel ?? confirmLabel) : confirmLabel}
          </button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
