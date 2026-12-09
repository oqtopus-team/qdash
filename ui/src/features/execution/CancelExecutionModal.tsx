"use client";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";

export interface CancelExecutionModalProps {
  isOpen: boolean;
  isPending: boolean;
  onConfirm: () => void;
  onClose: () => void;
}

export function CancelExecutionModal({
  isOpen,
  isPending,
  onConfirm,
  onClose,
}: CancelExecutionModalProps) {
  return (
    <ConfirmDialog
      open={isOpen}
      title="Cancel Execution"
      description="Are you sure you want to cancel this execution? This action cannot be undone."
      confirmLabel="Cancel Execution"
      cancelLabel="Close"
      onConfirm={onConfirm}
      onOpenChange={(open) => !open && onClose()}
      pending={isPending}
      destructive
    />
  );
}
